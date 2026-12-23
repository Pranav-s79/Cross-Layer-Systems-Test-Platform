"""The device adapter with a fake board and a fake power supply: both are small scripts, and the supply's voltage is a file.

``CROSSLAYER_DOCKER_TESTS=1`` also runs the real firmware of ``experiments/firmware`` on an emulated board.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
import yaml

from crosslayer.cli import main
from crosslayer.core.adapters.base import FaultRequest, RunContext
from crosslayer.core.adapters.conformance import check_adapter_conformance
from crosslayer.core.artifacts import verify_bundle
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.experiment import load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.verdict import Verdict
from crosslayer.integrations.compose.stack import unique_name
from crosslayer.integrations.device import DeviceAdapter
from crosslayer.integrations.device.config import fill, parse_config, resolve_faults

REPO = Path(__file__).resolve().parents[2]
BOARD = """
    import sys, time
    from pathlib import Path
    print("rom loader", flush=True)
    print("\\x1b[32mapp ready\\x1b[0m\\r", flush=True)
    for _ in range(int(sys.argv[1])):
        volts = float(Path("volts").read_text() or 0)
        print(f"supply mv={volts * 1000:.0f}", flush=True)
        time.sleep(0.05)
"""
SUPPLY = """
    import sys
    from pathlib import Path
    if Path("jammed").exists() and sys.argv[1] == "3.3":
        sys.exit("supply does not answer")
    Path("volts").write_text(sys.argv[1])
    with open("trail", "a") as out:
        out.write(sys.argv[1] + "\\n")
"""
PROFILE = {
    "schema_version": 1, "name": "board", "source_system": "board", "subsystem": "app", "unmatched": "ignore",
    "timestamp": {"group": "ts", "format": "%Y-%m-%dT%H:%M:%S.%f%z"}, "clock": {"source": "bench", "scale": "host"},
    "rules": [{"name": "supply", "match": r"^(?P<ts>\S+) supply mv=(?P<mv>\d+)$", "event_type": "supply.read",
               "attributes": {"supply.mv": {"group": "mv", "type": "int"}}}],
}
CONTRACTS = {"schema_version": 1, "contracts": [
    {"id": "app.supply_in_range", "title": "The supply never sags", "owner": "power", "source": "supply", "destination": "app",
     "rule": {"kind": "invariant", "select": {"event_type": "supply.read"}, "expect": 'e.attributes["supply.mv"] >= 3000'}}]}
SAG = {"name": "instrument", "params": {"instrument": "supply", "set": {"volts": 2.7}, "after": "boot", "until": "rest"}}
PARAMETERS = {
    "variables": {"LINES": 400},
    "console": ["{python}", "board.py", "{LINES}"],
    "steps": [{"name": "boot", "until": "^app ready$", "timeout_s": 20}, {"name": "work", "wait_s": 0.4}, {"name": "rest", "wait_s": 0.2}],
    "instruments": {"supply": {"set": ["{python}", "supply.py", "{volts}"], "restore": ["{python}", "supply.py", 3.3], "limits": {"volts": [2.6, 3.6]}}},
    "sources": [{"profile": "board.yaml"}], "subsystems": ["supply"],
}


@pytest.fixture
def bench(tmp_path):
    (tmp_path / "board.py").write_text(textwrap.dedent(BOARD), encoding="utf-8")
    (tmp_path / "supply.py").write_text(textwrap.dedent(SUPPLY), encoding="utf-8")
    (tmp_path / "volts").write_text("3.3", encoding="utf-8")
    (tmp_path / "board.yaml").write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
    (tmp_path / "contracts.yaml").write_text(yaml.safe_dump(CONTRACTS), encoding="utf-8")
    return tmp_path


def _write(bench: Path, faults=(), timeout_s=60, **parameters) -> Path:
    doc = {"schema_version": 1, "name": "bench", "adapter": "device", "seed": 1, "timeout_s": timeout_s, "contracts": ["contracts.yaml"],
           "faults": list(faults), "parameters": {**PARAMETERS, **parameters}}
    (bench / "bench.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return bench / "bench.yaml"


def _run(bench: Path, faults=(), **options):
    return ExperimentRunner(bench / "runs").run(load_experiment(_write(bench, faults, **options)))


def _errors(result) -> str:
    return str(result.manifest["errors"])


def _failed(result) -> set[str]:
    return {r.contract.id for r in result.results if r.verdict is Verdict.FAIL}


def _trail(bench: Path) -> list[str]:
    return (bench / "trail").read_text(encoding="utf-8").split() if (bench / "trail").exists() else []


def test_adapter_conforms():
    assert check_adapter_conformance(DeviceAdapter()) == []


# -- configuration -----------------------------------------------------------------------


def _instrument(**change):
    return {"instruments": {"supply": {**PARAMETERS["instruments"]["supply"], **change}}}


@pytest.mark.parametrize("change, message", [
    ({"extra": 1}, "unknown keys ['extra']"),
    ({"console": []}, "non-empty list"),
    ({"console": ["monitor", "{port}"]}, "unknown placeholders ['port']"),
    ({"variables": {"run": 1}}, "already have a meaning"),
    ({"steps": []}, "at least one step"),
    ({"steps": [{"name": "a", "wait_s": 1, "until": "x"}]}, "exactly one of"),
    ({"steps": [{"name": "a", "wait_s": 1, "timeout_s": 2}]}, "only waits"),
    ({"steps": [{"name": "start", "wait_s": 1}]}, "already used"),
    ({"sources": [{"step": "work", "profile": "board.yaml"}]}, "no step 'work' runs a command"),
    ({"files": ["missing.c"]}, "cannot read missing.c"),
    (_instrument(limits={"volts": [3.6, 2.6]}), "[lowest, highest]"),
    (_instrument(limits={"volts": [2.6, float("inf")]}), "[lowest, highest]"),
    (_instrument(limits={}), "unknown placeholders ['volts']"),
    (_instrument(set=["psu"]), "does not use ['volts']"),
    ({"instruments": {"supply": {"set": ["psu", "off"]}}}, "the command that makes the instrument safe again"),
])
def test_wrong_parameters_name_the_field(bench, change, message):
    with pytest.raises(ConfigError) as caught:
        ExperimentRunner(bench / "runs").plan(load_experiment(_write(bench, **change)))
    assert message in str(caught.value)


@pytest.mark.parametrize("params, message", [
    ({"instrument": "supply", "set": {"volts": 5}}, "5 is outside the limits of instrument 'supply', 2.6 to 3.6"),
    ({"instrument": "supply", "set": {"volts": "3.0; reboot"}}, "outside the limits"),
    ({"instrument": "supply", "set": {"volts": float("nan")}}, "outside the limits"),
    ({"instrument": "supply", "set": {}}, "must give exactly ['volts']"),
    ({"instrument": "chamber", "set": {}}, "unknown instrument 'chamber'"),
    ({"instrument": "supply", "set": {"volts": 3}, "after": "lunch"}, "unknown step 'lunch'"),
    ({"instrument": "supply", "set": {"volts": 3}, "after": "work", "until": "boot"}, "later than 'work'"),
])
def test_a_fault_outside_the_rules_is_refused(params, message):
    with pytest.raises(ConfigError) as caught:
        resolve_faults([FaultRequest("instrument", params)], parse_config(PARAMETERS))
    assert message in str(caught.value)


def test_a_value_outside_the_limits_stops_the_run_before_anything_is_touched(bench):
    result = _run(bench, [{**SAG, "params": {**SAG["params"], "set": {"volts": 9}}}], build=[["{python}", "supply.py", "1"]])
    assert result.verdict is Verdict.ERROR and "outside the limits" in _errors(result)
    assert _trail(bench) == []


def test_a_value_never_becomes_a_second_argument():
    assert fill(("psu", "--volts={volts}"), {"volts": "3 --force"}) == ["psu", "--volts=3 --force"]


def test_two_runs_that_start_together_have_different_names(tmp_path):
    names = {unique_name(RunContext("20260101T000000Z-aaaaaaaa", 1, {}, (), tmp_path / out / "raw", tmp_path, tmp_path, 1)) for out in "ab"}
    assert len(names) == 2


# -- runs --------------------------------------------------------------------------------


def test_a_healthy_board_passes_and_a_sagging_supply_is_caught(bench):
    clean = _run(bench)
    assert clean.verdict is Verdict.PASS, _errors(clean)
    assert verify_bundle(clean.bundle_dir) == []
    assert _trail(bench) == []  # an instrument that the experiment does not use is left alone
    sag = _run(bench, [SAG])
    assert sag.verdict is Verdict.FAIL
    assert _failed(sag) == {"app.supply_in_range"}
    assert _trail(bench) == ["3.3", "2.7", "3.3"]  # made safe first, set, and restored before `rest`
    raw = sag.bundle_dir / "raw_artifacts"
    assert "supply mv=2700" in (raw / "console.log").read_text(encoding="utf-8")
    assert "\x1b" not in (raw / "console.log").read_text(encoding="utf-8")
    assert "fault" not in (sag.bundle_dir / "normalized_events.jsonl").read_text(encoding="utf-8")  # contracts cannot see it


def test_a_device_that_goes_away_is_noticed(bench):
    result = _run(bench, variables={"LINES": 3})
    assert result.verdict is Verdict.FAIL
    assert {"device.console_stays", "device.steps_succeed"} <= _failed(result)


def test_a_steps_command_is_evidence_too(bench):
    steps = [PARAMETERS["steps"][0], {"name": "meter", "command": ["{python}", "-c", "print('supply mv=2500')"], "timeout_s": 20}]
    result = _run(bench, steps=steps, sources=[{"step": "meter", "profile": "board.yaml"}])
    assert result.verdict is Verdict.FAIL and "2500" in (result.bundle_dir / "raw_artifacts" / "step-meter.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("change, faults, verdict", [
    ({"steps": [PARAMETERS["steps"][0], {"name": "work", "until": "never", "timeout_s": 0.2}]}, [], Verdict.FAIL),   # a step times out
    ({"steps": [PARAMETERS["steps"][0], {"name": "work", "wait_s": 30}], "timeout_s": 4}, [], None),                  # the run does
    ({"variables": {"LINES": 6}}, [], Verdict.FAIL),                                                                  # the board dies
    ({"reset": ["{python}", "-c", "import sys; sys.exit('no probe')"]}, [], Verdict.ERROR),                           # nothing can start
])
def test_the_bench_is_left_safe_however_the_run_ends(bench, change, faults, verdict):
    until_the_end = {**SAG, "params": {"instrument": "supply", "set": {"volts": 2.7}}}
    result = _run(bench, [until_the_end], stop=[["{python}", "supply.py", "0"]], **change)
    assert result.verdict is not Verdict.PASS and (verdict is None or result.verdict is verdict), _errors(result)
    assert _trail(bench)[-1] == "0" and (("2.7" not in _trail(bench)) or _trail(bench)[-2] == "3.3")


def test_an_instrument_that_cannot_be_restored_is_an_error_that_says_so(bench):
    jam = {"name": "jam", "command": ["{python}", "-c", "open('jammed', 'w')"], "timeout_s": 20}
    fault = {**SAG, "params": {"instrument": "supply", "set": {"volts": 2.7}}}
    result = _run(bench, [fault], steps=[PARAMETERS["steps"][0], jam], stop=[["{python}", "supply.py", "0"]])
    assert result.verdict is Verdict.ERROR and "instrument 'supply' may still be set, check the bench" in _errors(result)
    assert _trail(bench)[-1] == "0"  # and the rest was still done


KILL = """
    import sys, threading, time, os
    from pathlib import Path
    from crosslayer.core.orchestrator.experiment import load_experiment
    from crosslayer.core.orchestrator.process import kill_running
    from crosslayer.core.orchestrator.runner import ExperimentRunner
    def stop():
        while "2.7" not in (Path("trail").read_text() if Path("trail").exists() else ""):
            time.sleep(0.01)
        kill_running()
        os._exit(7)
    threading.Thread(target=stop).start()
    ExperimentRunner(Path("runs")).run(load_experiment(Path("bench.yaml")))
"""


def test_a_worker_that_must_exit_at_once_restores_the_instruments_first(bench):
    _write(bench, [{**SAG, "params": {"instrument": "supply", "set": {"volts": 2.7}}}],
           steps=[PARAMETERS["steps"][0], {"name": "work", "wait_s": 30}], stop=[["{python}", "supply.py", "0"]])
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(KILL)], cwd=bench, env={**os.environ, "PYTHONPATH": str(REPO)}, timeout=60)
    assert done.returncode == 7 and _trail(bench) == ["3.3", "2.7", "3.3", "0"]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGTERM to catch")
def test_a_cancelled_job_restores_the_instruments_too(bench):
    path = _write(bench, [SAG], steps=[*PARAMETERS["steps"][:2], {"name": "rest", "wait_s": 30}], stop=[["{python}", "supply.py", "0"]])
    proc = subprocess.Popen([sys.executable, "-m", "crosslayer.cli", "run", str(path), "--out", "runs"], cwd=bench,
                            env={**os.environ, "PYTHONPATH": str(REPO)}, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    end = time.monotonic() + 30
    while "2.7" not in _trail(bench) and time.monotonic() < end:
        time.sleep(0.02)
    proc.send_signal(signal.SIGTERM)
    proc.wait(30)
    assert _trail(bench) == ["3.3", "2.7", "3.3", "0"]


@pytest.mark.skipif(os.environ.get("CROSSLAYER_DOCKER_TESTS") != "1", reason="set CROSSLAYER_DOCKER_TESTS=1 to build and run the firmware")
def test_the_real_firmware_suite(tmp_path):
    assert main(["suite", str(REPO / "experiments" / "firmware" / "suite.yaml"), "--out", str(tmp_path)]) == 0
