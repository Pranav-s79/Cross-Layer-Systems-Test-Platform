"""docs/service.md names every API route, role and metric that exists, and its example code works."""

from __future__ import annotations

import re
import time
from pathlib import Path

from crosslayer.service.metrics import _HELP, _PREFIX, BUCKETS
from crosslayer.service.notify import signature
from crosslayer.service.server import collect_routes

DOC = (Path(__file__).resolve().parents[2] / "docs" / "service.md").read_text(encoding="utf-8")


# A module added later may be documented on a page of its own.
MODULES = {f"crosslayer.service.{m}" for m in ("metrics", "notify", "registry", "runs", "uploads")}


def test_the_route_table_is_complete_and_names_the_right_role():
    listed = {(m, p): role for m, p, role in re.findall(r"^\| `(GET|POST) (/\S+)` \| (\w+) \|", DOC, re.M)}
    served = {(r.method, r.pattern): r.role.name.lower() if r.role else "public"
              for r in collect_routes() if r.handler.__module__ in MODULES and (r.is_api or r.pattern == "/healthz")}
    assert listed == served


def test_every_metric_is_mentioned_and_every_mentioned_one_exists():
    names = {re.sub(r"_(bucket|count|sum)$", "", n) for n in re.findall(_PREFIX + r"(\w+)", DOC)}
    assert names == set(_HELP)
    assert {b for b in re.findall(r'le="([^"]+)"', DOC)} <= {str(b) for b in BUCKETS}, "an objective needs a bucket at its limit"


def test_the_receivers_example_accepts_our_signature_and_nothing_else():
    code = next(block for block in re.findall(r"```python\n(.*?)```", DOC, re.S) if "def genuine" in block)
    scope: dict = {}
    exec(code, scope)  # noqa: S102 - our own documentation
    now, body, secret = str(int(time.time())), b'{"event": "contract.failing"}', b"0123456789abcdef"

    def headers(sent_at: str, key: bytes = secret) -> dict[str, str]:
        return {"X-CrossLayer-Timestamp": sent_at, "X-CrossLayer-Signature": signature(key, sent_at, body)}

    assert scope["genuine"](headers(now), body, secret)
    assert not scope["genuine"](headers(now), body + b" ", secret)
    assert not scope["genuine"](headers(now, b"another secret key"), body, secret)
    assert not scope["genuine"](headers(str(int(now) - 3600)), body, secret), "a replayed request"


def test_every_link_inside_the_page_has_its_heading():
    anchors = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^## (.+)$", DOC, re.M)}
    assert set(re.findall(r"\]\(#([^)]+)\)", DOC)) <= anchors
