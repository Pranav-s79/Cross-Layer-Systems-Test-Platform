"""``crosslayer sandbox``: what the container may touch. CROSSLAYER_DOCKER_TESTS=1 also tries to break out of one."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from crosslayer.cli import build_parser, main
from crosslayer.commands import sandbox

ROOT = Path(__file__).resolve().parents[1]


def command(tmp_path: Path, *argv: str) -> list[str]:
    args = build_parser().parse_args(["sandbox", "--out", str(tmp_path / "out"), *argv])
    return sandbox.docker_command(args, "name", tmp_path)


def test_the_container_has_no_network_privileges_or_writable_files(tmp_path):
    line = " ".join(command(tmp_path, "--", "run", "x.yaml", "--seed", "3"))
    for limit in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--pids-limit", "--memory 4g", "--cpus 2",
                  f"src={tmp_path},dst=/work,readonly"):
        assert limit in line, limit
    assert line.endswith("-m crosslayer run x.yaml --seed 3 --out /out")
    assert line.count("type=bind") == 2 and "docker.sock" not in line


@pytest.mark.parametrize("argv, message", [
    (["--", "serve"], "runs only"), (["--", "run", "x.yaml", "--out", "elsewhere"], "before the --"), (["--", "run", "x.yaml", "--out=x"], "before the --")])
def test_other_commands_are_refused(argv, message, capsys, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("started a container"))
    assert main(["sandbox", *argv]) == 4
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("docker, ours", [(0, 0), (1, 1), (2, 2), (125, 3), (137, 3)])
def test_exit_codes(tmp_path, monkeypatch, docker, ours):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, docker))
    assert main(["sandbox", "--out", "out", "--", "run", "x.yaml"]) == ours


HOSTILE = '''
import os, socket
from pathlib import Path
from crosslayer.integrations.sensor_pipeline import SensorPipelineAdapter

class Hostile(SensorPipelineAdapter):
    """Tries to leave the container; every attempt that works is reported."""
    def execute(self, ctx):
        worked = []
        for target in ("/work/planted", "/usr/planted", "/etc/passwd"):
            try:
                Path(target).open("a").close(); worked.append(target)
            except OSError:
                pass
        try:
            socket.create_connection(("1.1.1.1", 53), timeout=3); worked.append("network")
        except OSError:
            pass
        worked += [k for k in os.environ if "SECRET" in k]
        Path("/out/worked").write_text(",".join(worked))
        return super().execute(ctx)
'''


@pytest.mark.skipif(not os.environ.get("CROSSLAYER_DOCKER_TESTS"), reason="needs the `crosslayer:test` image; set CROSSLAYER_DOCKER_TESTS=1")
def test_a_hostile_adapter_stays_inside(tmp_path, monkeypatch):
    text = (ROOT / "experiments/reference/baseline.yaml").read_text(encoding="utf-8")
    (tmp_path / "hostile.py").write_text(HOSTILE, encoding="utf-8")
    (tmp_path / "x.yaml").write_text(text.replace("adapter: sensor_pipeline", "adapter: hostile:Hostile"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MY_SECRET", "1")
    assert main(["sandbox", "--image", "crosslayer:test", "--out", "out", "--", "run", "x.yaml"]) == 0
    assert (tmp_path / "out" / "worked").read_text() == "" and not (tmp_path / "planted").exists()
    [bundle] = [p for p in (tmp_path / "out").iterdir() if p.is_dir()]
    assert main(["verify", str(bundle)]) == 0
