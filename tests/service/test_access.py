"""Who may do what: every route, every way of not being allowed."""

from __future__ import annotations

import re

import pytest

from crosslayer.service.auth import Role
from crosslayer.service.server import collect_routes
from crosslayer.service.web import Route

from tests.service.conftest import PROC, RX, Live, running, variant

ROUTES = collect_routes()
PUBLIC = {("GET", "/healthz"), ("GET", "/style.css"), ("GET", "/login"), ("POST", "/login")}
BELOW = {Role.VIEWER: None, Role.UPLOADER: "vera", Role.REVIEWER: "ci", Role.ADMIN: "rita"}


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    with running(tmp_path_factory.mktemp("access") / "data") as it:
        for name, role in (("vera", "viewer"), ("ci", "uploader"), ("rita", "reviewer"), ("root", "admin")):
            it.token(name, role)
        it.token("old", "admin", expires_at="2020-01-01T00:00:00.000Z")
        yield it


def _address(route: Route) -> str:
    return re.sub(r"\{\w+\*?\}", "1", route.pattern)


def _ask(live: Live, route: Route, token: str | None) -> int:
    """The status for this route with this token, the way its kind of route takes one."""
    if route.is_api:
        headers = {"Authorization": f"Bearer {live.tokens.get(token, token)}"} if token else {}
        return live.request(route.method, _address(route), b"" if route.method == "POST" else None, headers).status
    cookie = {"Cookie": f"crosslayer_session={token}"} if token else {}
    answer = live.request(route.method, _address(route), b"csrf=x" if route.method == "POST" else None, cookie)
    if answer.status == 303:
        assert answer.headers["Location"].startswith("/login")
        return 401
    return answer.status


def test_only_the_login_health_and_style_routes_are_public():
    assert {(r.method, r.pattern) for r in ROUTES if r.role is None} == PUBLIC


@pytest.mark.parametrize("route", [r for r in ROUTES if r.role is not None], ids=lambda r: f"{r.method} {r.pattern}")
def test_every_route_refuses_no_token_a_wrong_one_an_expired_one_and_too_low_a_role(shared, route):
    real = shared.tokens["root"]
    wrong = real[:-4] + ("AAAA" if real[-4:] != "AAAA" else "BBBB")
    assert _ask(shared, route, None) == 401
    for token in (wrong, "clt_00000000_" + "a" * 43, "nonsense", "old"):
        assert _ask(shared, route, token) == 401, token
    lower = BELOW[route.role]
    if lower is not None and route.is_api:
        assert _ask(shared, route, lower) == 403
    elif lower is not None:
        browser = shared.browser(lower)
        form = {"csrf": browser.csrf("/")} if route.method == "POST" else None
        assert browser.request(route.method, _address(route), form).status == 403


def test_a_revoked_token_and_its_open_session_stop_working_at_once(live):
    browser = live.browser("vera")
    assert browser.get("/").status == 200 and live.api("GET", "/runs", "vera").status == 200
    from crosslayer.service.auth import revoke_token
    with live.service.store.write() as db:
        revoke_token(db, live.tokens["vera"].split("_")[1], actor="test")
    assert browser.get("/").status == 303 and live.api("GET", "/runs", "vera").status == 401
    assert ("access", "credential", "denied: revoked") in [entry[1:] for entry in live.audit()]


def test_a_denied_role_is_in_the_audit_log_with_the_person_and_the_route(live):
    live.api("GET", "/deliveries", "vera")
    actor, action, obj, result = live.audit()[-1]
    assert actor.startswith("vera (") and (action, obj, result) == ("access", "GET /api/v1/deliveries", "denied: needs admin")


def test_tokens_are_stored_only_as_hashes(live):
    live.browser("vera")
    data = b"".join(p.read_bytes() for p in live.service.store.data.iterdir() if p.is_file() and p.name != "serving.lock")
    assert b"vera" in data
    for token in live.tokens.values():
        assert token.split("_", 2)[2].encode() not in data


# -- browser sessions ------------------------------------------------------


def test_login_gives_a_locked_down_cookie_and_returns_to_the_page_asked_for(live):
    from tests.service.conftest import Browser
    browser = Browser(live)
    asked = browser.get("/runs?verdict=fail")
    assert asked.status == 303 and asked.headers["Location"] == "/login?next=%2Fruns%3Fverdict%3Dfail"
    page = browser.get(asked.headers["Location"])
    assert 'name="next" value="/runs?verdict=fail"' in page.text
    answer = browser.login(live.tokens["vera"], next="/runs?verdict=fail")
    assert answer.headers["Location"] == "/runs?verdict=fail"
    cookie = next(c for c in answer.headers.get_all("Set-Cookie") if c.startswith("crosslayer_session="))
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" not in cookie
    assert browser.get("/").status == 200


def test_the_cookie_is_secure_when_the_public_address_is_https(live):
    live.service.public_url = "https://crosslayer.example"
    from tests.service.conftest import Browser
    assert all("; Secure" in c for c in Browser(live).get("/login").headers.get_all("Set-Cookie"))


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/", "/\\evil.example", "/x\r\nSet-Cookie: a=b", "javascript:alert(1)"])
def test_login_never_redirects_to_another_site(live, target):
    from tests.service.conftest import Browser
    answer = Browser(live).login(live.tokens["vera"], next=target)
    assert answer.status == 303 and answer.headers["Location"] == "/"


def test_a_forged_or_api_credential_is_no_session_and_a_cookie_is_no_api_credential(live):
    browser = live.browser("root")
    value = browser.cookies["crosslayer_session"]
    for forged in ("x" * 43, value[:-1] + ("a" if value[-1] != "a" else "b"), live.tokens["root"], ""):
        assert live.request("GET", "/audit", headers={"Cookie": f"crosslayer_session={forged}"}).status == 303
    assert live.request("GET", "/api/v1/deliveries", headers={"Cookie": f"crosslayer_session={value}"}).status == 401


def test_every_form_needs_the_csrf_token_of_its_own_session(live):
    mallory, root = live.browser("vera"), live.browser("root")
    stolen = mallory.csrf("/")
    for form in ({}, {"csrf": ""}, {"csrf": "guess"}, {"csrf": stolen}):
        assert root.request("POST", "/logout", form).status == 403
        assert root.request("POST", "/proposals/1/approve", form).status == 403
    assert root.get("/").status == 200, "still logged in"
    assert root.request("POST", "/logout", {"csrf": root.csrf("/")}).headers["Location"] == "/login"
    assert root.get("/").status == 303


def test_login_itself_is_protected_against_cross_site_forms(live):
    from tests.service.conftest import Browser
    outsider = Browser(live)
    assert outsider.request("POST", "/login", {"token": live.tokens["vera"], "csrf": "guess"}).status == 403
    outsider.get("/login")
    assert outsider.request("POST", "/login", {"token": live.tokens["vera"], "csrf": "guess"}).status == 403


def test_a_failed_login_says_so_and_a_token_never_reaches_the_audit_log(live):
    from tests.service.conftest import Browser
    answer = Browser(live).login("clt_00000000_" + "z" * 43)
    assert answer.status == 401 and 'role="alert"' in answer.text and "zzzz" not in answer.text
    live.browser("vera")
    assert not any("clt_" in part or live.tokens["vera"][13:] in part for entry in live.audit() for part in entry)


# -- teams -----------------------------------------------------------------


def test_a_team_sees_only_runs_it_uploaded_or_owns_a_contract_in(live, bundles, tmp_path):
    def disown(doc):
        doc["contracts"] = [c for c in doc["contracts"] if c["result"]["owner"] == RX]

    live.token("rx", "viewer", RX)
    live.token("proc", "viewer", PROC)
    live.token("proc-ci", "uploader", PROC)
    live.push(variant(bundles["fail"], tmp_path, "rx-only", contracts=disown))
    live.push(bundles["pass"])
    shared_run = bundles["pass"].name

    def ids(token):
        return {r["run_id"] for r in live.api("GET", "/runs", token).json["runs"]}

    assert ids("vera") == ids("rx") == {"rx-only", shared_run} and ids("proc") == {shared_run}
    for path in ("/runs/rx-only", "/runs/rx-only/bundle", f"/compare?base={shared_run}&candidate=rx-only"):
        hidden, absent = live.api("GET", path, "proc"), live.api("GET", path.replace("rx-only", "no-such-run"), "proc")
        assert (hidden.status, hidden.body) == (absent.status, absent.body) == (404, absent.body), path
        assert live.api("GET", path, "rx").status == 200
    pages = live.browser("proc")
    for path in ("/", "/runs", "/contracts/host.clean_exit"):
        assert "rx-only" not in pages.get(path).text
    for path in ("/runs/rx-only", "/runs/rx-only/raw/raw_artifacts/sim.log", "/runs/rx-only/bundle.zip"):
        assert pages.get(path).status == 404
    assert live.api("GET", "/contracts/pipeline.rx_accounted/history", "proc").json["results"][0]["run_id"] == shared_run
    # What a team uploads itself it may read, whoever owns the contracts.
    live.push(variant(bundles["fail"], tmp_path, "from-proc", contracts=disown), "proc-ci")
    assert "from-proc" in ids("proc")
