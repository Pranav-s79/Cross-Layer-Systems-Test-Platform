"""``crosslayer run --watch``: real runs, with the poll wait replaced by a script of edits."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from crosslayer.cli import main

TEXTLOG = Path(__file__).resolve().parents[1] / "experiments" / "textlog"


def _bump(path: Path) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))


@pytest.fixture
def exp(tmp_path):
    dest = tmp_path / "textlog"
    shutil.copytree(TEXTLOG, dest)
    return dest


def _script(monkeypatch, steps):
    it = iter(steps)

    def fake_wait():
        step = next(it, None)
        if step is None:
            raise KeyboardInterrupt
        step()
        return True

    monkeypatch.setattr("crosslayer.cli._poll_wait", fake_wait)


def test_input_edit_reruns_and_prints_changed_verdicts(exp, tmp_path, monkeypatch, capsys):
    def slow():
        shutil.copy(exp / "logs" / "client_slow_reply.log", exp / "logs" / "client.log")
        shutil.copy(exp / "logs" / "server_slow_reply.log", exp / "logs" / "server.log")
        _bump(exp / "logs" / "client.log")

    _script(monkeypatch, [lambda: None, slow])
    code = main(["run", str(exp / "baseline.yaml"), "--out", str(tmp_path / "runs"), "--watch"])
    out = capsys.readouterr().out
    assert out.count("\nrun ") + out.startswith("run ") == 2  # one initial run, one re-run, none for the idle poll
    assert "changed since the previous run:" in out
    assert "demo.request_answered: pass -> fail" in out
    assert code == 1
    assert len(list((tmp_path / "runs").iterdir())) == 2


def test_broken_experiment_is_reported_and_a_fix_recovers(exp, tmp_path, monkeypatch, capsys):
    path = exp / "baseline.yaml"
    good = path.read_text()

    def break_it():
        path.write_text(good.replace("adapter: textlog", "adapter: no-such-adapter"))
        _bump(path)

    def fix_it():
        path.write_text(good)
        os.utime(path, ns=(0, path.stat().st_mtime_ns + 9_000_000))

    _script(monkeypatch, [break_it, fix_it])
    code = main(["run", str(path), "--out", str(tmp_path / "runs"), "--watch"])
    captured = capsys.readouterr()
    assert "config error:" in captured.out and "no-such-adapter" in captured.out
    assert "waiting for a change" in captured.out
    assert code == 0
    assert len(list((tmp_path / "runs").iterdir())) == 2


def test_contract_file_edit_reruns(exp, tmp_path, monkeypatch, capsys):
    contracts = exp / "contracts.yaml"

    def edit():
        contracts.write_text(contracts.read_text() + "\n# touched\n")
        _bump(contracts)

    _script(monkeypatch, [edit])
    assert main(["run", str(exp / "baseline.yaml"), "--out", str(tmp_path / "runs"), "--watch"]) == 0
    assert len(list((tmp_path / "runs").iterdir())) == 2


@pytest.mark.parametrize("flag", ["--json", "--dry-run"])
def test_watch_rejects_incompatible_flags(flag, exp, tmp_path, capsys):
    code = main(["run", str(exp / "baseline.yaml"), "--out", str(tmp_path), "--watch", flag])
    assert code == 4
    assert f"--watch cannot be combined with {flag}" in capsys.readouterr().err
