"""What the pages say, and that nothing from an upload or a form ever becomes markup.

These tests read text, links, forms and roles, not classes or layout, so the
design can change without touching them.
"""

from __future__ import annotations

import json
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import pytest

from .conftest import PROC, RX, edit_json, reseal, running, variant

PAYLOAD = """'"><xss onload=alert(1)>&lt;"""
VOID = {"meta", "link", "input", "br", "img", "hr"}
STRANGE_ID = f"evil.id{PAYLOAD}/../x?y#z"


class Page(HTMLParser):
    """A page as a browser would build it: its tags, attributes, text, links and tables."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.open: list[str] = []
        self.text = ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, {k: v or "" for k, v in attrs}))
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        assert self.open and self.open[-1] == tag, f"</{tag}> closes {self.open[-3:]}"
        self.open.pop()

    def handle_data(self, data):
        self.text += data

    def find(self, tag: str) -> list[dict[str, str]]:
        return [attrs for t, attrs in self.tags if t == tag]


def _well_formed(html: str) -> Page:
    """Checks that hold for every page, whatever it shows."""
    page = Page(html)
    assert not page.open, f"never closed: {page.open}"
    names = [t for t, _ in page.tags]
    assert not {"script", "xss", "iframe", "object", "embed", "base", "style"} & set(names)
    for tag, attrs in page.tags:
        assert not [a for a in attrs if a.startswith("on") or a == "style"], (tag, attrs)
        for a in ("href", "src", "action"):
            if a in attrs:
                assert re.match(r"^(/(?!/)|#|\?)", attrs[a]), f"{tag} {a}={attrs[a]!r} leaves the site"
    # What a screen reader needs.
    assert page.find("html")[0]["lang"] == "en" and "<title>" in html and names.count("h1") == names.count("main") == 1
    levels = [int(n[1]) for n in names if re.fullmatch(r"h[1-6]", n)]
    assert levels[0] == 1 and all(b <= a + 1 for a, b in zip(levels, levels[1:])), f"a heading level is skipped: {levels}"
    ids = [a["id"] for _, a in page.tags if "id" in a]
    assert len(ids) == len(set(ids)), "an id is used twice"
    labels = {a.get("for") for a in page.find("label")}
    for field in page.find("input") + page.find("select"):
        assert field.get("type") == "hidden" or field.get("id") in labels or "aria-label" in field, f"no label: {field}"
    for attrs in page.find("th"):
        assert attrs.get("scope") in ("col", "row", "rowgroup")
    for attrs in page.find("svg"):
        assert attrs.get("role") == "img" or attrs.get("aria-hidden") == "true"
    for _, attrs in page.tags:
        for a in ("aria-labelledby", "aria-describedby"):
            assert set(attrs.get(a, "").split()) <= set(ids)
    return page


@pytest.fixture(scope="module")
def site(tmp_path_factory, bundles):
    """Two nights of one experiment (pass, then fail), one run of another, and a proposal."""
    folder = tmp_path_factory.mktemp("site")
    with running(folder / "data") as live:
        for name, role, team in (("ci", "uploader", None), ("vera", "viewer", None), ("root", "admin", None), ("rx-lead", "reviewer", RX)):
            live.token(name, role, team)
        live.push(variant(bundles["fail"], folder, "night-1", started_at="2026-11-01T01:00:00.000Z",
                          verdicts={"pipeline.rx_accounted": "pass", "pipeline.counter_conservation": "pass"}))
        live.push(variant(bundles["fail"], folder, "night-2", started_at="2026-11-02T01:00:00.000Z"))
        live.push(variant(bundles["pass"], folder, "other-1", started_at="2026-11-01T02:00:00.000Z"))
        live.api("POST", "/registry/demo/proposals", "ci", _contract_file("demo.one"))
        yield live


def _contract_file(contract_id: str, title: str = "One") -> bytes:
    rule = {"kind": "invariant", "select": {"event_type": "x.y"}, "expect": "e.attributes['n'] >= 0"}
    return json.dumps({"schema_version": 1, "contracts": [
        {"id": contract_id, "title": title, "owner": RX, "source": "a", "destination": "b", "severity": "major", "rule": rule}]},
        indent=1).encode()


# -- every page ---------------------------------------------------------------

PAGES = ["/", "/runs", "/runs?verdict=fail&since=2026-11-02", "/runs?experiment=none-such", "/runs/night-2", "/runs/other-1",
         "/runs/night-2/raw/raw_artifacts/sim.log?line=30", "/compare?base=night-1&candidate=night-2", "/contracts/pipeline.rx_accounted",
         "/registry", "/proposals/1", "/audit", "/notifications", "/no-such-page", "/runs/no-such-run"]


@pytest.mark.parametrize("path", PAGES)
def test_every_page_is_well_formed_accessible_and_has_no_active_content(site, path):
    answer = site.browser("root").get(path)
    page = _well_formed(answer.text)
    assert answer.headers["Content-Type"] == "text/html; charset=utf-8"
    assert answer.headers["Content-Security-Policy"].startswith("default-src 'none'; style-src 'self'")
    assert answer.headers["X-Content-Type-Options"] == "nosniff" and answer.headers["Referrer-Policy"] == "no-referrer"
    assert answer.headers["Cache-Control"] == "no-store", "a shared machine must not keep a page after logout"
    sheet = site.request("GET", page.find("link")[0]["href"])
    assert sheet.status == 200 and sheet.headers["Content-Type"] == "text/css; charset=utf-8"


def test_the_login_page_is_accessible_too(site):
    page = _well_formed(site.request("GET", "/login").text)
    assert [f["type"] for f in page.find("input") if f["type"] != "hidden"] == ["password"]


def test_every_link_on_every_page_leads_somewhere(site):
    browser, seen, waiting = site.browser("root"), set(), ["/"]
    while waiting:
        path = waiting.pop()
        if path in seen or len(seen) > 150:
            continue
        seen.add(path)
        answer = browser.get(path)
        assert answer.status == 200, path
        if not answer.headers["Content-Type"].startswith("text/html"):
            continue
        page = Page(answer.text)
        ids = {a["id"] for _, a in page.tags if "id" in a}
        for link in page.find("a"):
            target, _, fragment = link["href"].partition("#")
            if not target and fragment:
                assert fragment in ids, f"{path} links to #{fragment}, which is not there"
            elif target:
                waiting.append(target)
    assert {"/runs/night-2", "/registry", "/audit", "/runs/night-2/bundle.zip"} <= seen


# -- what they say -------------------------------------------------------------


def test_the_overview_shows_what_fails_now_by_owner_and_since_when(site):
    text = Page(site.browser("vera").get("/").text).text
    assert RX in text and PROC not in text, "only owners with something failing"
    assert "pipeline.rx_accounted" in text and "2026-11-02 01:00:00 UTC" in text
    overview = site.api("GET", "/overview", "vera").json
    failing = overview["failing"][0]["contracts"][0]
    assert (failing["since_run"], failing["runs_failing"]) == ("night-2", 1)


def test_the_run_page_leads_from_the_verdict_to_the_raw_line(site):
    browser = site.browser("vera")
    page = Page(browser.get("/runs/night-2").text)
    assert "2 of 9 contracts failed" in page.text and "What failed" in page.text and "sensor_rx" in page.text
    evidence = [a["href"] for a in page.find("a") if "/raw/" in a["href"]]
    assert evidence, "suspects and findings link to their evidence"
    path, _, line = evidence[0].partition("#")
    raw = Page(browser.get(path).text)
    assert line in {a.get("id") for _, a in raw.tags}, "the link lands on the line"
    assert len([s for s in page.find("svg") if s.get("role") == "img"]) == 2, "a timeline and a graph of the system"


def test_the_difference_of_two_runs_names_what_changed(site):
    text = Page(site.browser("vera").get("/compare?base=night-1&candidate=night-2").text).text
    assert "2 regressions" in text and "regression" in text and "Seedthe same" in text


def test_a_contracts_history_lists_its_verdicts_newest_first(site):
    text = Page(site.browser("vera").get("/contracts/pipeline.rx_accounted").text).text
    assert text.index("night-2") < text.index("night-1")


def test_only_an_admin_sees_the_audit_log_and_the_notifications(site):
    for path in ("/audit", "/notifications"):
        assert path not in {a["href"] for a in Page(site.browser("vera").get("/").text).find("a")}
        assert site.browser("vera").get(path).status == 403
    text = Page(site.browser("root").get("/audit").text).text
    assert "bundle.upload" in text and "ci" in text and re.search(r"\d+:[0-9a-f]{64}", text), "the head to note elsewhere"


def test_older_audit_entries_are_on_further_pages(live):
    for n in range(101):
        live.token(f"t{n}", "viewer")
    browser = live.browser("root")
    first = Page(browser.get("/audit").text)
    older = next(a["href"] for a in first.find("a") if a["href"].startswith("/audit?before="))
    assert "token.create" in Page(browser.get(older).text).text


def test_the_colours_follow_the_reader_and_zoom_is_allowed(site):
    page = Page(site.request("GET", "/login").text)
    assert "prefers-color-scheme" in site.request("GET", page.find("link")[0]["href"]).text
    assert all(b not in page.find("meta")[1]["content"] for b in ("maximum-scale", "user-scalable"))


# -- hostile content -----------------------------------------------------------


def _hostile(source: Path, folder: Path, run_id: str) -> Path:
    """A valid bundle in which every free text is an attempt to break out of the page."""
    def strings(value):
        if isinstance(value, dict):
            return {k: strings(v) for k, v in value.items()}
        if isinstance(value, list):
            return [strings(v) for v in value]
        return value + PAYLOAD if isinstance(value, str) else value

    def contracts(doc):
        for item in doc["contracts"]:
            result = item["result"]
            for key in ("title", "owner", "source", "destination", "severity", "summary"):
                result[key] = f"{result[key]}{PAYLOAD}"
            result["error"] = PAYLOAD
            for finding in result["findings"]:
                finding["message"] += PAYLOAD
                for e in finding["evidence"]:
                    e["event_type"], e["subsystem"] = e["event_type"] + PAYLOAD, e["subsystem"] + PAYLOAD
                    if result["contract_id"] == "pipeline.counter_conservation":
                        e["raw_artifact_ref"] = f"javascript:alert(1)//{PAYLOAD}"
            if result["contract_id"] == "pipeline.counter_conservation":
                result["contract_id"] = STRANGE_ID

    def manifest(doc):
        doc["experiment"]["name"] = f"night{PAYLOAD}"
        doc["errors"] = [{"stage": PAYLOAD, "message": PAYLOAD}]
        doc["adapter"]["name"] = PAYLOAD
        doc["config_hash"] = PAYLOAD

    bundle = variant(source, folder, run_id, contracts=contracts, manifest=manifest)
    edit_json(bundle / "versions.json", lambda d: d.update(adapter=strings(d["adapter"])))
    edit_json(bundle / "localization.json", lambda d: d.update(strings(d)))
    first = json.loads((bundle / "contracts.json").read_text(encoding="utf-8"))
    wanted = {e["event_id"] for c in first["contracts"] for f in c["result"]["findings"] for e in f["evidence"]}
    lines = []
    for line in (bundle / "normalized_events.jsonl").read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        event["subsystem"] += PAYLOAD
        if event["event_id"] in wanted:
            event["attributes"].update({f"x{PAYLOAD}": PAYLOAD, f"ref_x{PAYLOAD}": f"{PAYLOAD} as attribute",
                                        "y": [PAYLOAD], "ref_y": {"k": PAYLOAD}})
        lines.append(json.dumps(event))
    (bundle / "normalized_events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log = bundle / "raw_artifacts" / "sim.log"
    log.write_text("\n".join(f"{text}{PAYLOAD}" for text in log.read_text(encoding="utf-8").splitlines()), encoding="utf-8")
    (bundle / "raw_artifacts" / "page.html").write_text("<script>alert(1)</script>" + PAYLOAD, encoding="utf-8")
    return reseal(bundle)


@pytest.fixture(scope="module")
def hostile(tmp_path_factory, bundles):
    folder = tmp_path_factory.mktemp("hostile")
    with running(folder / "data") as live:
        for name, role in (("ci", "uploader"), ("root", "admin")):
            live.token(name, role)
        for n in (1, 2):
            answer = live.push(_hostile(bundles["fail"], folder, f"evil-{n}"))
            assert answer.status == 201, answer.text
        live.token("rx-lead", "reviewer", RX)
        for n in (1, 2):  # the first becomes active, so the second is shown as a difference
            answer = live.api("POST", "/registry/evil/proposals", "ci", _contract_file("demo.one", f"{PAYLOAD}\n{n}"))
            assert answer.status == 201, answer.text
            if n == 1:
                assert live.api("POST", "/proposals/1/approve", "rx-lead").json["status"] == "active"
        yield live


@pytest.mark.parametrize(("path", "shown"), [
    ("/", True), ("/runs", True), ("/runs/evil-1", True), ("/runs/evil-1/raw/raw_artifacts/sim.log?line=12", True),
    ("/runs/evil-1/raw/raw_artifacts/page.html", True), ("/compare?base=evil-1&candidate=evil-2", True),
    ("/contracts/" + quote(STRANGE_ID, safe=""), True), ("/contracts/pipeline.rx_accounted", True), ("/proposals/1", True),
    ("/proposals/2", True), ("/registry/evil/active", True), ("/registry", False), ("/audit", False), ("/notifications", True),
    ("/runs?" + "experiment=" + quote(PAYLOAD), True), ("/login?next=" + quote(PAYLOAD), False), ("/" + quote(PAYLOAD), False),
    ("/compare?base=" + quote(PAYLOAD), False), ("/runs?verdict=" + quote(PAYLOAD), False),
])
def test_stored_and_reflected_text_is_shown_as_text(hostile, path, shown):
    """Titles, event attributes, subsystems, messages, file contents: they are read, never executed."""
    answer = hostile.browser("root").get(path)
    page = _well_formed(answer.text)
    whole = page.text + " ".join(v for _, attrs in page.tags for v in attrs.values())
    assert not shown or "<xss onload=alert(1)>" in whole, "the text itself is still there to be read"


def test_the_title_and_the_event_attribute_of_a_hostile_bundle_are_both_on_its_page(hostile):
    text = Page(hostile.browser("root").get("/runs/evil-1").text).text
    assert f"explicitly dropped within 5 ms{PAYLOAD}" in text, "the contract title"
    assert f"{PAYLOAD} as attribute" in text, "the event attribute"


def test_evidence_that_names_no_file_of_the_bundle_is_no_link(hostile):
    page = Page(hostile.browser("root").get("/runs/evil-1").text)
    assert "javascript:alert(1)" in page.text and not [a for a in page.find("a") if "javascript" in a["href"]]


@pytest.mark.parametrize("path", ["contracts.json", "raw_artifacts/../contracts.json", "raw_artifacts/%2e%2e/%2e%2e/service.sqlite",
                                  "..%2F..%2F..%2Fservice.sqlite", "C:%5CWindows%5Cwin.ini", "/etc/passwd", "manifest.json", "work/x"])
def test_the_raw_view_opens_only_files_the_manifest_lists(site, path):
    answer = site.browser("root").get(f"/runs/night-2/raw/{path}")
    assert (answer.status == 200) == (path == "contracts.json"), "the manifest lists contracts.json"
    assert "SQLite" not in answer.text


def test_a_bundle_with_no_failure_and_no_events_still_has_a_page(live, bundles, tmp_path):
    bundle = tmp_path / "bare"
    shutil.copytree(bundles["pass"], bundle, ignore=shutil.ignore_patterns("work"))
    (bundle / "normalized_events.jsonl").write_text("", encoding="utf-8")
    edit_json(bundle / "contracts.json", lambda d: d.update(contracts=[]))
    edit_json(bundle / "manifest.json", lambda d: d.update(run_id="bare"))
    assert live.push(reseal(bundle)).status == 201
    assert "evaluated no contract" in _well_formed(live.browser("root").get("/runs/bare").text).text
