"""Accepting a bundle from someone else's machine.

Nothing in the archive is trusted. In order: the body is streamed to disk under
a size limit; the archive's directory is checked before anything is unpacked;
files are written one by one with the declared sizes enforced; ``verify_bundle``
compares every hash; the bundle's documents are read and checked. Only then is
the bundle moved into the store, indexed, and its failures routed.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import shutil
import stat
import time
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from crosslayer.core.artifacts.bundle import MANIFEST, SIGNATURE, load_manifest, sha256_file, verify_bundle
from crosslayer.core.artifacts.export import README
from crosslayer.core.artifacts.signing import signer_of
from crosslayer.core.errors import ConfigError
from crosslayer.service import audit, notify
from crosslayer.service.auth import Role
from crosslayer.service.store import run_rows, timestamp
from crosslayer.core.artifacts.view import Malformed, RunView, read_view
from crosslayer.service.web import HttpError, Request, Response, Route, json_response, url

if TYPE_CHECKING:
    from crosslayer.service.server import Service

CLOCK_SKEW = dt.timedelta(hours=1)
_ENTRY_SIGNATURE = b"PK\x01\x02"
# Refused on every platform, so a store can move between them: control characters, characters and
# device names Windows gives a meaning to, and names ending in a dot or space (Windows drops those).
_BAD_CHARACTER = re.compile(r'[\x00-\x1f\x7f<>:"|?*\\]')
_BAD_SEGMENT = re.compile(r"^(\.{0,2}|.*[. ]|(con|prn|aux|nul|com\d|lpt\d)(\..*)?)$", re.IGNORECASE)


@dataclass(frozen=True)
class Limits:
    upload_bytes: int = 256 * 1024 * 1024
    files: int = 10_000
    ratio: int = 100
    """Largest unpacked size as a multiple of the archive, once past ``ratio_free_bytes``."""
    ratio_free_bytes: int = 32 * 1024 * 1024

    @property
    def unpacked_bytes(self) -> int:
        return 8 * self.upload_bytes


class Rejected(HttpError):
    """The bundle is at fault, not the request or the service."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(status, code, message)


def _receive(request: Request, target: Path, limits: Limits) -> None:
    """Stream the body to ``target``, counting archive entries as they pass.

    ``ZipFile`` reads the whole directory into memory when it opens a file, at
    several hundred bytes per 46-byte entry. The count of entry signatures is
    never below the number of entries, so it bounds that before opening.
    """
    if not request.length:
        raise HttpError(411, "no_body", "send the bundle .zip as the request body, with a Content-Length")
    entries, tail = 0, b""
    with target.open("wb") as out:
        def write(chunk: bytes) -> None:
            nonlocal entries, tail
            out.write(chunk)
            window = tail + chunk
            entries += window.count(_ENTRY_SIGNATURE)
            tail = window[-(len(_ENTRY_SIGNATURE) - 1):]

        request.copy_body(write, limits.upload_bytes)
    if entries > limits.files:
        raise Rejected("too_many_files", f"the archive holds more than {limits.files} files", 413)


def _check_names(infos: list[zipfile.ZipInfo]) -> str:
    """Every entry must be a plain file under one directory (or the README). Returns that directory."""
    files: set[str] = set()
    parents: set[str] = set()
    roots: set[str] = set()
    for info in infos:
        name = info.orig_filename  # as stored: filename has been cut at a NUL and had backslashes replaced
        parts = name.rstrip("/").split("/")
        if _BAD_CHARACTER.search(name) or len(name) > 400 or any(_BAD_SEGMENT.match(p) for p in parts):
            raise Rejected("unsafe_path", f"unsafe path in archive: {name[:120]!r}")
        kind = stat.S_IFMT(info.external_attr >> 16)
        if kind not in (0, stat.S_IFDIR if name.endswith("/") else stat.S_IFREG):
            raise Rejected("not_a_file", f"not a plain file in archive: {name[:120]!r}")
        if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Rejected("unsupported_archive", f"encrypted or unusual compression in archive: {name[:120]!r}")
        folded = name.rstrip("/").casefold()  # Windows and macOS would write both spellings to one file
        parents.update("/".join(folded.split("/")[:i]) for i in range(1, len(parts)))
        if name.endswith("/"):
            continue
        if folded in files:
            raise Rejected("duplicate_name", f"two entries for one file in archive: {name[:120]!r}")
        files.add(folded)
        if len(parts) > 1 or name != README:
            roots.add(parts[0])
    if files & parents:
        raise Rejected("duplicate_name", f"a file and a directory share a name in archive: {min(files & parents)[:120]!r}")
    if len(roots) != 1 or f"{next(iter(roots))}/{MANIFEST}".casefold() not in files:
        raise Rejected("not_a_bundle", f"the archive must hold exactly one bundle: a directory with {MANIFEST}")
    return roots.pop()


def unpack(archive: Path, target: Path, limits: Limits) -> Path:
    """Unpack a bundle archive into ``target`` and return the bundle's directory, or raise :class:`Rejected`."""
    try:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            if len(infos) > limits.files:
                raise Rejected("too_many_files", f"the archive holds more than {limits.files} files", 413)
            root = _check_names(infos)
            total = sum(i.file_size for i in infos)
            allowed = min(limits.unpacked_bytes, max(limits.ratio_free_bytes, limits.ratio * archive.stat().st_size))
            if total > allowed:
                raise Rejected("too_large_unpacked", f"the archive unpacks to {total} bytes; at most {allowed} are "
                               "accepted for its size", 413)
            for info in infos:
                if info.is_dir() or info.filename == README:
                    continue
                path = target.joinpath(*PurePosixPath(info.orig_filename).parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as source, path.open("xb") as out:
                    while chunk := source.read(1 << 16):  # stops at the declared size, then checks the CRC
                        out.write(chunk)
    except (zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error) as exc:
        raise Rejected("bad_archive", f"not a readable zip archive: {exc}") from exc
    except (FileExistsError, FileNotFoundError, NotADirectoryError) as exc:  # two names the file system folds, or too long
        raise Rejected("unsafe_path", "a file in the archive cannot be stored under its name") from exc
    return target / root


def check(bundle: Path) -> RunView:
    """The bundle matches its manifest and has the documented shape, or :class:`Rejected`."""
    try:
        manifest = load_manifest(bundle)
        listed = {entry["path"] for entry in manifest["files"]}
    except (ConfigError, KeyError, TypeError, ValueError, RecursionError) as exc:
        raise Rejected("malformed_bundle", f"unreadable {MANIFEST}") from exc
    present = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file()}
    # Before verify_bundle opens anything: a manifest may list paths outside the bundle.
    if absent := sorted(str(p)[:120] for p in listed - present):
        raise Rejected("not_intact", "missing: " + ", ".join(absent[:5]))
    try:
        problems = verify_bundle(bundle)
        # The verifier leaves out scratch files; here nothing goes unlisted.
        problems = problems or [f"unexpected: {p}" for p in sorted(present - listed - {MANIFEST, SIGNATURE})]
        view = None if problems else read_view(bundle)
    except Malformed as exc:
        raise Rejected("malformed_bundle", str(exc)) from exc
    except (KeyError, TypeError) as exc:
        raise Rejected("malformed_bundle", f"unreadable {MANIFEST}") from exc
    if view is None:
        raise Rejected("not_intact", "the bundle does not match its manifest: " + "; ".join(problems[:5]))
    if view.started_at > timestamp(CLOCK_SKEW):
        raise Rejected("clock", f"the run started in the future ({view.started_at}); check that machine's clock")
    return view


def _move(source: Path, target: Path) -> None:
    if target.is_dir():  # a crash between moving and recording; the rename is atomic, so it is complete
        return
    for attempt in range(20):
        try:
            os.rename(source, target)
            break
        except PermissionError:  # Windows: a virus scanner may still hold a file just written
            if attempt == 19:
                raise
            time.sleep(0.1)
    for path in target.rglob("*"):
        if path.is_file():
            path.chmod(0o444)


def _signer(service: "Service", bundle: Path) -> str | None:
    """Who signed the bundle, if this service asks for signatures; :class:`Rejected` if nobody it trusts did."""
    if service.signers is None:
        return None
    signer, problem = signer_of(bundle, service.signers)
    if signer is None:
        raise Rejected("not_signed", f"this service accepts only signed bundles: {problem}")
    return signer


def store(service: "Service", bundle: Path, view: RunView, request: Request, signer: str | None = None) -> bool:
    """Record a checked bundle; False if it is already there. One at a time."""
    who, digest = request.who, sha256_file(bundle / MANIFEST)
    with service.upload_lock:  # ponytail: one lock per process; the slow checks run before it
        with service.store.read() as db:
            known = db.execute("SELECT digest FROM bundles WHERE digest = ? OR run_id = ?", (digest, view.run_id)).fetchone()
        if known is not None:
            if known["digest"] == digest:
                return False
            raise HttpError(409, "run_id_taken", f"run {view.run_id} is already stored with different content")
        target = service.store.bundle_dir(digest)
        _move(bundle, target)
        with service.store.index() as index:
            index.add([target])
            newest = next(r["run_id"] for r in run_rows(index) if (r["experiment"], r["seed"]) == (view.experiment, view.seed))
        # This row is what makes the upload count. After a crash before it, the client's retry repeats every step above.
        with service.store.write() as db:
            db.execute("INSERT INTO bundles (digest, run_id, team, uploaded_by, uploaded_at) VALUES (?, ?, ?, ?, ?)",
                       (digest, view.run_id, who.team, who.actor, timestamp()))
            db.executemany("INSERT OR IGNORE INTO run_teams (run_id, team) VALUES (?, ?)",
                           [(view.run_id, team) for team in {who.team, *(c.owner for c in view.contracts)} if team])
            audit.append(db, who.actor, "bundle.upload", f"run {view.run_id} sha256:{digest}", f"stored, verdict {view.verdict}" + (f", signed by {signer}" if signer else ""))
            if newest == view.run_id:  # a late upload of an older run says nothing about now
                notify.record(db, service, view)
    service.sender.wake()
    return True


def upload(service: "Service", request: Request) -> Response:
    work = service.store.staging / secrets.token_hex(6)
    work.mkdir()
    try:
        archive = work / "b.zip"
        _receive(request, archive, service.limits)
        bundle = unpack(archive, work, service.limits)
        view = check(bundle)
        stored = store(service, bundle, view, request, _signer(service, bundle))
    except HttpError as exc:
        service.metrics.count("uploads_total", outcome="rejected")
        with service.store.write() as db:
            audit.append(db, request.who.actor, "bundle.upload", "a bundle", f"rejected: {exc.code}")
        raise
    except Exception:
        service.metrics.count("uploads_total", outcome="failed")
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    service.metrics.count("uploads_total", outcome="stored" if stored else "duplicate")
    return json_response({"run_id": view.run_id, "experiment": view.experiment, "verdict": view.verdict, "stored": stored,
                          "url": service.public_url + url("runs", view.run_id)}, 201 if stored else 200)


ROUTES = (Route("POST", "/api/v1/bundles", Role.UPLOADER, upload),)
