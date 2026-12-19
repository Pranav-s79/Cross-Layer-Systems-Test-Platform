"""``core/orchestrator/watch.py``: the poll loop, driven with an injected clock (no sleeping)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.watch import WatchRun, snapshot, verdict_changes, watch


def _touch(path: Path, text: str) -> None:
    path.write_text(text)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))  # distinct mtime even on coarse clocks


def _drive(run_once, files, script):
    """Run the loop; ``script`` is a list of callables, one per poll; the loop stops after the last."""
    out: list[str] = []
    polls = iter(script)

    def wait() -> bool:
        step = next(polls, None)
        if step is None:
            return False
        step()
        return True

    code = watch(run_once, lambda: files, wait=wait, emit=out.append)
    return code, out


def test_snapshot_expands_directories_and_marks_missing_files(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a.log").write_text("x")
    state = snapshot([tmp_path / "d", tmp_path / "gone.yaml"])
    assert set(state) == {tmp_path / "d" / "a.log", tmp_path / "gone.yaml"}
    assert state[tmp_path / "gone.yaml"] is None
    assert state[tmp_path / "d" / "a.log"] is not None


def test_verdict_changes_lists_only_differences():
    before = {"a": "pass", "b": "pass", "gone": "pass"}
    after = {"a": "pass", "b": "fail", "new": "pass"}
    assert verdict_changes(before, after) == [
        "  b: pass -> fail", "  gone: pass -> (removed)", "  new: (new) -> pass"]


def test_no_edit_means_no_rerun(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")
    calls = []

    def run_once():
        calls.append(1)
        return WatchRun(0, "ran", {"c": "pass"})

    code, out = _drive(run_once, [f], [lambda: None] * 3)
    assert (code, len(calls), out) == (0, 1, ["ran"])


def test_edit_triggers_exactly_one_rerun_and_reports_changed_verdicts(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")
    results = iter([WatchRun(0, "run 1", {"c": "pass"}), WatchRun(1, "run 2", {"c": "fail"})])
    code, out = _drive(lambda: next(results), [f], [lambda: _touch(f, "bb"), lambda: None, lambda: None])
    assert code == 1
    assert out == ["run 1", "run 2", "changed since the previous run:", "  c: pass -> fail"]


def test_unchanged_verdicts_print_no_change_block(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")
    code, out = _drive(lambda: WatchRun(0, "run", {"c": "pass"}), [f], [lambda: _touch(f, "bb")])
    assert out == ["run", "run"]


def test_deleted_file_counts_as_a_change(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")
    runs = []
    _drive(lambda: runs.append(1) or WatchRun(0, "r"), [f], [f.unlink])
    assert len(runs) == 2


def test_config_error_is_printed_and_watching_recovers(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")
    attempts = iter(["ok", "broken", "ok"])

    def run_once():
        if next(attempts) == "broken":
            raise ConfigError("bad key", location="e.yaml")
        return WatchRun(0, "ran", {"c": "pass"})

    code, out = _drive(run_once, [f], [lambda: _touch(f, "bb"), lambda: _touch(f, "ccc")])
    assert code == 0
    assert out[0] == "ran"
    assert out[1].startswith("config error: ") and "bad key" in out[1]
    assert out[2] == "waiting for a change"
    assert out[3] == "ran"


def test_last_config_error_sets_the_exit_code(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")
    attempts = iter([None, ConfigError("bad")])

    def run_once():
        err = next(attempts)
        if err:
            raise err
        return WatchRun(0, "ran")

    code, _ = _drive(run_once, [f], [lambda: _touch(f, "bb")])
    assert code == 4


def test_keyboard_interrupt_returns_the_last_code(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")

    def interrupt():
        raise KeyboardInterrupt

    code, out = _drive(lambda: WatchRun(2, "ran"), [f], [interrupt])
    assert (code, out) == (2, ["ran"])


def test_other_errors_are_not_swallowed(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("a")

    def run_once():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        _drive(run_once, [f], [])
