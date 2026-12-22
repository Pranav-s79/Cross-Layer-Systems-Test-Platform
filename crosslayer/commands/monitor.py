"""``crosslayer monitor``: judge a trace while it is still being written.

The input is one stream of events, or one raw log that an adapter can read line
by line. Every violation is printed when it becomes certain, and the verdict
table when the input ends. Ctrl+C ends the input, so it still gives a verdict.
"""

from __future__ import annotations

import argparse
import io
import json
import signal
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Iterator

from crosslayer.core.errors import ConfigError, CrossLayerError, UnsupportedOperation

if TYPE_CHECKING:
    from crosslayer.core.contracts.evaluator import Alert
    from crosslayer.core.telemetry.events import NormalizedEvent

POLL_SECONDS = 0.2
_KEEP = 1024  # bytes before the read position that must stay as they were
_EPOCH_SCALE_NS = 10**17
"""Timestamps from here on (1973) are wall-clock times; smaller ones count from the start of a run."""


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser(
        "monitor", help="evaluate contracts over a stream of events and report each violation when it becomes certain")
    p.add_argument("source", metavar="SOURCE", help="a normalized_events.jsonl file, or - for standard input")
    p.add_argument("--contracts", action="append", default=[], type=Path, metavar="FILE",
                   help="contracts to evaluate (repeatable)")
    p.add_argument("--adapter", metavar="NAME", help="also evaluate this adapter's default contracts")
    p.add_argument("--follow", action="store_true", help="wait for more when the file ends; stop with Ctrl+C")
    p.add_argument("--fail-fast", action="store_true", help="stop as soon as a fail_run contract is FAIL")
    p.add_argument("--raw", action="store_true", help="SOURCE is a raw log that --adapter reads line by line (textlog)")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="with --raw: a parameter for reading the log, e.g. profile=NAME (repeatable)")
    p.add_argument("--reorder-ms", type=float, default=0, metavar="N",
                   help="sort events that are up to N ms late (default 0: a step back in time is an error)")
    p.add_argument("--json", action="store_true", help="print JSON lines: one per violation, then the verdict")
    p.set_defaults(func=run)


class InputError(CrossLayerError):
    """The input went wrong after a good start, so its events prove nothing about the rest."""


class _Interrupt:
    """Signal handler: end the input at the next line instead of cutting an
    event's evaluation short. While waiting for input it stops at once, and a
    second signal always does."""

    def __init__(self) -> None:
        self.stopped = False
        self.waiting = False

    def __call__(self, signum: int, frame: object) -> None:
        if self.stopped or self.waiting:
            raise KeyboardInterrupt
        self.stopped = True


def _wait() -> None:
    """One poll interval (tests replace this)."""
    time.sleep(POLL_SECONDS)


def _until(interrupt: _Interrupt, lines: Iterable[bytes]) -> Iterator[bytes]:
    """The lines up to an interrupt."""
    source = iter(lines)
    while not interrupt.stopped:
        try:
            interrupt.waiting = True
            line = next(source, None)
            interrupt.waiting = False
        except KeyboardInterrupt:
            interrupt.waiting, interrupt.stopped = False, True
            return
        if line is None:
            return
        yield line


def follow(path: Path) -> Iterator[bytes]:
    """Complete lines of a file that is still being written, waiting for more.

    The file is opened again for each look, so its writer can rename or replace
    it. A look first checks that the bytes just before the read position are
    still the same. That notices a truncated or rotated file even when the new
    one has already grown past that position.
    """
    position, before, partial = 0, b"", b""
    while True:
        try:
            with path.open("rb") as fh:
                fh.seek(position - len(before))
                if fh.read(len(before)) != before:
                    raise InputError(f"{path} was truncated or replaced after {position} bytes had been read")
                while chunk := fh.read(1 << 20):
                    position += len(chunk)
                    before = (before + chunk)[-_KEEP:]
                    *lines, partial = (partial + chunk).split(b"\n")
                    yield from lines
        except OSError as exc:
            raise InputError(f"{path} can no longer be read after {position} bytes: {exc}") from exc
        _wait()


def _read(source: str, following: bool) -> Iterator[bytes]:
    if source == "-":
        yield from sys.stdin.buffer
    elif following:
        yield from follow(Path(source))
    else:
        with open(source, "rb") as fh:
            yield from fh


def reordered(events: Iterable[NormalizedEvent], late_ns: int) -> Iterator[NormalizedEvent]:
    """Hold each event until the trace is ``late_ns`` past it, so that events which
    arrive up to that late take their place. Equal times keep their order."""
    from heapq import heappop, heappush

    held: list[tuple[int, int, NormalizedEvent]] = []
    newest = 0
    for number, event in enumerate(events):
        heappush(held, (event.timestamp_ns, number, event))
        newest = max(newest, event.timestamp_ns)
        while held[0][0] < newest - late_ns:
            yield heappop(held)[2]
    while held:
        yield heappop(held)[2]


def _when(ns: int | None) -> str:
    if ns is None:
        return "at the end"
    if ns < _EPOCH_SCALE_NS:
        return f"at {ns / 1e9:.6f} s"
    return "at " + datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat(timespec="milliseconds")


def _print_alert(alert: Alert, as_json: bool, last: bool) -> None:
    """``last``: the contract has now raised as many alerts as it lists findings."""
    c, finding = alert.contract, alert.finding
    if as_json:
        document: dict[str, Any] = {"type": "error" if finding is None else "violation", "contract_id": c.id,
                                    "owner": c.owner, "severity": str(c.severity), "on_fail": str(c.on_fail)}
        if finding is None:
            document["error"] = alert.error
        else:
            document.update(evidence_pending=alert.evidence_pending, finding=finding.to_dict())
        print(json.dumps(document), flush=True)
    elif finding is None:
        print(f"ERROR      {c.id}  {alert.error}", flush=True)
    else:
        ref = finding.evidence[-1].raw_artifact_ref if finding.evidence else None
        print(f"VIOLATION  {c.id}  [{c.severity}]  {_when(finding.timestamp_ns)}  {finding.message}"
              + (f"  ({ref})" if ref else "")
              + ("  (not FAIL before its required evidence is seen)" if alert.evidence_pending else "")
              + ("  (this contract's further violations are only counted)" if last else ""), flush=True)


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.adapters.registry import load_adapter
    from crosslayer.core.contracts.evaluator import StreamEvaluator, aggregate_verdict
    from crosslayer.core.contracts.loader import ensure_unique_ids, load_contracts_file
    from crosslayer.core.contracts.model import MAX_FINDINGS_PER_CONTRACT
    from crosslayer.core.orchestrator.experiment import parse_overrides
    from crosslayer.core.telemetry.events import NormalizedEvent
    from crosslayer.core.telemetry.store import iter_events
    from crosslayer.core.units import ms_to_ns
    from crosslayer.core.verdict import EXIT_CODES, Verdict

    stdin = args.source == "-"
    if stdin and args.follow:
        raise ConfigError("standard input is read until it closes; --follow needs a file", location="--follow")
    if args.raw and not args.adapter:
        raise ConfigError("needs --adapter to read the log", location="--raw")
    if args.set and not args.raw:
        raise ConfigError("only applies with --raw", location="--set")
    try:
        late_ns = ms_to_ns(args.reorder_ms)
        if late_ns < 0:
            raise ValueError("must not be negative")
    except ValueError as exc:
        raise ConfigError(str(exc), location="--reorder-ms") from exc

    adapter = load_adapter(args.adapter) if args.adapter else None
    contracts = adapter.contracts() if adapter else []
    for path in args.contracts:
        contracts += load_contracts_file(path)
    if not contracts:
        raise ConfigError("no contracts to evaluate: give --contracts or an --adapter that has some")
    ensure_unique_ids(contracts)
    parameters = parse_overrides(args.set)

    path = Path(args.source)
    if not stdin and not path.is_file():
        raise ConfigError("file not found", location=args.source)
    name = "stdin" if stdin else args.source
    unread: list[str] = []  # raw lines that gave no event

    def events_of(lines: Iterable[bytes]) -> Iterator[NormalizedEvent]:
        for item in adapter.normalize_lines(lines, name, parameters, Path.cwd()):  # type: ignore[union-attr]
            if isinstance(item, NormalizedEvent):
                yield item
            else:
                unread.append(f"{item.artifact}:{item.line}: {item.message}")

    interrupt = _Interrupt()
    signals = [getattr(signal, s) for s in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, s)]
    previous = {s: signal.signal(s, interrupt) for s in signals}
    if isinstance(sys.stdout, io.TextIOWrapper):  # a log may hold what the console cannot show
        sys.stdout.reconfigure(errors="backslashreplace")
    alerts: Counter[str] = Counter()

    def on_alert(alert: Alert) -> None:
        alerts[alert.contract.id] += 1
        _print_alert(alert, args.json, last=alerts[alert.contract.id] == MAX_FINDINGS_PER_CONTRACT)

    stream = StreamEvaluator(contracts, on_alert)
    count, ended, problem = 0, "end of input", None
    try:
        lines = _until(interrupt, _read(args.source, args.follow))
        events = events_of(lines) if args.raw else iter_events(lines, name)
        for event in reordered(events, late_ns) if late_ns else events:
            try:
                stream.feed(event)
            except ValueError as exc:
                raise InputError(f"{exc}; --reorder-ms N sorts events that come up to N ms late") from exc
            count += 1
            if args.fail_fast and stream.failed:
                ended = "first failure"
                stream.on_alert = None  # what only the end would show was not reached
                break
        if interrupt.stopped:
            ended = "interrupted"
    except UnsupportedOperation as exc:
        raise ConfigError(str(exc), location="--raw") from exc
    except (ValueError, OSError, InputError) as exc:
        if count == 0 and not isinstance(exc, InputError):  # not a stream of events at all
            raise ConfigError(str(exc)) from exc
        ended, problem = "input error", str(exc)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)

    results = stream.finish()
    verdict = Verdict.ERROR if problem else aggregate_verdict(results)
    if args.json:
        print(json.dumps({"type": "verdict", "verdict": str(verdict), "ended": ended, "error": problem, "events": count,
                          "unread_lines": len(unread), "contracts": [r.to_dict() for r in results]}), flush=True)
        return EXIT_CODES[verdict]
    if problem:
        print(f"ERROR      {problem}")
    print(f"\nverdict   {verdict.upper()}")
    print(f"events    {count} ({ended})")
    if unread:
        print(f"unread    {len(unread)} raw line(s) gave no event; the first: {unread[0]}")
    print()
    width = max(len(r.contract.id) for r in results)
    for r in results:
        print(f"  {r.verdict.upper():<12} {r.contract.id:<{width}}  {r.summary}")
    if problem or ended == "first failure":
        print("\nThe verdicts cover only the events read before the stop.")
    return EXIT_CODES[verdict]
