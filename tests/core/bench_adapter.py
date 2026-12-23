"""A stand-in for a slow experiment on a bench: a real process that leaves a trail of when it ran."""

from __future__ import annotations

import sys
from pathlib import Path

from crosslayer.core.orchestrator.process import run_process
from tests.core.test_runner import FakeAdapter

_PROGRAM = """
import os, sys, time
trail, end = open(os.path.join(sys.argv[1], f"{sys.argv[2]}.{os.getpid()}"), "w"), time.time() + float(sys.argv[3])
while True:
    now = time.time()
    print(now, file=trail, flush=True)
    if now >= end:
        break
    time.sleep(0.02)
"""


class BenchAdapter(FakeAdapter):
    def validate_parameters(self, parameters):
        pass

    def execute(self, ctx):
        run_process([sys.executable, "-c", _PROGRAM, ctx.parameters["trail"], ctx.parameters["bench"],
                     str(ctx.parameters["seconds"])], cwd=ctx.work_dir, timeout_s=ctx.timeout_s,
                    stdout_path=ctx.work_dir / "out", stderr_path=ctx.work_dir / "err")
        return super().execute(ctx)


def intervals(trail: Path, bench: str) -> list[tuple[float, float]]:
    """When each process had the bench, by its own first and last sign of life; it may have been killed."""
    out = []
    for path in trail.glob(f"{bench}.*"):
        times = [float(line) for line in path.read_text(encoding="utf-8").splitlines(keepends=True) if line.endswith("\n")]
        if times:
            out.append((times[0], times[-1]))
    return sorted(out)


def overlaps(spans: list[tuple[float, float]]) -> int:
    return sum(later[0] <= earlier[1] for earlier, later in zip(spans, spans[1:]))
