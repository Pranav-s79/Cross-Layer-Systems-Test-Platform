"""Uploading a bundle: what is accepted, and every hostile archive that must not be."""

from __future__ import annotations

import datetime as dt
import io
import shutil
import socket
import stat
import struct
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from crosslayer.core.artifacts.bundle import MANIFEST, sha256_file, verify_bundle
from crosslayer.service.server import Service
from crosslayer.service.store import timestamp
from crosslayer.service.uploads import Limits, Rejected, check, unpack

from tests.service.conftest import Live, edit_json, reseal, running, variant, zipped


@pytest.fixture(scope="module")
def strict(tmp_path_factory):
    """One service for all the refusals: each must leave it as empty as it was."""
    with running(tmp_path_factory.mktemp("strict") / "data") as it:
        it.token("ci", "uploader")
        yield it


def _stored(live: Live) -> list[str]:
    """Everything an accepted upload leaves behind: directories, index rows, records."""
    with live.service.store.read() as db, live.service.store.index() as index:
        found = [r["run_id"] for r in db.execute("SELECT run_id FROM bundles")] + [r["run_id"] for r in index.runs()]
    return found + [p.name for p in (live.service.store.data / "bundles").iterdir()]


def _refused(live: Live, archive: bytes, status: int, code: str) -> str:
    """The upload is refused with this code, and nothing of it remains anywhere."""
    answer = live.push(archive)
    assert (answer.status, answer.json["error"]["code"]) == (status, code), answer.text
    assert _stored(live) == [] and list(live.service.store.staging.iterdir()) == []
    assert live.audit()[-1][1:] == ("bundle.upload", "a bundle", f"rejected: {code}")
    return answer.json["error"]["message"]


# -- accepted --------------------------------------------------------------


def test_an_exported_bundle_is_verified_stored_by_digest_and_listed(live, bundles):
    answer = live.push(bundles["fail"])
    run_id, digest = bundles["fail"].name, sha256_file(bundles["fail"] / MANIFEST)
    assert answer.status == 201
    assert answer.json == {"run_id": run_id, "experiment": "sensor-pipeline-silent-drop", "verdict": "fail", "stored": True,
                           "url": f"{live.server.local_url}/runs/{run_id}"}
    stored = live.service.store.bundle_dir(digest)
    assert verify_bundle(stored) == [] and not (stored / "work").exists()
    assert not stat.S_IMODE((stored / MANIFEST).stat().st_mode) & stat.S_IWUSR
    run = live.api("GET", f"/runs/{run_id}", "vera").json
    assert run["digest"] == f"sha256:{digest}" and run["uploaded_by"].startswith("ci (")
    assert {c["contract_id"] for c in run["contracts"] if c["verdict"] == "fail"} == {
        "pipeline.rx_accounted", "pipeline.counter_conservation"}
    assert run["first_failure"]["raw_line"].endswith("RX seq=162 len=8 crc=0x26") and run["suspects"][0]["subsystem"] == "sensor_rx"
    assert [r["run_id"] for r in live.api("GET", "/runs?verdict=fail", "vera").json["runs"]] == [run_id]


def test_uploading_the_same_bundle_again_changes_nothing_even_repacked(live, bundles):
    live.push(bundles["fail"])
    before, audited = _stored(live), len(live.audit())
    for again in (live.push(bundles["fail"]), live.push(zipped(bundles["fail"]))):
        assert again.status == 200 and again.json["stored"] is False
    assert _stored(live) == before and len(live.audit()) == audited


def test_concurrent_uploads_of_one_bundle_store_it_once(live, bundles):
    archive = zipped(bundles["fail"])
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda _: live.push(archive), range(6)))
    assert sorted(a.status for a in answers) == [200] * 5 + [201]
    assert len(_stored(live)) == 3 and list(live.service.store.staging.iterdir()) == []
    assert [a for _, a, *_ in live.audit()].count("bundle.upload") == 1


def test_another_bundle_with_a_stored_run_id_is_a_conflict(live, bundles, tmp_path):
    live.push(bundles["pass"])
    impostor = variant(bundles["fail"], tmp_path, bundles["pass"].name)
    answer = live.push(impostor)
    assert (answer.status, answer.json["error"]["code"]) == (409, "run_id_taken")
    assert live.api("GET", f"/runs/{bundles['pass'].name}", "vera").json["verdict"] == "pass"


def test_a_download_is_the_bundle_that_was_uploaded(live, bundles, tmp_path):
    live.push(bundles["fail"])
    run_id = bundles["fail"].name
    for answer in (live.api("GET", f"/runs/{run_id}/bundle", "vera"), live.browser("vera").get(f"/runs/{run_id}/bundle.zip")):
        assert answer.status == 200 and answer.headers["Content-Disposition"] == f'attachment; filename="{run_id}.zip"'
        zipfile.ZipFile(io.BytesIO(answer.body)).extractall(tmp_path)
        assert sha256_file(tmp_path / run_id / MANIFEST) == sha256_file(bundles["fail"] / MANIFEST) and verify_bundle(tmp_path / run_id) == []
        shutil.rmtree(tmp_path / run_id)
    assert list(live.service.store.staging.iterdir()) == []


def test_a_crash_between_storing_and_recording_is_repaired_by_the_retry(live, bundles, monkeypatch):
    from crosslayer.service import notify
    with monkeypatch.context() as broken:
        broken.setattr(notify, "record", lambda *a: 1 / 0)
        assert live.push(bundles["fail"]).status == 500
    assert live.api("GET", "/runs", "vera").json["runs"] == [], "a run that was not recorded is not shown"
    assert live.push(bundles["fail"]).json["stored"] is True
    assert len(live.api("GET", "/runs", "vera").json["runs"]) == 1


def test_a_lost_index_is_rebuilt_from_the_stored_bundles(tmp_path, bundles):
    with running(tmp_path / "data") as live:
        live.token("ci", "uploader")
        live.push(bundles["fail"])
    live.service.store.index_path.unlink()
    with running(tmp_path / "data") as again:
        assert [r["run_id"] for r in again.api("GET", "/runs", live.tokens["ci"]).json["runs"]] == [bundles["fail"].name]


# -- refused: the archive --------------------------------------------------


@pytest.mark.parametrize("name", [
    "../evil.txt", "{run}/../../evil.txt", "/etc/evil", "C:/evil.txt", "{run}\\..\\..\\evil.txt", "\\\\host\\share\\evil", "{run}/a:stream",
    "{run}/con", "{run}/NUL.txt", "{run}/dot.", "{run}//double", "{run}/tab\there", "./evil"])
def test_a_path_that_could_leave_the_store_is_refused(strict, bundles, tmp_path, name):
    archive = zipped(bundles["pass"], {name.replace("{run}", bundles["pass"].name): b"x"})
    _refused(strict, archive, 422, "unsafe_path")
    assert not list(tmp_path.rglob("evil*"))


def test_a_name_hiding_behind_a_nul_byte_is_refused(strict, bundles):
    archive = zipped(bundles["pass"], {f"{bundles['pass'].name}/okXevil": b"x"}).replace(b"/okXevil", b"/ok\0evil")
    _refused(strict, archive, 422, "unsafe_path")


def test_a_symlink_is_refused(strict, bundles):
    out = io.BytesIO(zipped(bundles["pass"]))
    with zipfile.ZipFile(out, "a") as zf:
        info = zipfile.ZipInfo(f"{bundles['pass'].name}/raw_artifacts/link")
        info.create_system, info.external_attr = 3, (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    _refused(strict, out.getvalue(), 422, "not_a_file")


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_two_entries_for_one_file_are_refused(strict, bundles):
    run = bundles["pass"].name
    for name in (f"{run}/contracts.json", f"{run}/CONTRACTS.json", f"{run}/contracts.json/inner"):
        _refused(strict, zipped(bundles["pass"], {name: b"{}"}), 422, "duplicate_name")


def test_a_zip_bomb_is_refused_before_it_is_unpacked(tmp_path, bundles):
    bomb = zipped(bundles["pass"], {f"{bundles['pass'].name}/raw_artifacts/zeros": b"\0" * 3_000_000})
    assert len(bomb) < 200_000
    limits = Limits(upload_bytes=1_000_000, ratio_free_bytes=1_000_000, ratio=10)
    with running(tmp_path / "data", limits=limits) as live:
        live.token("ci", "uploader")
        assert "unpacks to" in _refused(live, bomb, 413, "too_large_unpacked")
        assert live.push(bundles["pass"]).status == 201, "the same bundle without the bomb is fine"


def test_an_entry_that_lies_about_its_size_writes_no_more_than_it_declared(tmp_path, bundles):
    name = f"{bundles['pass'].name}/raw_artifacts/zeros"
    data = bytearray(zipped(bundles["pass"], {name: b"\0" * 1_000_000}))
    at = data.rindex(b"PK\x01\x02", 0, data.rindex(name.encode()))
    data[at + 24:at + 28] = struct.pack("<L", 10)
    (tmp_path / "b.zip").write_bytes(data)
    with pytest.raises(Rejected, match="not a readable zip"):
        unpack(tmp_path / "b.zip", tmp_path / "out", Limits())
    assert (tmp_path / "out" / name).stat().st_size <= 10


def test_too_many_files_are_refused_before_the_directory_is_read(tmp_path, bundles, monkeypatch):
    many = zipped(bundles["pass"], {f"{bundles['pass'].name}/raw_artifacts/{i}": b"" for i in range(60)})
    with running(tmp_path / "data", limits=Limits(files=50)) as live:
        live.token("ci", "uploader")
        monkeypatch.setattr("crosslayer.service.uploads.unpack", lambda *a: pytest.fail("the archive was opened"))
        _refused(live, many, 413, "too_many_files")


@pytest.mark.parametrize("body, code", [
    (b"not a zip at all", "bad_archive"), (b"PK\x05\x06" + b"\0" * 18, "not_a_bundle"), (b"PK\x05\x06" + b"\xff" * 18, "bad_archive")])
def test_something_that_is_not_a_bundle_archive_is_refused(strict, body, code):
    _refused(strict, body, 422, code)


def test_two_bundles_or_stray_files_in_one_archive_are_refused(strict, bundles):
    _refused(strict, zipped(bundles["pass"], {"other/manifest.json": b"{}"}), 422, "not_a_bundle")
    _refused(strict, zipped(bundles["pass"], {"stray.txt": b"x"}), 422, "not_a_bundle")


def test_a_body_over_the_limit_is_refused_without_reading_it(tmp_path, bundles):
    with running(tmp_path / "data", limits=Limits(upload_bytes=10_000)) as live:
        live.token("ci", "uploader")
        _refused(live, zipped(bundles["pass"]), 413, "too_large")
        # A length alone is enough: this client sends no body and still gets its answer.
        with socket.create_connection(live.server.server_address[:2], timeout=10) as s:
            s.sendall(f"POST /api/v1/bundles HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {live.tokens['ci']}\r\n"
                      "Content-Length: 999999999999\r\n\r\n".encode())
            assert s.recv(100).startswith(b"HTTP/1.1 413 ")


def test_a_body_cut_short_is_refused_and_leaves_nothing(strict, bundles):
    archive = zipped(bundles["pass"])
    with socket.create_connection(strict.server.server_address[:2], timeout=10) as s:
        s.sendall(f"POST /api/v1/bundles HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {strict.tokens['ci']}\r\n"
                  f"Content-Length: {len(archive)}\r\n\r\n".encode() + archive[:5000])
        s.shutdown(socket.SHUT_WR)
        assert s.recv(100).startswith(b"HTTP/1.1 400 ")
    assert _stored(strict) == [] and list(strict.service.store.staging.iterdir()) == []


# -- refused: the bundle ---------------------------------------------------


def test_a_tampered_bundle_is_refused_and_names_the_file(strict, bundles, tmp_path):
    copy = tmp_path / "copy" / bundles["fail"].name
    shutil.copytree(bundles["fail"], copy, ignore=shutil.ignore_patterns("work"))
    log = copy / "raw_artifacts" / "sim.log"
    log.write_bytes(log.read_bytes().replace(b"seq=162", b"seq=163"))
    assert "modified: raw_artifacts/sim.log" in _refused(strict, zipped(copy), 422, "not_intact")
    log.unlink()
    assert "missing: raw_artifacts/sim.log" in _refused(strict, zipped(copy), 422, "not_intact")


@pytest.mark.parametrize("name", ["raw_artifacts/extra.log", "work/hidden.exe"])
def test_a_file_the_manifest_does_not_list_is_refused(strict, bundles, name):
    archive = zipped(bundles["pass"], {f"{bundles['pass'].name}/{name}": b"x"})
    assert f"unexpected: {name}" in _refused(strict, archive, 422, "not_intact")


def test_a_manifest_cannot_make_the_service_read_files_outside_the_bundle(strict, bundles, tmp_path, monkeypatch):
    secret = tmp_path / "secret.txt"
    secret.write_text("x", encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr("crosslayer.core.artifacts.bundle.sha256_file", lambda p: opened.append(str(p)) or "")
    for path in ("../../../secret.txt", str(secret), "\\\\evil.example\\share\\x"):
        copy = tmp_path / "copy" / bundles["pass"].name
        shutil.copytree(bundles["pass"], copy, ignore=shutil.ignore_patterns("work"))
        edit_json(copy / MANIFEST, lambda m: m["files"].append({"path": path, "bytes": 1, "sha256": "0" * 64}))
        _refused(strict, zipped(copy), 422, "not_intact")
        shutil.rmtree(copy)
    assert opened == []


def _set(*keys):
    """An edit that replaces the value at ``keys[:-1]`` with ``keys[-1]``."""
    def change(doc):
        *path, last, value = keys
        for key in path:
            doc = doc[key]
        doc[last] = value
    return change


@pytest.mark.parametrize("change", [
    _set("run_id", "../x"), _set("run_id", None), _set("run_id", "a" * 200), _set("started_at", "yesterday"), _set("started_at", "9999-99-99T00:00:00Z"),
    _set("experiment", "name", {"a": 1}), _set("experiment", "seed", 2**70), _set("verdict", "great"), _set("events", None),
    _set("localization", {"top": [{"subsystem": 1}]}), _set("adapter", [])], ids=lambda c: "")
def test_a_manifest_of_the_wrong_shape_is_refused(bundles, tmp_path, change):
    with pytest.raises(Rejected) as refused:
        check(variant(bundles["pass"], tmp_path, "x", manifest=change))
    assert (refused.value.status, refused.value.code) == (422, "malformed_bundle")


@pytest.mark.parametrize("change", [
    _set("contracts", 0, "result", "owner", ["a"]), _set("contracts", 0, "result", "findings", {}), _set("contracts", {}),
    _set("contracts", 0, "result", "title", "\ud800"), _set("contracts", 0, "result", "first_violation_ns", 1.5),
    _set("contracts", 0, "result", "findings", [{"kind": "violation", "message": "m", "evidence": [{"event_id": 1}]}]),
    _set("contracts", 0, "result", "contract_id", "pipeline.latency_p99")], ids=lambda c: "")
def test_contract_results_of_the_wrong_shape_are_refused(bundles, tmp_path, change):
    with pytest.raises(Rejected) as refused:
        check(variant(bundles["pass"], tmp_path, "x", contracts=change))
    assert refused.value.code == "malformed_bundle"


@pytest.mark.parametrize("text", ["", "[]", "{", "[" * 100_000, '{"contracts": ' + "[" * 100_000, "\ufeff{}"], ids=range(6))
def test_documents_that_are_not_json_objects_are_refused(bundles, tmp_path, text):
    copy = variant(bundles["pass"], tmp_path, "x")
    for name in ("contracts.json", MANIFEST):
        (copy / name).write_text(text, encoding="utf-8")
        with pytest.raises(Rejected) as refused:
            check(reseal(copy) if name != MANIFEST else copy)
        assert refused.value.code == "malformed_bundle"


def test_a_run_from_the_future_is_refused_because_it_would_hide_later_ones(bundles, tmp_path):
    soon, later = timestamp(dt.timedelta(minutes=30)), timestamp(dt.timedelta(hours=2))
    assert check(variant(bundles["pass"], tmp_path, "soon", started_at=soon)).run_id == "soon"
    with pytest.raises(Rejected) as refused:
        check(variant(bundles["pass"], tmp_path, "later", started_at=later))
    assert refused.value.code == "clock"


def test_uploads_keep_working_while_pages_are_read(live, bundles, tmp_path):
    """Readers and writers of the two databases do not lock each other out."""
    runs = [variant(bundles["pass"], tmp_path, f"run-{i}", started_at=f"2026-01-0{i + 1}T00:00:00.000Z") for i in range(4)]
    stop, bad = threading.Event(), []

    def read() -> None:
        while not stop.is_set():
            if (status := live.api("GET", "/overview", "vera").status) != 200:
                bad.append(status)

    readers = [threading.Thread(target=read) for _ in range(3)]
    for t in readers:
        t.start()
    try:
        assert [live.push(run).status for run in runs] == [201] * 4
    finally:
        stop.set()
        for t in readers:
            t.join()
    assert bad == []


def test_a_second_service_on_the_same_directory_is_refused(live):
    from crosslayer.core.errors import ConfigError
    with pytest.raises(ConfigError, match="already using"):
        Service(Path(live.service.store.data))

