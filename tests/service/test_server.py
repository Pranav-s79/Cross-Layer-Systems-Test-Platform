"""The server and the commands around it: requests nobody should send, health, metrics, `serve`, `push`, `token`."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.export import export_bundle
from crosslayer.core.contracts.loader import load_contracts_file
from crosslayer.core.errors import ConfigError
from crosslayer.service import client
from crosslayer.service.server import Server, Service

from .conftest import RX, eventually, running, variant

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
}


@pytest.fixture(scope="module")
def shared(tmp_path_factory, bundles):
    with running(tmp_path_factory.mktemp("server") / "data") as live:
        for name, role in (("vera", "viewer"), ("ci", "uploader"), ("root", "admin")):
            live.token(name, role)
        live.push(bundles["fail"])
        yield live


def _raw(live, request: bytes) -> bytes:
    with socket.create_connection(live.server.server_address[:2], timeout=20) as s:
        s.sendall(request)
        answer = b""
        while chunk := s.recv(65536):
            answer += chunk
    return answer


# -- requests nobody should send ---------------------------------------------


@pytest.mark.parametrize(("request_bytes", "status"), [
    (b"GARBAGE\r\n\r\n", 400),
    (b"GET / HTTP/9.9\r\n\r\n", 505),
    (b"GET / HTTP/1.1\r\n" + b"X-Many: 1\r\n" * 200 + b"\r\n", 431),
    (b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n", 414),
    (b"BREW / HTTP/1.1\r\nHost: x\r\n\r\n", 501),
    (b"GET /%ff HTTP/1.1\r\nHost: x\r\n\r\n", 400),
    (b"GET /%00 HTTP/1.1\r\nHost: x\r\n\r\n", 400),
    (b"GET /runs%0d%0aSet-Cookie:x HTTP/1.1\r\nHost: x\r\n\r\n", 400),
    (b"GET http://[bad/ HTTP/1.1\r\nHost: x\r\n\r\n", 400),
    (b"GET //evil.example/ HTTP/1.1\r\nHost: x\r\n\r\n", 404),
    (b"GET /\r\n\r\n", 303),
    (b"GET /login?" + b"&".join(b"a%d=1" % n for n in range(50)) + b" HTTP/1.1\r\nHost: x\r\n\r\n", 400),
    (b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: ten\r\n\r\n", 400),
    (b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: -1\r\n\r\n", 400),
    (b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nab", 400),
    (b"POST /login HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", 400),
    (b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 99999999\r\n\r\n", 413),
    (b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 4\r\n\r\n\xff\xfe=%", 400),
    (b"DELETE /runs HTTP/1.1\r\nHost: x\r\n\r\n", 501),
    (b"POST /runs HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n", 405),
], ids=lambda v: None if isinstance(v, int) else v[:24].decode("latin-1").strip().replace("\r\n", " "))
def test_a_malformed_request_gets_a_client_error_with_the_usual_headers(shared, request_bytes, status):
    answer = _raw(shared, request_bytes)
    assert answer.startswith(b"HTTP/1.1 %d " % status), answer[:300]
    for name, value in HEADERS.items():
        assert f"\r\n{name}: {value}\r\n".encode() in answer
    assert shared.request("GET", "/healthz").status == 200


def test_two_requests_in_one_packet_are_not_taken_for_two(shared):
    """One request per connection, so a body can never be read as somebody else's request."""
    answer = _raw(shared, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\nGET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
    assert answer.count(b"HTTP/1.1 ") == 1


@pytest.mark.parametrize("number", ["0", "-1", "1e3", "٣", "9" * 5000, "000000000001" + "9" * 20, ""])
def test_a_number_in_the_address_is_checked_as_a_whole(shared, number):
    assert shared.api("GET", f"/runs?limit={quote(number)}", "vera").status == 400


def test_a_failure_inside_the_service_shows_no_detail(shared, monkeypatch, capfd):
    def broken(*_):
        raise RuntimeError("C:/secret/path")

    monkeypatch.setattr("crosslayer.service.runs.overview", broken)
    answer = shared.api("GET", "/overview", "vera")
    assert answer.status == 500 and "secret" not in answer.text and answer.json["error"]["code"] == "internal"
    assert "C:/secret/path" in capfd.readouterr().err, "the operator still sees it"


def test_a_head_request_has_headers_and_no_body(shared):
    answer = _raw(shared, b"HEAD /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 200 ") and answer.endswith(b"\r\n\r\n") and b"Content-Length: " in answer


def test_the_access_log_names_the_person_but_never_a_query_or_a_token(shared, capfd):
    shared.api("GET", "/runs?experiment=hush-hush", "vera")
    seen: list[str] = []

    def logged() -> bool:  # the line is written after the answer was sent
        seen.extend(ln for ln in capfd.readouterr().err.splitlines() if "/api/v1/runs" in ln)
        return bool(seen)

    eventually(logged)
    line = seen[0]
    assert "vera" in line and "hush-hush" not in line and shared.tokens["vera"].split("_", 2)[2] not in line


# -- health and metrics ------------------------------------------------------


def test_healthz_says_which_part_is_failing(tmp_path):
    with running(tmp_path / "data") as live:
        assert live.request("GET", "/healthz").json == {"status": "ok", "failed": []}
        live.service.sender.stop()
        answer = live.request("GET", "/healthz")
        assert (answer.status, answer.json["failed"]) == (503, ["notifications"])
        live.service.store.index_path.rename(tmp_path / "gone")
        live.service.store.index_path.mkdir()
        assert live.request("GET", "/healthz").json["failed"] == ["storage", "notifications"]


def test_metrics_carry_what_the_objectives_need(live, bundles):
    live.push(bundles["fail"])
    live.push(bundles["fail"])
    live.push(b"junk")
    live.api("GET", "/overview", "wrong-token")
    live.api("GET", "/runs/no-such-run", "vera")

    def read() -> str:
        return live.request("GET", "/metrics", headers={"Authorization": f"Bearer {live.tokens['vera']}"}).text

    eventually(lambda: 'route="/api/v1/runs/{run_id}",status="404"' in read())  # counted after the answer was sent
    text = read()
    for line in ('uploads_total{outcome="stored"} 1', 'uploads_total{outcome="duplicate"} 1', 'uploads_total{outcome="rejected"} 1',
                 "webhook_queue_depth 0", "webhook_dead 0", "webhook_oldest_pending_seconds 0", "runs_stored 1",
                 'requests_total{method="POST",route="/api/v1/bundles",status="201"} 1',
                 'requests_total{method="GET",route="/api/v1/runs/{run_id}",status="404"} 1',
                 'request_seconds_bucket{route="/api/v1/bundles",le="1.0"} ', 'request_seconds_count{route="/api/v1/bundles"} 3'):
        assert f"\ncrosslayer_service_{line}" in text, line
    assert re.search(r'auth_failures_total\{reason="\w+"\} 1', text)
    assert "no-such-run" not in text and "wrong-token" not in text, "labels come from the route table, not from the request"
    for line in text.splitlines():
        assert re.fullmatch(r'# (HELP|TYPE) .+|[a-z_]+(\{([a-z_]+="[^"\n]*",?)+\})? [0-9.e+-]+', line), line


# -- where it may listen -----------------------------------------------------


def test_listening_beyond_this_machine_needs_a_usable_token(tmp_path):
    service = Service(tmp_path / "data")
    try:
        with pytest.raises(ConfigError, match="no usable token"):
            Server(service, "0.0.0.0", 0)
        Server(service, "127.0.0.1", 0).server_close()
    finally:
        service.close()


def test_serve_runs_restarts_and_keeps_its_data(tmp_path, bundles):
    """The real command in a real process: start, use, stop, start again, second instance refused."""
    data, env = tmp_path / "data", {**os.environ, "PYTHONUNBUFFERED": "1"}
    made = subprocess.run([sys.executable, "-m", "crosslayer", "token", "create", "ci", "--role", "uploader", "--data", str(data)],
                          capture_output=True, text=True, timeout=60)
    assert made.returncode == 0 and "cannot be shown again" in made.stderr
    env[client.TOKEN_ENV] = made.stdout.strip()

    def start() -> tuple[subprocess.Popen[str], str]:
        process = subprocess.Popen([sys.executable, "-m", "crosslayer", "serve", "--data", str(data), "--port", "0"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        line = process.stdout.readline()  # type: ignore[union-attr]
        found = re.search(r"serving (http://127\.0\.0\.1:\d+)", line)
        assert found, line
        return process, found[1]

    push = [sys.executable, "-m", "crosslayer", "push", str(bundles["fail"]), "--json", "--server"]
    for stored in (True, False):
        process, address = start()
        try:
            done = subprocess.run([*push, address], capture_output=True, text=True, timeout=60, env=env)
            assert done.returncode == 0, done.stderr
            assert json.loads(done.stdout)["bundles"][0]["stored"] is stored
            second = subprocess.run([sys.executable, "-m", "crosslayer", "serve", "--data", str(data), "--port", "0"],
                                    capture_output=True, text=True, timeout=60)
            assert second.returncode == 4 and "already using this data directory" in second.stderr
        finally:
            process.terminate()
            process.wait(30)
            process.stdout.close()  # type: ignore[union-attr]


@pytest.mark.parametrize("arguments", [["--port", "70000"], ["--port", "000000000" + "70000"], ["--max-upload-mb", "0"],
                                       ["--public-url", "javascript:alert(1)"]])
def test_serve_refuses_a_wrong_option(tmp_path, arguments, capsys):
    with pytest.raises(SystemExit) if arguments[0] != "--public-url" else pytest.MonkeyPatch.context():
        assert main(["serve", "--data", str(tmp_path / "data"), *arguments]) == 4
    assert not (tmp_path / "data").exists()


# -- push --------------------------------------------------------------------


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(client, "RETRY_WAITS_S", (0.0, 0.0))
    monkeypatch.delenv(client.TOKEN_ENV, raising=False)
    monkeypatch.delenv(client.SERVER_ENV, raising=False)


def test_push_sends_directories_archives_and_folders_of_bundles(live, bundles, tmp_path, monkeypatch, capsys, quick):
    monkeypatch.setenv(client.TOKEN_ENV, live.tokens["ci"])
    monkeypatch.setenv(client.SERVER_ENV, live.server.local_url)
    archive = export_bundle(bundles["pass"], tmp_path / "run.zip")
    folder = tmp_path / "many"
    folder.mkdir()
    for n in range(2):
        variant(bundles["pass"], folder, f"many-{n}")
    capsys.readouterr()
    assert main(["push", str(bundles["fail"]), str(archive), str(folder)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 4 and all(line.startswith("stored ") for line in lines) and "FAIL" in lines[0]
    assert main(["push", str(bundles["fail"])]) == 0, "a failing run is news for its owner, not an error of the push"
    assert capsys.readouterr().out.startswith("already ")


def test_push_takes_the_token_from_a_file_but_not_from_the_command_line(live, bundles, tmp_path, capsys, quick):
    file = tmp_path / "ci.token"
    file.write_text(live.tokens["ci"] + "\n", encoding="utf-8")
    assert main(["push", str(bundles["pass"]), "--server", live.server.local_url, "--token-file", str(file)]) == 0
    with pytest.raises(SystemExit):
        main(["push", "--help"])
    shown = capsys.readouterr().out
    assert "--token-file" in shown and not re.search(r"--token\b(?!-file)", shown)


def test_push_exit_codes_tell_a_bad_bundle_from_a_bad_token_from_no_service(live, bundles, tmp_path, monkeypatch, capsys, quick):
    where = ["--server", live.server.local_url]
    assert main(["push", str(bundles["pass"]), *where]) == 4, "no token at all"
    monkeypatch.setenv(client.TOKEN_ENV, live.tokens["vera"])
    assert main(["push", str(bundles["pass"]), *where]) == 4, "a role that may not upload"
    monkeypatch.setenv(client.TOKEN_ENV, live.tokens["ci"])
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    assert main(["push", str(broken), str(bundles["pass"]), *where, "--json"]) == 1, "one refused, the other still sent"
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False and [bool(b["error"]) for b in doc["bundles"]] == [True, False]
    assert main(["push", str(bundles["pass"]), "--server", "http://127.0.0.1:9"]) == 3
    assert main(["push", str(tmp_path / "empty"), *where]) == 4
    assert main(["push", str(bundles["pass"]), "--server", "ftp://example"]) == 4
    assert live.tokens["ci"] not in "".join(capsys.readouterr())


def test_push_retries_a_service_that_is_restarting(live, bundles, monkeypatch, quick):
    calls = []
    real = client.Client._once

    def flaky(self, *args):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionResetError
        return real(self, *args)

    monkeypatch.setattr(client.Client, "_once", flaky)
    assert client.Client(live.server.local_url, live.tokens["ci"]).push(bundles["pass"])["stored"] is True
    assert len(calls) == 3


def test_the_token_is_not_sent_on_after_a_redirect(receiver, bundles, monkeypatch, capsys, quick):
    first, elsewhere = receiver(), receiver()
    first.answers, first.location = [307] * 3, elsewhere.url
    monkeypatch.setenv(client.TOKEN_ENV, "clt_0_secret")
    assert main(["push", str(bundles["pass"]), "--server", first.url.removesuffix("/hook")]) == 4
    assert elsewhere.got == [] and len(first.got) == 1
    assert "redirects" in capsys.readouterr().err


def test_a_token_sent_without_tls_to_another_machine_is_warned_about(capsys):
    client.Client("http://crosslayer.example", "t")
    assert "without TLS" in capsys.readouterr().err
    client.Client("https://crosslayer.example", "t")
    client.Client("http://127.0.0.1:8420", "t")
    assert capsys.readouterr().err == ""


# -- contracts propose and pull, token list ------------------------------------


def test_a_contract_file_goes_through_the_service_unchanged(live, tmp_path, monkeypatch, capsysbinary, quick):
    live.token("rx-lead", "reviewer", RX)
    monkeypatch.setenv(client.SERVER_ENV, live.server.local_url)
    monkeypatch.setenv(client.TOKEN_ENV, live.tokens["ci"])
    source = tmp_path / "contracts.yaml"
    source.write_bytes("""schema_version: 1
contracts:
  - {id: a.b, title: "µs, not ms", owner: firmware-rx, source: a, destination: b, severity: major,
     rule: {kind: invariant, select: {event_type: x.y}, expect: "e.attributes['n'] >= 0"}}
""".encode())
    assert main(["contracts", "propose", "link", str(source)]) == 0
    assert b"waiting for approval by: firmware-rx" in capsysbinary.readouterr().out
    assert main(["contracts", "pull", "link"]) == 4, "nothing is approved yet"
    assert live.api("POST", "/proposals/1/approve", "rx-lead").json["status"] == "active"
    capsysbinary.readouterr()
    assert main(["contracts", "pull", "link"]) == 0
    assert capsysbinary.readouterr().out == source.read_bytes()
    target = tmp_path / "pulled.yaml"
    assert main(["contracts", "pull", "link", "--version", "1", "--out", str(target)]) == 0
    assert target.read_bytes() == source.read_bytes()
    assert [c.id for c in load_contracts_file(target)] == ["a.b"]


def test_token_list_shows_state_and_never_the_secret(tmp_path, capsys):
    data = ["--data", str(tmp_path)]
    assert main(["token", "create", "a", "--role", "viewer", "--team", RX, "--expires-days", "3", *data]) == 0
    token = capsys.readouterr().out.strip()
    assert main(["token", "revoke", token.split("_")[1], *data]) == 0
    capsys.readouterr()
    assert main(["token", "list", "--json", *data]) == 0
    text = capsys.readouterr().out
    entry = json.loads(text)["tokens"][0]
    assert (entry["name"], entry["role"], entry["team"], entry["state"]) == ("a", "viewer", RX, "revoked")
    assert token not in text and token.split("_", 2)[2] not in text
    assert main(["token", "revoke", "nobody", *data]) == 4
    assert main(["token", "list", "--data", str(Path(tmp_path) / "none")]) == 4
