"""The SQLite run index: what it records, idempotence, queries, and refusals."""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.errors import ConfigError
from crosslayer.core.results import SCHEMA_VERSION, RunIndex, analyze, parse_since

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments" / "reference"


@pytest.fixture(scope="module")
def runs_dir(tmp_path_factory) -> Path:
    """A baseline run and a silent-drop run (FAIL, with a fault label), run once."""
    out = tmp_path_factory.mktemp("runs")
    for name in ("baseline.yaml", "fault_silent_drop.yaml"):
        main(["run", str(EXPERIMENTS / name), "--out", str(out), "--quiet"])
    return out


def _bundle(runs_dir: Path, experiment: str) -> Path:
    for manifest in runs_dir.glob("*/manifest.json"):
        if json.loads(manifest.read_text())["experiment"]["name"] == experiment:
            return manifest.parent
    raise AssertionError(experiment)


@pytest.fixture
def index(tmp_path, runs_dir):
    with RunIndex(tmp_path / "index.sqlite", create=True) as idx:
        idx.add([runs_dir])
        yield idx


def test_records_runs_results_and_hypotheses(index, runs_dir):
    bundle = _bundle(runs_dir, "sensor-pipeline-silent-drop")
    manifest = json.loads((bundle / "manifest.json").read_text())
    contracts = json.loads((bundle / "contracts.json").read_text())["contracts"]
    run = index.run(manifest["run_id"])
    assert run is not None
    assert (run["experiment"], run["verdict"], run["seed"]) == ("sensor-pipeline-silent-drop", "fail", 1234)
    assert run["config_hash"] == manifest["config_hash"] and run["fingerprint"] == manifest["events"]["fingerprint"]
    assert run["faults"] == manifest["faults"] and run["faults"][0]["target_subsystem"] == "sensor_rx"
    assert run["ground_truth"] is None
    assert set(run["timings"]) >= {"plan", "execute", "evaluate"}
    assert [c["contract_id"] for c in run["contracts"]] == sorted(c["result"]["contract_id"] for c in contracts)
    failed = {c["result"]["contract_id"]: c["result"]["first_violation_ns"]
              for c in contracts if c["result"]["verdict"] == "fail"}
    assert failed and {c["contract_id"]: c["first_violation_ns"] for c in run["contracts"]
                       if c["verdict"] == "fail"} == failed
    assert [(h["subsystem"], h["interface"], h["probability"]) for h in run["hypotheses"]] == [
        (h["subsystem"], h["interface"], h["probability"]) for h in manifest["localization"]["top"]]
    assert len(run["hypotheses"]) == 3


def test_adding_twice_is_a_no_op(tmp_path, runs_dir):
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        first = idx.add([runs_dir, _bundle(runs_dir, "sensor-pipeline-baseline")])
        assert [o.added for o in first] == [True, True]
        again = idx.add([runs_dir])
        assert [o.added for o in again] == [False, False]
        assert len(idx.runs()) == 2
        count = idx._db.execute("SELECT count(*) FROM contract_results").fetchone()[0]
        idx.add([runs_dir])
        assert idx._db.execute("SELECT count(*) FROM contract_results").fetchone()[0] == count


def test_same_run_id_twice_in_one_call_is_indexed_once(tmp_path, runs_dir):
    source = _bundle(runs_dir, "sensor-pipeline-baseline")
    copy = tmp_path / "copies" / "again"
    shutil.copytree(source, copy)
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        outcomes = idx.add([source, copy])
        assert [o.added for o in outcomes] == [True, False]
        assert len(idx.runs()) == 1


def test_diagnosis_follow_up_runs_are_not_indexed(tmp_path, runs_dir):
    source = _bundle(runs_dir, "sensor-pipeline-silent-drop")
    root = tmp_path / "root"
    shutil.copytree(source, root / "b")
    shutil.copytree(source, root / "b.diagnosis" / "variant")
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        assert len(idx.add([root])) == 1


def test_runs_filters_and_order(index):
    runs = index.runs()
    assert [r["started_at"] for r in runs] == sorted((r["started_at"] for r in runs), reverse=True)
    assert {r["experiment"] for r in index.runs(verdict="fail")} == {"sensor-pipeline-silent-drop"}
    assert [r["experiment"] for r in index.runs(experiment="sensor-pipeline-baseline")] == ["sensor-pipeline-baseline"]
    assert len(index.runs(limit=1)) == 1
    assert index.runs(since=parse_since("2999-01-01")) == []
    assert len(index.runs(since=parse_since("2000-01-01"))) == 2
    newest = runs[0]["started_at"]
    assert [r["run_id"] for r in index.runs(since=newest)] == [runs[0]["run_id"]]  # inclusive


def test_history_lists_one_contract_over_time(index):
    rows = index.history("pipeline.rx_accounted")
    assert {r["experiment"]: r["verdict"] for r in rows} == {
        "sensor-pipeline-baseline": "pass", "sensor-pipeline-silent-drop": "fail"}
    fail = next(r for r in rows if r["verdict"] == "fail")
    assert fail["first_violation_ns"] > 0 and fail["run_verdict"] == "fail"
    assert [r["started_at"] for r in rows] == sorted((r["started_at"] for r in rows), reverse=True)
    assert [r["experiment"] for r in index.history("pipeline.rx_accounted", experiment="sensor-pipeline-baseline")] == [
        "sensor-pipeline-baseline"]
    assert index.history("pipeline.rx_accounted", experiment="nope") == []
    assert len(index.history("pipeline.rx_accounted", limit=1)) == 1
    assert "pipeline.rx_accounted" in index.known_contracts()


@pytest.mark.parametrize("text, expected", [
    ("2026-11-01", "2026-11-01T00:00:00.000Z"),
    ("2026-11-01T12:30", "2026-11-01T12:30:00.000Z"),
    ("2026-11-01T12:30:15.250Z", "2026-11-01T12:30:15.250Z"),
    ("2026-11-01T12:00:00-06:00", "2026-11-01T18:00:00.000Z"),
])
def test_parse_since(text, expected):
    assert parse_since(text) == expected


def test_parse_since_rejects_garbage():
    with pytest.raises(ConfigError, match="--since 'yesterday'"):
        parse_since("yesterday")


def test_missing_path_and_empty_directory(tmp_path):
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        with pytest.raises(ConfigError, match="no such file"):
            idx.add([tmp_path / "missing"])
        (tmp_path / "empty").mkdir()
        with pytest.raises(ConfigError, match="no run bundles found"):
            idx.add([tmp_path / "empty"])
        (tmp_path / "file.txt").write_text("x")
        with pytest.raises(ConfigError, match="not a run bundle"):
            idx.add([tmp_path / "file.txt"])


def test_a_bad_bundle_adds_nothing(tmp_path, runs_dir):
    good = _bundle(runs_dir, "sensor-pipeline-baseline")
    bad = tmp_path / "bad"
    shutil.copytree(good, bad)
    (bad / "manifest.json").write_text("{not json")
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        with pytest.raises(ConfigError, match="unreadable manifest"):
            idx.add([good, bad])
        assert idx.runs() == []


@pytest.mark.parametrize("edit, message", [
    (lambda m: m.pop("run_id"), "no 'run_id'"),
    (lambda m: m.pop("verdict"), "no 'verdict'"),
    (lambda m: m.pop("config_hash"), "no 'config_hash'"),
    (lambda m: m["experiment"].pop("name"), "no experiment name"),
])
def test_manifest_missing_fields_are_named(tmp_path, runs_dir, edit, message):
    bad = tmp_path / "bad"
    shutil.copytree(_bundle(runs_dir, "sensor-pipeline-baseline"), bad)
    manifest = json.loads((bad / "manifest.json").read_text())
    edit(manifest)
    (bad / "manifest.json").write_text(json.dumps(manifest))
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx, pytest.raises(ConfigError, match=message):
        idx.add([bad])


def test_bundle_without_contracts_or_with_broken_json(tmp_path, runs_dir):
    bad = tmp_path / "bad"
    shutil.copytree(_bundle(runs_dir, "sensor-pipeline-baseline"), bad)
    (bad / "timings.json").write_text("[")
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        with pytest.raises(ConfigError, match="unreadable timings.json"):
            idx.add([bad])
        (bad / "timings.json").unlink()  # optional: older bundles
        assert idx.add([bad])[0].added and idx.runs()[0]["timings"] is None
    (bad / "contracts.json").unlink()
    with RunIndex(tmp_path / "j.sqlite", create=True) as idx, pytest.raises(ConfigError, match="no contracts.json"):
        idx.add([bad])


def test_schema_version_is_checked(tmp_path):
    path = tmp_path / "i.sqlite"
    RunIndex(path, create=True).close()
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    db.commit()
    db.close()
    with pytest.raises(ConfigError, match=f"schema version {SCHEMA_VERSION + 1}, this CrossLayer reads version {SCHEMA_VERSION}"):
        RunIndex(path)


# The version 1 schema exactly as it was released, to test the upgrade against.
V1_SCHEMA = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    bundle_path TEXT NOT NULL,
    experiment TEXT NOT NULL,
    adapter TEXT,
    mode TEXT,
    config_hash TEXT NOT NULL,
    seed INTEGER,
    verdict TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    event_count INTEGER,
    fingerprint TEXT,
    localization_status TEXT,
    faults TEXT NOT NULL,
    ground_truth TEXT,
    timings TEXT
);
CREATE INDEX runs_experiment ON runs (experiment, started_at);
CREATE TABLE contract_results (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    contract_id TEXT NOT NULL,
    version INTEGER,
    owner TEXT,
    severity TEXT,
    verdict TEXT NOT NULL,
    first_violation_ns INTEGER,
    summary TEXT,
    PRIMARY KEY (run_id, contract_id)
);
CREATE INDEX contract_results_id ON contract_results (contract_id);
CREATE TABLE hypotheses (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    rank INTEGER NOT NULL,
    subsystem TEXT NOT NULL,
    interface TEXT,
    probability REAL,
    PRIMARY KEY (run_id, rank)
);
PRAGMA user_version = 1;
"""


def _version_1(path: Path, bundles: list[Path]) -> Path:
    """A version 1 database holding ``bundles``, as the release that wrote version 1 stored them."""
    with RunIndex(path.with_suffix(".v2"), create=True) as current:
        current.add(bundles)
    db = sqlite3.connect(path)
    db.executescript(V1_SCHEMA)
    db.execute("ATTACH ? AS v2", (str(path.with_suffix(".v2")),))
    for table in ("runs", "contract_results", "hypotheses"):
        columns = ", ".join(c[1] for c in db.execute(f"PRAGMA main.table_info({table})"))
        db.execute(f"INSERT INTO main.{table} ({columns}) SELECT {columns} FROM v2.{table}")
    db.commit()
    db.close()
    return path


def _dump(db: sqlite3.Connection) -> dict[str, list[tuple]]:
    return {t: sorted(map(tuple, db.execute(f"SELECT * FROM {t}")), key=repr)
            for t in ("runs", "contract_results", "hypotheses", "kpis")}


def test_a_version_1_index_is_upgraded_in_place_and_filled_from_its_bundles(tmp_path, runs_dir):
    path = _version_1(tmp_path / "old.sqlite", [runs_dir])
    fresh = sqlite3.connect(path.with_suffix(".v2"))
    with RunIndex(path) as index:
        assert _dump(index._db) == _dump(fresh)  # as if every bundle had been indexed by this version
        tables = ("SELECT m.name, p.name, p.type FROM sqlite_master m, pragma_table_info(m.name) p "
                  "WHERE m.type = 'table' ORDER BY 1, p.cid")
        assert [tuple(r) for r in index._db.execute(tables)] == fresh.execute(tables).fetchall()
        assert {r["build"] for r in index.runs()} != {None} and all(r["kpis"] for r in index.runs())
    fresh.close()
    with RunIndex(path) as again:
        assert len(again.runs()) == 2 and again._db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_the_upgrade_keeps_runs_whose_bundle_is_gone_or_replaced(tmp_path, runs_dir):
    kept = _bundle(runs_dir, "sensor-pipeline-baseline")
    gone, replaced = tmp_path / "gone", tmp_path / "replaced"
    _clone(kept, gone, run_id="gone-1", started_at="2030-01-01T00:00:00.000Z")
    _clone(kept, replaced, run_id="replaced-1", started_at="2030-01-02T00:00:00.000Z")
    path = _version_1(tmp_path / "old.sqlite", [kept, gone, replaced])
    shutil.rmtree(gone)
    manifest = json.loads((replaced / "manifest.json").read_text())
    (replaced / "manifest.json").write_text(json.dumps({**manifest, "run_id": "someone-else"}))
    with RunIndex(path) as index:
        runs = {r["run_id"]: r for r in index.runs()}
        assert len(runs) == 3 and all(len(r["contracts"]) == 9 for r in runs.values())
        assert runs["gone-1"]["build"] is runs["replaced-1"]["build"] is None
        assert [bool(r["kpis"]) for r in runs.values()].count(True) == 1


def test_an_upgrade_that_fails_changes_nothing(tmp_path, runs_dir, monkeypatch):
    path = _version_1(tmp_path / "old.sqlite", [runs_dir])
    before = path.read_bytes()
    monkeypatch.setattr(RunIndex, "_backfill", lambda self: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        RunIndex(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "build" not in {c[1] for c in db.execute("PRAGMA table_info(runs)")}
    db.close()
    assert path.read_bytes() == before


def test_the_build_is_the_label_or_else_the_system_version(tmp_path, runs_dir):
    source = _bundle(runs_dir, "sensor-pipeline-baseline")
    labeled = _clone(source, tmp_path / "b", run_id="labeled", started_at="2030-01-01T00:00:00.000Z")
    versions = json.loads((labeled / "versions.json").read_text())
    versions["environment"]["build"] = "nightly-9"
    (labeled / "versions.json").write_text(json.dumps(versions))
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        idx.add([source, labeled])
        builds = {r["run_id"]: r["build"] for r in idx.runs()}
    assert builds.pop("labeled") == "nightly-9"
    assert [b.startswith("sim.py sha256:") for b in builds.values()] == [True]


def test_refuses_foreign_databases(tmp_path):
    other = tmp_path / "other.sqlite"
    db = sqlite3.connect(other)
    db.execute("CREATE TABLE notes (x)")
    db.commit()
    db.close()
    with pytest.raises(ConfigError, match="schema version 0"):
        RunIndex(other, create=True)
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a database" * 10)
    with pytest.raises(ConfigError, match="not a usable index database"):
        RunIndex(junk)


def test_reading_never_creates_the_database(tmp_path):
    with pytest.raises(ConfigError, match="no run index"):
        RunIndex(tmp_path / "nope" / "i.sqlite")
    assert not (tmp_path / "nope").exists()


# -- CLI ---------------------------------------------------------------

def test_cli_add_runs_history(tmp_path, runs_dir, capsys):
    db = str(tmp_path / "i.sqlite")
    assert main(["index", "add", str(runs_dir), "--db", db]) == 0
    assert "2 added, 0 already indexed" in capsys.readouterr().out
    assert main(["index", "add", str(runs_dir), "--db", db, "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["added"], doc["unchanged"]) == (0, 2)

    assert main(["index", "runs", "--db", db, "--verdict", "fail", "--json"]) == 0
    [run] = json.loads(capsys.readouterr().out)["runs"]
    assert run["experiment"] == "sensor-pipeline-silent-drop"

    assert main(["index", "runs", "--db", db, "--since", "2999-01-01"]) == 0
    assert "0 run(s)" in capsys.readouterr().out

    assert main(["history", "pipeline.rx_accounted", "--db", db]) == 0
    out = capsys.readouterr().out
    assert "fail" in out and "first violation" in out and "2 result(s)" in out
    assert main(["history", "pipeline.rx_accounted", "--db", db, "--experiment", "x", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["results"] == []


def test_history_filters_by_contract_verdict_and_start(history):
    cid = "pipeline.rx_accounted"
    assert len(history.history(cid)) == 7
    fails = history.history(cid, verdict="fail")
    assert {r["experiment"] for r in fails} == {"sensor-pipeline-silent-drop"} and len(fails) == 2
    assert {r["verdict"] for r in history.history(cid, verdict="pass")} == {"pass"}
    assert history.history(cid, verdict="inconclusive") == []
    since = history.history(cid, since=parse_since("2030-01-02"))
    assert {r["started_at"][:10] for r in since} == {"2030-01-02", "2030-01-03"}
    both = history.history(cid, verdict="fail", since=parse_since("2030-01-01"), experiment="sensor-pipeline-silent-drop")
    assert [r["run_id"] for r in both] == ["drop-1"]  # the real run started before 2030
    assert history.history(cid, verdict="fail", since=parse_since("2999-01-01")) == []
    assert len(history.history(cid, verdict="pass", limit=2)) == 2


def test_cli_history_filters(tmp_path, runs_dir, capsys):
    db = str(tmp_path / "i.sqlite")
    main(["index", "add", str(runs_dir), "--db", db])
    capsys.readouterr()
    assert main(["history", "pipeline.rx_accounted", "--db", db, "--verdict", "FAIL", "--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)["results"]
    assert row["verdict"] == "fail"
    assert main(["history", "pipeline.rx_accounted", "--db", db, "--since", "2999-01-01"]) == 0  # empty, not an error
    assert "0 result(s)" in capsys.readouterr().out
    assert main(["history", "pipeline.rx_accounted", "--db", db, "--since", "soon"]) == 4
    assert "--since 'soon'" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["history", "pipeline.rx_accounted", "--db", db, "--verdict", "green"])
    assert "unknown verdict 'green'" in capsys.readouterr().err


def test_cli_errors_exit_4(tmp_path, runs_dir, capsys):
    db = str(tmp_path / "i.sqlite")
    assert main(["history", "x", "--db", db]) == 4
    assert "no run index" in capsys.readouterr().err
    main(["index", "add", str(runs_dir), "--db", db])
    capsys.readouterr()
    assert main(["history", "no.such.contract", "--db", db]) == 4
    assert "no contract 'no.such.contract'" in capsys.readouterr().err
    assert main(["index", "runs", "--db", db, "--since", "soon"]) == 4
    assert main(["index", "add", str(tmp_path / "missing"), "--db", db]) == 4
    with pytest.raises(SystemExit):
        main(["index", "runs", "--db", db, "--limit", "0"])


def test_ground_truth_is_stored_as_recorded(tmp_path, runs_dir):
    bundle = tmp_path / "b"
    shutil.copytree(_bundle(runs_dir, "sensor-pipeline-baseline"), bundle)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["ground_truth"] = {"target_subsystem": "proc", "target_interface": None}
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        idx.add([bundle])
        assert idx.runs()[0]["ground_truth"] == {"target_subsystem": "proc", "target_interface": None}


# -- prune --------------------------------------------------------------


def _clone(source: Path, dest: Path, *, run_id: str, started_at: str, seed: int | None = None) -> Path:
    """A copy of a bundle with a new run id and start time (the index reads, never verifies, bundles)."""
    shutil.copytree(source, dest)
    manifest = json.loads((dest / "manifest.json").read_text())
    manifest["run_id"], manifest["started_at"] = run_id, started_at
    if seed is not None:
        manifest["experiment"]["seed"] = seed
    (dest / "manifest.json").write_text(json.dumps(manifest))
    return dest


@pytest.fixture
def history(tmp_path, runs_dir):
    """Baseline x4 (seed 1234; the real run is the oldest) and one at seed 7, silent-drop x2; run ids distinct."""
    base = _bundle(runs_dir, "sensor-pipeline-baseline")
    drop = _bundle(runs_dir, "sensor-pipeline-silent-drop")
    root = tmp_path / "bundles"
    for day in range(1, 4):
        _clone(base, root / f"base{day}", run_id=f"base-{day}", started_at=f"2030-01-0{day}T00:00:00.000Z")
    _clone(base, root / "base-seed7", run_id="seed7-1", started_at="2030-01-01T00:00:00.000Z", seed=7)
    _clone(drop, root / "drop1", run_id="drop-1", started_at="2030-01-01T00:00:00.000Z")
    with RunIndex(tmp_path / "h.sqlite", create=True) as idx:
        idx.add([runs_dir, root])
        yield idx


def _counts(idx) -> tuple[int, int, int]:
    return tuple(idx._db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                 for t in ("runs", "contract_results", "hypotheses"))  # type: ignore[return-value]


def test_prune_keeps_newest_per_experiment_and_seed(history):
    before = _counts(history)
    assert before[0] == 7
    pruned, kept = history.prune(keep_last=2)
    # baseline seed 1234 has 4 runs (the real one plus three clones): the two oldest go.
    assert len(pruned) == 2 and kept == 5
    assert {d.experiment for d in pruned} == {"sensor-pipeline-baseline"} and {d.seed for d in pruned} == {1234}
    remaining = {r["run_id"] for r in history.runs(experiment="sensor-pipeline-baseline")}
    assert {"base-3", "base-2", "seed7-1"} <= remaining and "base-1" not in remaining
    after = _counts(history)
    assert after[0] == 5 and after[1] < before[1] and after[2] <= before[2]
    # nothing is left behind for a removed run
    for table in ("contract_results", "hypotheses"):
        orphans = history._db.execute(
            f"SELECT count(*) FROM {table} WHERE run_id NOT IN (SELECT run_id FROM runs)").fetchone()[0]
        assert orphans == 0


def test_prune_dry_run_changes_nothing(history):
    before = _counts(history)
    pruned, kept = history.prune(keep_last=1, dry_run=True)
    assert pruned and kept + len(pruned) == before[0]
    assert _counts(history) == before
    # the real run removes exactly what the dry run listed
    assert [d.run_id for d in history.prune(keep_last=1)[0]] == [d.run_id for d in pruned]


def test_prune_experiment_filter_and_idempotence(history):
    pruned, _ = history.prune(keep_last=1, experiment="sensor-pipeline-silent-drop")
    assert [d.run_id for d in pruned] == [] or all(d.experiment == "sensor-pipeline-silent-drop" for d in pruned)
    assert len(history.runs(experiment="sensor-pipeline-baseline")) == 5  # untouched
    history.prune(keep_last=1)
    assert history.prune(keep_last=1)[0] == []


def test_history_and_regressions_still_work_after_prune(history):
    history.prune(keep_last=2)
    rows = history.history("pipeline.rx_accounted", experiment="sensor-pipeline-baseline")
    assert len(rows) == 3  # two seed-1234 runs and the seed-7 run
    reports = analyze(history.runs())
    assert sorted((r.experiment, r.seed) for r in reports) == [
        ("sensor-pipeline-baseline", 7), ("sensor-pipeline-baseline", 1234), ("sensor-pipeline-silent-drop", 1234)]


def test_prune_errors(tmp_path, history):
    with pytest.raises(ConfigError, match="--keep-last 0"):
        history.prune(keep_last=0)
    with pytest.raises(ConfigError, match="no runs in the index for experiment 'nope'"):
        history.prune(keep_last=1, experiment="nope")
    with RunIndex(tmp_path / "empty.sqlite", create=True) as empty, pytest.raises(ConfigError, match="no runs in the index"):
        empty.prune(keep_last=1)


def test_prune_leaves_bundles_on_disk(history, tmp_path):
    bundles = sorted(p.name for p in (tmp_path / "bundles").iterdir())
    history.prune(keep_last=1)
    assert sorted(p.name for p in (tmp_path / "bundles").iterdir()) == bundles
    assert (tmp_path / "bundles" / "base1" / "manifest.json").is_file()


def test_cli_prune(tmp_path, runs_dir, history, capsys):
    db = str(history.path)
    assert main(["index", "prune", "--keep-last", "1", "--db", db, "--dry-run", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["dry_run"] is True and doc["kept"] == 3 and len(doc["pruned"]) == 4
    assert {"run_id", "bundle_path", "experiment", "seed", "started_at"} <= set(doc["pruned"][0])
    assert main(["index", "runs", "--db", db, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["runs"]) == 7
    assert main(["index", "prune", "--keep-last", "1", "--db", db]) == 0
    out = capsys.readouterr().out
    assert out.count("removed") == 5 and "removed 4 run(s), kept 3" in out and "bundles on disk are untouched" in out
    assert main(["index", "prune", "--keep-last", "1", "--db", db, "--experiment", "nope"]) == 4
    assert "no runs in the index for experiment 'nope'" in capsys.readouterr().err
    assert main(["index", "prune", "--keep-last", "1", "--db", str(tmp_path / "none.sqlite")]) == 4
    with pytest.raises(SystemExit):
        main(["index", "prune", "--db", db])  # --keep-last is required
    with pytest.raises(SystemExit):
        main(["index", "prune", "--keep-last", "0", "--db", db])


# -- import-suite ------------------------------------------------------


@pytest.fixture
def suite_out(tmp_path, runs_dir):
    """A suite output directory: two good bundles, one tampered, one with an unparseable manifest."""
    out = tmp_path / "suite-out"
    shutil.copytree(runs_dir, out)
    good = sorted(m.parent for m in out.glob("*/manifest.json"))
    assert len(good) == 2
    tampered = out / "tampered"
    shutil.copytree(good[0], tampered)
    with (tampered / "contracts.json").open("a") as fh:
        fh.write(" ")
    corrupt = out / "corrupt"
    corrupt.mkdir()
    (corrupt / "manifest.json").write_text("{not json")
    return out


def test_import_suite_reports_and_skips_bad_bundles(tmp_path, suite_out):
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        report = idx.import_suite(suite_out)
        assert (len(report.added), len(report.skipped), len(report.unreadable)) == (2, 0, 2)
        reasons = {b.name: why for b, why in report.unreadable}
        assert set(reasons) == {"tampered", "corrupt"}
        assert "contracts.json" in reasons["tampered"] and "verification" in reasons["tampered"]
        assert len(idx.runs()) == 2


def test_import_suite_is_idempotent(tmp_path, suite_out):
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        idx.import_suite(suite_out)
        before = _counts(idx)
        again = idx.import_suite(suite_out)
        assert (len(again.added), len(again.skipped), len(again.unreadable)) == (0, 2, 2)
        assert _counts(idx) == before


def test_import_suite_errors(tmp_path, runs_dir):
    with RunIndex(tmp_path / "i.sqlite", create=True) as idx:
        with pytest.raises(ConfigError, match="no such file or directory"):
            idx.import_suite(tmp_path / "missing")
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(ConfigError, match="no run bundles found"):
            idx.import_suite(empty)
        file = tmp_path / "f.txt"
        file.write_text("x")
        with pytest.raises(ConfigError, match="not a directory"):
            idx.import_suite(file)
        assert idx.runs() == []


def test_cli_import_suite(tmp_path, suite_out, capsys):
    db = tmp_path / "cli.sqlite"
    assert main(["index", "import-suite", str(suite_out), "--db", str(db)]) == 0
    text = capsys.readouterr().out
    assert "2 added, 0 skipped (already indexed), 2 unreadable" in text and "unreadable" in text
    assert main(["index", "import-suite", str(suite_out), "--db", str(db), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["added"], doc["skipped"], doc["unreadable"]) == (0, 2, 2)
    assert {Path(p["bundle"]).name for p in doc["problems"]} == {"tampered", "corrupt"}
    assert {b["status"] for b in doc["bundles"]} == {"skipped"}
    assert main(["index", "import-suite", str(tmp_path / "nope"), "--db", str(db)]) == 4


# -- CSV export ----------------------------------------------------------


def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    return rows[0], rows[1:]


def test_export_csv_row_counts_and_columns_match_the_index(tmp_path, index):
    counts = index.export_csv(tmp_path / "out")
    assert {t: n for t, n in counts.items() if t != "kpis"} == dict(zip(("runs", "contract_results", "hypotheses"), _counts(index)))
    assert counts["runs"] == 2
    for table, rows in counts.items():
        header, body = _read_csv(tmp_path / "out" / f"{table}.csv")
        assert header == [c[1] for c in index._db.execute(f"PRAGMA table_info({table})")]
        assert len(body) == rows
    header, body = _read_csv(tmp_path / "out" / "runs.csv")
    row = dict(zip(header, next(r for r in body if r[header.index("experiment")] == "sensor-pipeline-silent-drop")))
    stored = index.runs(experiment="sensor-pipeline-silent-drop")[0]
    assert (row["run_id"], row["verdict"], row["seed"]) == (stored["run_id"], "fail", "1234")
    assert json.loads(row["faults"]) == stored["faults"] and row["ground_truth"] == ""


def test_export_csv_round_trips_commas_quotes_and_newlines(tmp_path, index):
    nasty = 'dropped 3, "late"\nsecond line, ünïcode\r\nthird'
    index._db.execute("UPDATE contract_results SET summary = ? WHERE rowid = (SELECT min(rowid) FROM contract_results)",
                      (nasty,))
    index.export_csv(tmp_path / "out")
    header, body = _read_csv(tmp_path / "out" / "contract_results.csv")
    assert [r[header.index("summary")] for r in body].count(nasty) == 1
    assert all(len(r) == len(header) for r in body)


def test_export_csv_of_an_empty_index_writes_headers_only(tmp_path):
    with RunIndex(tmp_path / "empty.sqlite", create=True) as empty:
        assert empty.export_csv(tmp_path / "new" / "dir") == {"runs": 0, "contract_results": 0, "hypotheses": 0, "kpis": 0}
    for table in ("runs", "contract_results", "hypotheses", "kpis"):
        header, body = _read_csv(tmp_path / "new" / "dir" / f"{table}.csv")
        assert header and body == []


def test_export_csv_is_deterministic_and_replaces_files(tmp_path, index):
    index.export_csv(tmp_path / "out")
    first = {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()}
    index.export_csv(tmp_path / "out")
    assert {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()} == first
    assert sorted(first) == ["contract_results.csv", "hypotheses.csv", "kpis.csv", "runs.csv"]


def test_export_csv_target_that_is_a_file_is_a_config_error(tmp_path, index):
    target = tmp_path / "file"
    target.write_text("x")
    with pytest.raises(ConfigError, match="not a directory"):
        index.export_csv(target)


def test_cli_index_export(tmp_path, index, capsys):
    db, out = str(index.path), tmp_path / "csv"
    assert main(["index", "export", "--csv", str(out), "--db", db, "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["files"]["runs.csv"] == 2 and set(doc["files"]) == {"runs.csv", "contract_results.csv", "hypotheses.csv", "kpis.csv"}
    assert main(["index", "export", "--csv", str(out), "--db", db]) == 0
    assert "runs.csv (2 row(s))" in capsys.readouterr().out
    assert main(["index", "export", "--csv", str(out), "--db", str(tmp_path / "none.sqlite")]) == 4
    assert "no run index" in capsys.readouterr().err
    assert not (tmp_path / "none.sqlite").exists()
    with pytest.raises(SystemExit):
        main(["index", "export", "--db", db])  # --csv is required


# -- read-only SQL queries -----------------------------------------------


def test_query_joins_runs_and_contract_results(index):
    columns, rows = index.query(
        "SELECT r.experiment, c.contract_id, c.verdict FROM runs r JOIN contract_results c USING (run_id) "
        "WHERE c.verdict = 'fail' ORDER BY 1, 2;")
    assert columns == ["experiment", "contract_id", "verdict"]
    assert rows and {r[0] for r in rows} == {"sensor-pipeline-silent-drop"}
    expected = index._db.execute("SELECT count(*) FROM contract_results WHERE verdict = 'fail'").fetchone()[0]
    assert len(rows) == expected
    _, with_rows = index.query("-- count\nWITH f AS (SELECT run_id FROM contract_results WHERE verdict = 'fail') "
                               "SELECT count(*) AS n FROM f")
    assert with_rows == [(expected,)]


@pytest.mark.parametrize("sql, message", [
    ("DELETE FROM runs", "not delete"),
    ("DROP TABLE runs", "not drop"),
    ("INSERT INTO hypotheses VALUES ('x', 9, 's', 'i', 0.1)", "not insert"),
    ("PRAGMA user_version = 7", "not pragma"),
    ("", "empty statement"),
    ("  -- only a comment", "empty statement"),
    ("SELECT 1; DELETE FROM runs", "one statement"),
    ("WITH x AS (SELECT 1) DELETE FROM runs", "attempt to write|not authorized"),
    ("SELECT nope FROM runs", "no such column"),
])
def test_query_rejects_anything_but_one_select(index, sql, message):
    before = [tuple(r) for r in index._db.execute("SELECT run_id, verdict FROM runs ORDER BY run_id")]
    with pytest.raises(ConfigError, match=message):
        index.query(sql)
    assert [tuple(r) for r in index._db.execute("SELECT run_id, verdict FROM runs ORDER BY run_id")] == before
    assert index.query("SELECT 1")[1] == [(1,)]  # still usable after a rejection


def test_cli_index_query(tmp_path, index, capsys):
    db = str(index.path)
    sql = "SELECT experiment, verdict, seed FROM runs ORDER BY experiment"
    assert main(["index", "query", sql, "--db", db]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["experiment", "verdict", "seed"] and lines[-1] == "(2 row(s))"
    assert any(l.startswith("sensor-pipeline-silent-drop") and "fail" in l for l in lines)
    assert main(["index", "query", sql, "--db", db, "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["columns"] == ["experiment", "verdict", "seed"] and len(doc["rows"]) == 2
    assert {r["verdict"] for r in doc["rows"]} == {"pass", "fail"}
    assert main(["index", "query", "SELECT ground_truth, 'a,b' AS t FROM runs LIMIT 1", "--db", db, "--csv"]) == 0
    assert list(csv.reader(capsys.readouterr().out.splitlines())) == [["ground_truth", "t"], ["", "a,b"]]
    with pytest.raises(SystemExit):
        main(["index", "query", sql, "--db", db, "--json", "--csv"])


def test_cli_index_query_errors(tmp_path, index, capsys):
    db = str(index.path)
    assert main(["index", "query", "DELETE FROM runs", "--db", db]) == 4
    assert "single SELECT" in capsys.readouterr().err
    assert index._db.execute("SELECT count(*) FROM runs").fetchone()[0] == 2
    assert main(["index", "query", "SELECT 1", "--db", str(tmp_path / "none.sqlite")]) == 4
    assert "no run index" in capsys.readouterr().err
    assert not (tmp_path / "none.sqlite").exists()


# -- index verify -------------------------------------------------------


@pytest.fixture
def copied(tmp_path, runs_dir):
    """Two bundles copied to a scratch dir (so tests may damage them) and indexed."""
    root = tmp_path / "bundles"
    for name in ("sensor-pipeline-baseline", "sensor-pipeline-silent-drop"):
        shutil.copytree(_bundle(runs_dir, name), root / name)
    db = tmp_path / "v.sqlite"
    with RunIndex(db, create=True) as idx:
        idx.add([root])
    return root, db


def test_verify_intact_index_is_clean(copied, capsys):
    root, db = copied
    with RunIndex(db) as idx:
        assert {o.status for o in idx.verify()} == {"ok"}
    assert main(["index", "verify", "--db", str(db)]) == 0
    assert "2 run(s) checked, 2 ok, 0 missing or changed" in capsys.readouterr().out


def test_verify_reports_missing_and_tampered_bundles(copied, capsys):
    root, db = copied
    shutil.rmtree(root / "sensor-pipeline-baseline")
    (root / "sensor-pipeline-silent-drop" / "contracts.json").write_text("{}")
    assert main(["index", "verify", "--db", str(db), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert (doc["checked"], doc["ok"], doc["forgotten"]) == (2, 0, 0)
    by_exp = {p["experiment"]: p for p in doc["problems"]}
    assert by_exp["sensor-pipeline-baseline"]["status"] == "missing"
    assert by_exp["sensor-pipeline-silent-drop"]["status"] == "tampered"
    assert "modified: contracts.json" in by_exp["sensor-pipeline-silent-drop"]["details"]
    assert main(["index", "verify", "--db", str(db)]) == 1
    text = capsys.readouterr().out
    assert "missing" in text and "modified: contracts.json" in text


def test_verify_flags_added_file_and_unreadable_manifest(copied):
    root, db = copied
    (root / "sensor-pipeline-baseline" / "notes.txt").write_text("late")
    (root / "sensor-pipeline-silent-drop" / "manifest.json").write_text("not json")
    with RunIndex(db) as idx:
        by_exp = {o.experiment: o for o in idx.verify()}
    assert by_exp["sensor-pipeline-baseline"].status == "tampered"
    assert by_exp["sensor-pipeline-baseline"].problems == ["unexpected: notes.txt"]
    assert by_exp["sensor-pipeline-silent-drop"].status == "unreadable"


def test_verify_forget_removes_only_bad_runs_then_is_clean(copied, capsys):
    root, db = copied
    shutil.rmtree(root / "sensor-pipeline-baseline")
    with RunIndex(db) as idx:
        before = _counts(idx)
    assert main(["index", "verify", "--db", str(db), "--forget", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["forgotten"] == 1 and doc["problems"][0]["experiment"] == "sensor-pipeline-baseline"
    with RunIndex(db) as idx:
        assert [r["experiment"] for r in idx.runs()] == ["sensor-pipeline-silent-drop"]
        assert _counts(idx)[0] == 1 and _counts(idx)[1] < before[1]
        for table in ("contract_results", "hypotheses"):
            assert idx._db.execute(
                f"SELECT count(*) FROM {table} WHERE run_id NOT IN (SELECT run_id FROM runs)").fetchone()[0] == 0
    assert (root / "sensor-pipeline-silent-drop" / "manifest.json").is_file()  # bundles on disk untouched
    assert main(["index", "verify", "--db", str(db)]) == 0


def test_verify_without_forget_does_not_change_the_index(copied):
    root, db = copied
    shutil.rmtree(root / "sensor-pipeline-baseline")
    with RunIndex(db) as idx:
        before = _counts(idx)
        idx.verify()
        assert _counts(idx) == before


def test_verify_missing_index_exits_4(tmp_path, capsys):
    assert main(["index", "verify", "--db", str(tmp_path / "none.sqlite")]) == 4
    assert not (tmp_path / "none.sqlite").exists()


def test_verify_empty_index_is_clean(tmp_path):
    db = tmp_path / "e.sqlite"
    RunIndex(db, create=True).close()
    assert main(["index", "verify", "--db", str(db)]) == 0


# -- index summary ------------------------------------------------------


def test_summary_counts_and_missing_bundle(copied, capsys):
    root, db = copied
    shutil.rmtree(root / "sensor-pipeline-baseline")
    with RunIndex(db) as idx:
        doc = idx.summary()
    assert doc["runs"] == 2 and doc["experiments"] == 2
    assert doc["verdicts"] == {"fail": 1, "pass": 1}
    assert doc["first_started_at"] <= doc["last_started_at"]
    assert [m["experiment"] for m in doc["missing_bundles"]] == ["sensor-pipeline-baseline"]
    failing = doc["top_failing_contracts"]
    assert failing and all(c["failures"] >= 1 for c in failing)
    assert [c["failures"] for c in failing] == sorted((c["failures"] for c in failing), reverse=True)


def test_summary_cli_json_matches_text(copied, capsys):
    root, db = copied
    shutil.rmtree(root / "sensor-pipeline-baseline")
    assert main(["index", "summary", "--db", str(db), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert set(doc) == {"db", "runs", "experiments", "first_started_at", "last_started_at", "verdicts",
                        "missing_bundles", "top_failing_contracts"}
    assert main(["index", "summary", "--db", str(db)]) == 0
    text = capsys.readouterr().out
    assert f"runs      {doc['runs']} across {doc['experiments']} experiment(s)" in text
    assert "missing   1 bundle(s) no longer on disk" in text
    for c in doc["top_failing_contracts"]:
        assert c["contract_id"] in text


def test_summary_empty_index_is_zeros(tmp_path, capsys):
    db = tmp_path / "e.sqlite"
    RunIndex(db, create=True).close()
    assert main(["index", "summary", "--db", str(db), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["runs"] == 0 and doc["experiments"] == 0 and doc["verdicts"] == {}
    assert doc["first_started_at"] is None and doc["missing_bundles"] == [] and doc["top_failing_contracts"] == []
    assert main(["index", "summary", "--db", str(db)]) == 0
    assert "runs      0 across 0 experiment(s)" in capsys.readouterr().out


def test_summary_top_is_limited_to_ten(tmp_path, index):
    with sqlite3.connect(index.path) as raw:
        run_id = raw.execute("SELECT run_id FROM runs LIMIT 1").fetchone()[0]
        raw.executemany("INSERT INTO contract_results (run_id, contract_id, verdict) VALUES (?, ?, 'fail')",
                        [(run_id, f"zz.extra{i:02d}") for i in range(15)])
    top = RunIndex(index.path).summary()["top_failing_contracts"]
    assert len(top) == 10


def test_summary_missing_index_exits_4(tmp_path, capsys):
    assert main(["index", "summary", "--db", str(tmp_path / "none.sqlite")]) == 4
    assert "no run index" in capsys.readouterr().err
    assert not (tmp_path / "none.sqlite").exists()


# -- named queries ------------------------------------------------------

from crosslayer.core.results.presets import PRESETS, get_preset  # noqa: E402


@pytest.fixture
def preset_index(tmp_path, runs_dir):
    """Both suite runs plus a rerun of the silent-drop run whose contract verdicts differ (a flaky contract)."""
    drop = _bundle(runs_dir, "sensor-pipeline-silent-drop")
    root = tmp_path / "bundles"
    rerun = _clone(drop, root / "rerun", run_id="drop-rerun", started_at="2030-01-02T00:00:00.000Z")
    contracts = json.loads((rerun / "contracts.json").read_text())
    flipped = False
    for entry in contracts["contracts"]:
        result = entry["result"]
        if result.get("verdict") == "fail" and not flipped:
            result["verdict"], flipped = "pass", True
    (rerun / "contracts.json").write_text(json.dumps(contracts))
    assert flipped
    with RunIndex(tmp_path / "p.sqlite", create=True) as idx:
        idx.add([runs_dir, root])
        yield idx


@pytest.mark.parametrize("name", list(PRESETS))
def test_every_preset_runs_and_returns_its_documented_columns(preset_index, name):
    columns, rows = preset_index.query(get_preset(name).sql)
    assert tuple(columns) == PRESETS[name].columns
    assert rows or name == "unlocalized-failures"


def test_slowest_stages_orders_by_longest_and_covers_each_experiment(preset_index):
    _, rows = preset_index.query(PRESETS["slowest-stages"].sql)
    assert [r[4] for r in rows] == sorted((r[4] for r in rows), reverse=True)
    assert {r[0] for r in rows} == {"sensor-pipeline-baseline", "sensor-pipeline-silent-drop"}
    assert all(r[2] >= 1 and r[3] <= r[4] for r in rows)


def test_flaky_by_owner_counts_only_contracts_that_flipped(preset_index):
    _, rows = preset_index.query(PRESETS["flaky-by-owner"].sql)
    assert rows and sum(r[1] for r in rows) == 1
    owner, flaky, distinct, involved = rows[0]
    assert (flaky, distinct, involved) == (1, 1, 2)
    flipped = preset_index._db.execute(
        "SELECT owner FROM contract_results WHERE run_id = 'drop-rerun' AND verdict = 'pass' "
        "AND contract_id IN (SELECT contract_id FROM contract_results WHERE verdict = 'fail')").fetchall()
    assert owner in {r[0] for r in flipped}


def test_flaky_by_owner_is_empty_without_repeats(index):
    assert index.query(PRESETS["flaky-by-owner"].sql)[1] == []


def test_unlocalized_failures_lists_only_failing_runs_without_a_confident_localization(preset_index):
    with preset_index._db:
        preset_index._db.execute("UPDATE runs SET localization_status = NULL WHERE run_id = 'drop-rerun'")
        preset_index._db.execute("UPDATE runs SET localization_status = 'confident' WHERE experiment = "
                                 "'sensor-pipeline-silent-drop' AND run_id <> 'drop-rerun'")
    _, rows = preset_index.query(PRESETS["unlocalized-failures"].sql)
    assert [(r[1], r[4], r[6]) for r in rows] == [("sensor-pipeline-silent-drop", "missing", "drop-rerun")]
    assert rows[0][5] >= 1


def test_get_preset_unknown_name_lists_the_valid_ones():
    with pytest.raises(ConfigError, match="unknown preset 'nope'.*slowest-stages.*flaky-by-owner.*unlocalized-failures"):
        get_preset("nope")


def test_cli_named_and_list(preset_index, capsys):
    db = str(preset_index.path)
    assert main(["index", "query", "--list"]) == 0  # needs no index
    out = capsys.readouterr().out
    assert all(name in out for name in PRESETS) and "columns: owner, flaky_contracts" in out
    assert main(["index", "query", "--list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["presets"]
    assert [p["name"] for p in listed] == list(PRESETS)
    assert main(["index", "query", "--named", "slowest-stages", "--db", db, "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert tuple(doc["columns"]) == PRESETS["slowest-stages"].columns and doc["rows"]
    assert main(["index", "query", "--named", "flaky-by-owner", "--db", db]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "(1 row(s))"


@pytest.mark.parametrize("argv, message", [
    (["--named", "nope"], "unknown preset 'nope'"),
    (["--named", "slowest-stages", "SELECT 1"], "exactly one of"),
    ([], "exactly one of"),
    (["--list", "--named", "slowest-stages"], "--list cannot be combined"),
])
def test_cli_named_errors_exit_4(preset_index, capsys, argv, message):
    assert main(["index", "query", *argv, "--db", str(preset_index.path)]) == 4
    assert message in capsys.readouterr().err


def test_cli_named_on_a_missing_index_exits_4(tmp_path, capsys):
    assert main(["index", "query", "--named", "slowest-stages", "--db", str(tmp_path / "none.sqlite")]) == 4
    assert "no run index" in capsys.readouterr().err


def test_runs_filter_by_contract_and_contract_verdict(history):
    cid = "pipeline.rx_accounted"
    everyone = history.runs()
    with_it = history.runs(contracts=[cid])
    assert {r["run_id"] for r in with_it} == {r["run_id"] for r in everyone if cid in {c["contract_id"] for c in r["contracts"]}}
    failed = history.runs(contracts=[cid], verdict="fail")
    assert {r["experiment"] for r in failed} == {"sensor-pipeline-silent-drop"}
    verdict_of = lambda r: next(c["verdict"] for c in r["contracts"] if c["contract_id"] == cid)  # noqa: E731
    assert {verdict_of(r) for r in history.runs(contracts=[cid], verdict="pass")} == {"pass"}
    assert history.runs(contracts=[cid], verdict="skipped") == []
    # Any match, newest first, combined with the other filters.
    other = next(c["contract_id"] for r in everyone for c in r["contracts"] if c["contract_id"] != cid)
    assert {r["run_id"] for r in history.runs(contracts=[cid, other])} >= {r["run_id"] for r in with_it}
    assert len(history.runs(contracts=[cid], limit=2)) == 2
    assert {r["experiment"] for r in history.runs(contracts=[cid], experiment="sensor-pipeline-baseline")} == {
        "sensor-pipeline-baseline"}
    assert history.runs(contracts=[cid], since=parse_since("2999-01-01")) == []


def test_cli_index_runs_contract(tmp_path, runs_dir, capsys):
    db = str(tmp_path / "i.sqlite")
    main(["index", "add", str(runs_dir), "--db", db])
    capsys.readouterr()
    cid = "pipeline.rx_accounted"
    assert main(["index", "runs", "--db", db, "--contract", cid, "--verdict", "fail", "--json"]) == 0
    [run] = json.loads(capsys.readouterr().out)["runs"]
    assert run["experiment"] == "sensor-pipeline-silent-drop"
    assert main(["index", "runs", "--db", db, "--contract", cid]) == 0
    assert "2 run(s)" in capsys.readouterr().out
    # The run verdict filter is still the default meaning without --contract.
    assert main(["index", "runs", "--db", db, "--verdict", "skipped"]) == 0
    assert "0 run(s)" in capsys.readouterr().out
    assert main(["index", "runs", "--db", db, "--contract", cid, "--contract", "no.such", "--contract", "nope.too"]) == 4
    err = capsys.readouterr().err
    assert "'no.such'" in err and "'nope.too'" in err and cid not in err
    with pytest.raises(SystemExit):
        main(["index", "runs", "--db", db, "--contract", cid, "--verdict", "green"])
    assert "unknown verdict 'green'" in capsys.readouterr().err
