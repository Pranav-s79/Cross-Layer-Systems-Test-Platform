"""Old runs go, with a record of it; what is new, still failing or still to be announced stays."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from crosslayer.cli import main

from .conftest import running, variant

YEARS_AGO = "2020-01-0{}T00:00:00.000Z"


@pytest.fixture
def old(live, bundles, tmp_path):
    """Four passing runs of one experiment from 2020, then today's run; and an old failure that never recovered."""
    for day in range(1, 5):
        assert live.push(variant(bundles["pass"], tmp_path, f"OLD-{day}", started_at=YEARS_AGO.format(day))).status == 201
    assert live.push(bundles["pass"]).status == 201
    for day in (1, 2):
        assert live.push(variant(bundles["fail"], tmp_path, f"BAD-{day}", started_at=YEARS_AGO.format(day), experiment="broken")).status == 201
    return live


def stored(live) -> set[str]:
    return {r["run_id"] for r in live.api("GET", "/runs", "vera").json["runs"]}


def retention(live, capsys, *args: str) -> list[str]:
    capsys.readouterr()
    assert main(["retention", "--data", str(live.service.store.data), "--older-than-days", "30", "--json", *args]) == 0
    return [r["run_id"] for r in json.loads(capsys.readouterr().out)["runs"]]


def test_a_dry_run_lists_and_deletes_nothing(old, capsys):
    before = stored(old)
    assert retention(old, capsys, "--keep-last", "2", "--dry-run") == ["OLD-1", "OLD-2", "OLD-3"]
    assert stored(old) == before


def test_old_runs_go_and_the_rest_still_works(old, capsys):
    before = stored(old)
    folders = len(list((old.service.store.data / "bundles").iterdir()))
    assert retention(old, capsys, "--keep-last", "2") == ["OLD-1", "OLD-2", "OLD-3"]
    assert before - stored(old) == {"OLD-1", "OLD-2", "OLD-3"}
    assert len(list((old.service.store.data / "bundles").iterdir())) == folders - 3
    assert old.api("GET", "/runs/OLD-1", "vera").status == 404 and old.api("GET", "/runs/OLD-4", "vera").status == 200
    assert old.api("GET", "/overview", "vera").status == 200
    assert [o for _, action, o, _ in old.audit() if action == "bundle.delete" and o.startswith("run OLD-1 ")]
    assert main(["audit", "verify", "--data", str(old.service.store.data)]) == 0
    assert retention(old, capsys, "--keep-last", "2") == []


def test_the_run_where_an_open_failure_began_is_kept(old, capsys):
    assert "BAD-1" not in retention(old, capsys, "--keep-last", "1")  # both seeds and contracts still fail since then


def test_a_deleted_run_can_be_uploaded_again(old, capsys, bundles, tmp_path):
    retention(old, capsys, "--keep-last", "1")
    assert old.push(tmp_path / "OLD-1").status == 201 and "OLD-1" in stored(old)


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH")
def test_a_service_can_insist_on_signed_bundles(bundles, tmp_path):
    for name in ("ci", "other"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / name)], check=True, stdin=subprocess.DEVNULL)
    signers = tmp_path / "allowed"
    signers.write_text(f"ci@example.com {(tmp_path / 'ci.pub').read_text()}", encoding="utf-8")
    with running(tmp_path / "data", signers=signers) as live:
        live.token("ci", "uploader")
        run = variant(bundles["pass"], tmp_path, "RUN-1")
        refused = live.push(run)
        assert (refused.status, refused.json["error"]["code"]) == (422, "not_signed")
        main(["sign", str(run), "--key", str(tmp_path / "other")])
        assert live.push(run).status == 422
        main(["sign", str(run), "--key", str(tmp_path / "ci")])
        assert live.push(run).status == 201
        assert live.audit()[-1][3].endswith("signed by ci@example.com")
