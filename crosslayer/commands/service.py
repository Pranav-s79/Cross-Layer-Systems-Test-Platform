"""``serve``, ``push``, ``token``, ``audit`` and the registry's ``contracts propose|pull``."""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import signal
import sys
import threading
from pathlib import Path
from typing import Callable

from crosslayer.core.errors import ConfigError

DEFAULT_DATA = Path("crosslayer-data")
ROLES = ("viewer", "uploader", "reviewer", "admin")


def _count(maximum: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        if not (text.isascii() and text.isdigit() and len(text) < 20 and 1 <= int(text) <= maximum):
            raise argparse.ArgumentTypeError(f"expected a whole number from 1 to {maximum}, got {text!r}")
        return int(text)

    return parse


def _port(text: str) -> int:
    if not (text.isascii() and text.isdigit() and len(text) < 20 and int(text) <= 65535):
        raise argparse.ArgumentTypeError(f"expected a port from 0 (any free one) to 65535, got {text!r}")
    return int(text)


def _local_actor() -> str:
    """Whoever runs the command on the service's machine, as that machine names them."""
    try:
        return f"local:{getpass.getuser()}"
    except (OSError, ImportError, KeyError):
        return "local:unknown"


def _cmd_serve(args: argparse.Namespace) -> int:
    from crosslayer.service.auth import usable_tokens
    from crosslayer.service.notify import load_webhooks
    from crosslayer.service.server import Server, Service
    from crosslayer.service.sso import load_sso
    from crosslayer.service.uploads import Limits

    if args.public_url is not None and not args.public_url.startswith(("http://", "https://")):
        raise ConfigError("must start with http:// or https://", location="--public-url")
    webhooks = load_webhooks(args.webhooks) if args.webhooks else {}
    if args.signers is not None and not args.signers.is_file():
        raise ConfigError("file not found", location=f"--signers {args.signers}")
    sso = load_sso(args.sso) if args.sso else None
    service = Service(args.data, webhooks=webhooks, limits=Limits(upload_bytes=args.max_upload_mb * 1024 * 1024), signers=args.signers, sso=sso)
    try:
        server = Server(service, args.host, args.port, public_url=args.public_url)
    except OSError as exc:
        service.close()
        raise ConfigError(f"cannot listen there: {exc}", location=f"{args.host}:{args.port}") from exc
    except ConfigError:
        service.close()
        raise
    with service.store.read() as db:
        if not usable_tokens(db):
            print("no usable token yet; make one with `crosslayer token create NAME --role admin`", file=sys.stderr)
    # shutdown() waits for the serving loop, which runs in this thread, so another thread must call it.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"serving {server.local_url} (data in {args.data}); Ctrl-C to stop", flush=True)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    print("stopped")
    return 0


def _cmd_token(args: argparse.Namespace) -> int:
    from crosslayer.service.auth import Role, create_token, revoke_token
    from crosslayer.service.store import Store, timestamp

    store = Store(args.data, create=args.token_command == "create")
    if args.token_command == "create":
        expires = timestamp(dt.timedelta(days=args.expires_days)) if args.expires_days else None
        with store.write() as db:
            token = create_token(db, args.name, Role[args.role.upper()], team=args.team, expires_at=expires, actor=_local_actor())
        print(token)
        print("Keep it now: it is stored only as a hash and cannot be shown again.", file=sys.stderr)
        return 0
    if args.token_command == "revoke":
        with store.write() as db:
            revoke_token(db, args.id, actor=_local_actor())
        print(f"revoked {args.id}; its sessions are closed")
        return 0
    now = timestamp()
    with store.read() as db:
        rows = [{"id": r["id"], "name": r["name"], "role": Role(r["role"]).name.lower(), "team": r["team"], "created_at": r["created_at"],
                 "expires_at": r["expires_at"],
                 "state": "revoked" if r["revoked_at"] else "expired" if r["expires_at"] and r["expires_at"] <= now else "usable"}
                for r in db.execute("SELECT * FROM tokens ORDER BY created_at, id")]
    if args.json:
        print(json.dumps({"tokens": rows}, indent=2))
        return 0
    for r in rows:
        print(f"{r['id']}  {r['state']:<8} {r['role']:<9} {r['team'] or '-':<16} expires {r['expires_at'] or 'never':<24} {r['name']}")
    print(f"{len(rows)} token(s)")
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    from crosslayer.service import audit
    from crosslayer.service.store import Store

    with Store(args.data).read() as db:
        report = audit.verify(db, args.expect)
    if args.json:
        print(json.dumps({"intact": not report.problems, "entries": report.entries, "head": report.head, "problems": report.problems}, indent=2))
    else:
        for problem in report.problems:
            print(problem)
        print(f"{report.entries} entries, " + (f"{len(report.problems)} problem(s)" if report.problems else "chain intact"))
        print(f"head {report.head}")
    return 1 if report.problems else 0


def _cmd_retention(args: argparse.Namespace) -> int:
    from crosslayer.service.retention import expired, remove
    from crosslayer.service.store import Store

    store = Store(args.data)
    runs = expired(store, days=args.older_than_days, keep_last=args.keep_last)
    if not args.dry_run:
        for run in runs:
            remove(store, run, actor=_local_actor(), days=args.older_than_days)
    if args.json:
        print(json.dumps({"dry_run": args.dry_run, "runs": [{k: r[k] for k in ("run_id", "experiment", "seed", "started_at")} for r in runs]}, indent=2))
        return 0
    for run in runs:
        print(f"{'would delete' if args.dry_run else 'deleted'} {run['run_id']}  {run['started_at']}  {run['experiment']}")
    print(f"{len(runs)} run(s) {'would be ' if args.dry_run else ''}deleted")
    return 0


def _cmd_push(args: argparse.Namespace) -> int:
    from crosslayer.service.client import Client, Refused, Unreachable, read_token, targets

    client = Client(args.server, read_token(args.token_file))
    results, code = [], 0
    for bundle in targets(args.bundles):
        try:
            results.append({"bundle": str(bundle), "error": None, **client.push(bundle)})
        except Refused as exc:
            if exc.status in (401, 403, 404) or exc.status < 400:  # the token or the address: every other bundle would fail too
                raise ConfigError(str(exc), location=client.server) from exc
            results.append({"bundle": str(bundle), "error": str(exc)})
            code = max(code, 1)
        except Unreachable as exc:
            results.append({"bundle": str(bundle), "error": str(exc)})
            code = 3
            break
        if not args.json:
            r = results[-1]
            print(f"refused {r['bundle']}: {r['error']}" if r["error"] else
                  f"{'stored ' if r['stored'] else 'already'} {r['run_id']}  {r['verdict'].upper()}  {r['url']}")
    if args.json:
        print(json.dumps({"ok": code == 0, "bundles": results}, indent=2))
    elif code == 3:
        print(f"error: {results[-1]['error']}", file=sys.stderr)
    return code


def _cmd_contracts_remote(args: argparse.Namespace) -> int:
    from crosslayer.service.client import Client, Refused, Unreachable, read_token

    client = Client(args.server, read_token(args.token_file))
    try:
        if args.contracts_command == "propose":
            try:
                document = args.file.read_bytes()
            except OSError as exc:
                raise ConfigError(f"cannot read file: {exc}", location=str(args.file)) from exc
            doc = client.propose(args.name, document)
            print(f"proposal {doc['id']} for {doc['name']}: {client.server}/proposals/{doc['id']}")
            for change in doc["changes"]:
                print(f"  {change['contract_id']} ({change['owner']}): {change['text']}")
            print(f"waiting for approval by: {', '.join(doc['waiting_for'])}")
            return 0
        doc = client.pull(args.name, args.version)
        if args.out is None:
            sys.stdout.flush()
            sys.stdout.buffer.write(doc["document"].encode("utf-8"))  # the exact text, whatever the console's encoding
            sys.stdout.flush()
        else:
            try:
                args.out.write_bytes(doc["document"].encode("utf-8"))
            except OSError as exc:
                raise ConfigError(f"cannot write file: {exc}", location=str(args.out)) from exc
        print(f"{doc['name']} version {doc['version']} sha256:{doc['sha256']}", file=sys.stderr)
        return 0
    except Refused as exc:
        raise ConfigError(str(exc), location=client.server) from exc
    except Unreachable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


def _data(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, metavar="DIR", help=f"the service's data directory (default: {DEFAULT_DATA})")


def _remote(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--server", metavar="URL", help="the service's address (default: $CROSSLAYER_SERVER)")
    parser.add_argument("--token-file", type=Path, metavar="FILE", help="file holding the access token (default: $CROSSLAYER_TOKEN)")


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    serve = sub.add_parser("serve", help="run the shared service: web pages, API, contract registry, notifications")
    _data(serve)
    serve.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this machine only)")
    serve.add_argument("--port", type=_port, default=8420, help="port, or 0 for any free one (default: 8420)")
    serve.add_argument("--public-url", metavar="URL", help="address people use, if a reverse proxy is in front; used in links")
    serve.add_argument("--webhooks", type=Path, metavar="FILE", help="YAML file: which webhook each contract owner has")
    serve.add_argument("--sso", type=Path, metavar="FILE", help="YAML file: how a login proxy in front names people and their groups")
    serve.add_argument("--signers", type=Path, metavar="FILE", help="accept only bundles signed by a key in this OpenSSH allowed_signers file")
    serve.add_argument("--max-upload-mb", type=_count(4096), default=256, metavar="N", help="largest accepted bundle archive (default: 256)")
    serve.set_defaults(func=_cmd_serve)

    token = sub.add_parser("token", help="access tokens of a service (run on the machine that holds its data)")
    token_sub = token.add_subparsers(dest="token_command", required=True)
    create = token_sub.add_parser("create", help="make a token and print it, once")
    create.add_argument("name", help="the person or job it is for; nobody approves a change proposed under their own name")
    create.add_argument("--role", choices=ROLES, required=True, help="each role may do everything the ones before it may")
    create.add_argument("--team", help="limit it to one contract owner's runs; needed to approve contract changes")
    create.add_argument("--expires-days", type=_count(3650), metavar="N", help="stop working after N days (default: never)")
    _data(create)
    listing = token_sub.add_parser("list", help="every token, without its secret")
    listing.add_argument("--json", action="store_true", help="print one JSON document")
    _data(listing)
    revoke = token_sub.add_parser("revoke", help="end a token and its web sessions at once")
    revoke.add_argument("id", help="the token's id, from `crosslayer token list`")
    _data(revoke)
    for parser in (create, listing, revoke):
        parser.set_defaults(func=_cmd_token)

    audit = sub.add_parser("audit", help="the service's audit log")
    audit_sub = audit.add_subparsers(dest="audit_command", required=True)
    verify = audit_sub.add_parser("verify", help="check that no entry was changed or removed (exit 1 if one was)")
    verify.add_argument("--expect", metavar="SEQ:HASH", help="a head noted earlier, which must still be in the log")
    verify.add_argument("--json", action="store_true", help="print one JSON document")
    _data(verify)
    verify.set_defaults(func=_cmd_audit)

    retention = sub.add_parser("retention", help="delete old runs from a service's data directory, with an audit entry for each")
    retention.add_argument("--older-than-days", type=_count(36500), required=True, metavar="N", help="only runs that started longer ago")
    retention.add_argument("--keep-last", type=_count(1_000_000), default=10, metavar="N", help="always keep the newest N of each experiment and seed (default: 10)")
    retention.add_argument("--dry-run", action="store_true", help="list what would go; delete nothing")
    retention.add_argument("--json", action="store_true", help="print one JSON document")
    _data(retention)
    retention.set_defaults(func=_cmd_retention)

    push = sub.add_parser("push", help="upload bundles to a service; repeats change nothing")
    push.add_argument("bundles", type=Path, nargs="+", metavar="BUNDLE", help="bundle directories, exported .zip files, or directories of bundles")
    push.add_argument("--json", action="store_true", help="print one JSON document")
    _remote(push)
    push.set_defaults(func=_cmd_push)


def register_contracts(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Adds to the ``contracts`` group, which ``cli.py`` defines."""
    propose = sub.add_parser("propose", help="propose a contract file to a service; active once every affected owner approves")
    propose.add_argument("name", help="the name it is published under")
    propose.add_argument("file", type=Path)
    pull = sub.add_parser("pull", help="fetch the approved contract file from a service")
    pull.add_argument("name")
    pull.add_argument("--version", default="active", help="a version number (default: the active one)")
    pull.add_argument("--out", type=Path, metavar="FILE", help="write it here (default: standard output)")
    for parser in (propose, pull):
        _remote(parser)
        parser.set_defaults(func=_cmd_contracts_remote)
