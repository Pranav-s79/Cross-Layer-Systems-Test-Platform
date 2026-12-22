"""A real service on a free loopback port, real bundles to send it, and plain HTTP to talk to it."""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import shutil
import threading
import zipfile
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlencode

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.bundle import MANIFEST, sha256_file
from crosslayer.core.artifacts.export import export_bundle
from crosslayer.service.auth import Role, create_token
from crosslayer.service.server import Server, Service

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments" / "reference"
RX, PROC = "firmware-rx", "firmware-proc"


@pytest.fixture(scope="session")
def bundles(tmp_path_factory) -> dict[str, Path]:
    """A passing and a failing run of the reference pipeline. Only contracts of ``firmware-rx`` fail."""
    out = {}
    for name, file in (("pass", "baseline.yaml"), ("fail", "fault_silent_drop.yaml")):
        target = tmp_path_factory.mktemp(name)
        main(["run", str(EXPERIMENTS / file), "--out", str(target), "--quiet"])
        out[name] = next(target.glob("*/manifest.json")).parent
    return out


def reseal(bundle: Path) -> Path:
    """Make the manifest match the files again: what a hostile but careful uploader would do."""
    manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
    manifest["files"] = [{"path": p.relative_to(bundle).as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
                         for p in sorted(bundle.rglob("*")) if p.is_file() and p.name != MANIFEST]
    (bundle / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return bundle


def edit_json(path: Path, change: Callable[[Any], None]) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def variant(source: Path, folder: Path, run_id: str, *, started_at: str | None = None, seed: int | None = None,
            experiment: str | None = None, verdicts: dict[str, str] | None = None,
            contracts: Callable[[Any], None] | None = None, manifest: Callable[[Any], None] | None = None) -> Path:
    """A copy of a run with some facts changed and the hashes made to match."""
    target = folder / run_id
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("work"))

    def rename(doc: Any) -> None:
        doc["run_id"] = run_id
        doc["started_at"] = started_at or doc["started_at"]
        doc["experiment"]["seed"] = doc["experiment"]["seed"] if seed is None else seed
        doc["experiment"]["name"] = experiment or doc["experiment"]["name"]
        if manifest:
            manifest(doc)

    def judge(doc: Any) -> None:
        for item in doc["contracts"]:
            item["result"]["verdict"] = (verdicts or {}).get(item["result"]["contract_id"], item["result"]["verdict"])
        if contracts:
            contracts(doc)

    edit_json(target / MANIFEST, rename)
    edit_json(target / "contracts.json", judge)
    return reseal(target)


def zipped(bundle: Path, extra: dict[str, bytes] | None = None) -> bytes:
    """The bundle as an archive, without the checks ``export_bundle`` makes, plus ``extra`` entries."""
    path = bundle.parent / f"{bundle.name}.raw.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in sorted(bundle.rglob("*")):
            if file.is_file() and "work" not in file.relative_to(bundle).parts:
                zf.write(file, f"{bundle.name}/{file.relative_to(bundle).as_posix()}")
        for name, data in (extra or {}).items():
            info = zipfile.ZipInfo("placeholder")
            info.filename = name  # set afterwards: on Windows the constructor would turn a backslash into a slash
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return path.read_bytes()


@dataclass
class Answer:
    status: int
    headers: http.client.HTTPMessage
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    @property
    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Browser:
    """A session cookie and forms, as a person's browser would send them."""

    live: "Live"
    cookies: dict[str, str] = field(default_factory=dict)

    def request(self, method: str, path: str, form: dict[str, str] | None = None) -> Answer:
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        body = urlencode(form).encode() if form is not None else None
        answer = self.live.request(method, path, body, headers)
        for line in answer.headers.get_all("Set-Cookie") or []:
            name, _, value = line.split(";")[0].partition("=")
            self.cookies.pop(name, None)
            if "Max-Age=0" not in line:
                self.cookies[name] = value
        return answer

    def get(self, path: str) -> Answer:
        return self.request("GET", path)

    def csrf(self, path: str) -> str:
        found = re.search(r'name="csrf" value="([^"]+)"', self.get(path).text)
        assert found, f"no form on {path}"
        return found[1]

    def login(self, token: str, next: str = "/") -> Answer:
        return self.request("POST", "/login", {"csrf": self.csrf("/login"), "token": token, "next": next})


@dataclass
class Live:
    service: Service
    server: Server
    tokens: dict[str, str] = field(default_factory=dict)

    def token(self, name: str, role: str, team: str | None = None, expires_at: str | None = None) -> str:
        with self.service.store.write() as db:
            self.tokens[name] = create_token(db, name, Role[role.upper()], team=team, expires_at=expires_at, actor="test")
        return self.tokens[name]

    def request(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> Answer:
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)) as connection:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            return Answer(response.status, response.headers, response.read())

    def api(self, method: str, path: str, token: str | None = None, body: bytes | None = None) -> Answer:
        """``token`` is a name given to :meth:`token`, or a token's text."""
        headers = {} if token is None else {"Authorization": f"Bearer {self.tokens.get(token, token)}"}
        return self.request(method, f"/api/v1{path}", body, headers)

    def push(self, bundle: Path | bytes, token: str = "ci") -> Answer:
        if isinstance(bundle, Path):
            bundle = export_bundle(bundle, bundle.parent / f"{bundle.name}.push.zip", verify=False).read_bytes()
        return self.api("POST", "/bundles", token, bundle)

    def browser(self, token: str) -> Browser:
        browser = Browser(self)
        assert browser.login(self.tokens[token]).status == 303
        return browser

    def audit(self) -> list[tuple[str, str, str, str]]:
        with self.service.store.read() as db:
            return [tuple(r) for r in db.execute("SELECT actor, action, object, result FROM audit ORDER BY seq")]


@contextlib.contextmanager
def running(data: Path, **options: Any) -> Iterator[Live]:
    service = Service(data, **options)
    server = Server(service, port=0)
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        yield Live(service, server)
    finally:
        server.shutdown()
        thread.join(30)


@pytest.fixture
def live(tmp_path) -> Iterator[Live]:
    """A fresh service with one unscoped token per role; ``ci`` uploads."""
    with running(tmp_path / "data") as it:
        for name, role in (("vera", "viewer"), ("ci", "uploader"), ("rita", "reviewer"), ("root", "admin")):
            it.token(name, role)
        yield it


@dataclass
class Receiver:
    """A webhook endpoint that records what it is sent and answers from ``answers`` (then always 200)."""

    url: str
    got: list[tuple[dict[str, str], bytes]] = field(default_factory=list)
    answers: list[int] = field(default_factory=list)
    location: str = ""

    def events(self) -> list[tuple[str, str]]:
        return [(d["event"], d["contract_id"]) for d in (json.loads(body) for _, body in self.got)]


@pytest.fixture
def receiver() -> Iterator[Callable[[], Receiver]]:
    servers = []

    def start() -> Receiver:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                it.got.append((dict(self.headers.items()), body))
                self.send_response(it.answers.pop(0) if it.answers else 200)
                if it.location:
                    self.send_header("Location", it.location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        it = Receiver(f"http://127.0.0.1:{server.server_address[1]}/hook")
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        servers.append(server)
        return it

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def eventually(check: Callable[[], bool], seconds: float = 15) -> None:
    import time

    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.02)
