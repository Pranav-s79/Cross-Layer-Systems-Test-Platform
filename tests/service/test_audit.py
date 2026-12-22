"""The audit log notices a changed, removed or invented entry, and the command says so with its exit code."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.service import audit
from crosslayer.service.store import Store


@pytest.fixture
def data(tmp_path) -> Path:
    """A data directory whose log holds six entries, as `crosslayer token create` writes them."""
    for n in range(6):
        assert main(["token", "create", f"person-{n}", "--role", "viewer", "--data", str(tmp_path)]) == 0
    return tmp_path


def _tamper(data: Path, *statements: str) -> None:
    """What somebody with the database file can do: drop the triggers, then change it."""
    db = sqlite3.connect(next(data.glob("service*.sqlite")))
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit'").fetchall():
        db.execute(f"DROP TRIGGER {name}")
    for statement in statements:
        db.execute(statement)
    db.commit()
    db.close()


def _verify(data: Path, capsys, *more: str) -> tuple[int, dict]:
    capsys.readouterr()
    code = main(["audit", "verify", "--data", str(data), "--json", *more])
    return code, json.loads(capsys.readouterr().out)


def test_an_untouched_log_verifies_and_shows_its_head(data, capsys):
    code, report = _verify(data, capsys)
    assert code == 0 and report["intact"] and report["entries"] == 6 and report["head"].startswith("6:")
    assert _verify(data, capsys, "--expect", report["head"])[0] == 0
    capsys.readouterr()
    assert main(["audit", "verify", "--data", str(data)]) == 0
    assert "6 entries, chain intact" in capsys.readouterr().out


@pytest.mark.parametrize(("statement", "says"), [
    ("UPDATE audit SET actor = 'somebody else' WHERE seq = 3", "changed: entry 3"),
    ("UPDATE audit SET at = '2020-01-01T00:00:00.000Z' WHERE seq = 3", "changed: entry 3"),
    ("DELETE FROM audit WHERE seq = 3", "missing: entries 3 to 3"),
    ("DELETE FROM audit WHERE seq = 1", "missing: entries 1 to 1"),
    ("DELETE FROM audit WHERE seq > 4", "missing: the newest entries, 5 to 6"),
    ("DELETE FROM audit", "missing: the newest entries, 1 to 6"),
])
def test_a_changed_or_removed_entry_is_found_and_named(data, capsys, statement, says):
    _tamper(data, statement)
    code, report = _verify(data, capsys)
    assert code == 1 and not report["intact"] and any(says in p for p in report["problems"]), report["problems"]


def test_an_entry_resealed_after_a_change_breaks_the_next_link(data, capsys):
    """Recomputing the hash of the changed entry alone does not hide it."""
    with Store(data).read() as db:
        row = dict(db.execute("SELECT * FROM audit WHERE seq = 3").fetchone())
    row["object"] = "innocent"
    _tamper(data, f"UPDATE audit SET object = 'innocent', hash = '{audit._seal(row['prev'], row)}' WHERE seq = 3")
    code, report = _verify(data, capsys)
    assert code == 1 and report["problems"] == ["broken link: entry 4 does not follow the entry before it"]


def test_a_completely_rewritten_log_is_found_only_with_a_head_noted_elsewhere(data, capsys):
    """The limit of a hash chain, stated as a test: whoever can rewrite everything can also make it consistent."""
    head = _verify(data, capsys)[1]["head"]
    _tamper(data, "DELETE FROM audit", "DELETE FROM sqlite_sequence WHERE name = 'audit'")
    with Store(data).write() as db:
        for n in range(7):
            audit.append(db, "nobody", "nothing", f"entry {n}")
    assert _verify(data, capsys)[0] == 0
    code, report = _verify(data, capsys, "--expect", head)
    assert code == 1 and "entry 6 with the expected hash is not in the log" in report["problems"][0]


def test_the_database_itself_refuses_to_edit_or_delete_entries(data):
    for statement in ("UPDATE audit SET actor = 'x' WHERE seq = 1", "DELETE FROM audit WHERE seq = 1"):
        with pytest.raises(sqlite3.DatabaseError), Store(data).write() as db:
            db.execute(statement)


def test_a_wrong_argument_or_directory_is_a_configuration_error(data, tmp_path, capsys):
    assert main(["audit", "verify", "--data", str(data), "--expect", "latest"]) == 4
    assert main(["audit", "verify", "--data", str(tmp_path / "nowhere")]) == 4
    assert not (tmp_path / "nowhere").exists(), "verifying creates nothing"
    capsys.readouterr()


def test_every_kind_of_change_to_the_service_leaves_an_entry(live, bundles, tmp_path):
    live.push(bundles["pass"])
    live.push(b"not a zip")
    browser = live.browser("vera")
    browser.request("POST", "/logout", {"csrf": browser.csrf("/")})
    main(["token", "revoke", live.tokens["ci"].split("_")[1], "--data", str(live.service.store.data)])
    live.api("GET", "/overview", "ci")
    seen = [(a, r) for _, a, _, r in live.audit()]
    for action, result in (("token.create", ""), ("bundle.upload", "stored"), ("bundle.upload", "rejected"), ("login", "ok"),
                           ("logout", "ok"), ("token.revoke", "ok"), ("access", "denied: revoked")):
        assert any(a == action and r.startswith(result) for a, r in seen), (action, seen)
    text = str(live.audit())
    assert all(token.split("_", 2)[2] not in text for token in live.tokens.values()), "no token"
    with live.service.store.read() as db:
        assert audit.verify(db).problems == []
