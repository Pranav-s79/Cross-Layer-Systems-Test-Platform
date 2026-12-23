"""Login by a proxy in front: its headers count only next to its secret, and people stay distinct persons."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from crosslayer.core.errors import ConfigError
from crosslayer.service.sso import SECRET_HEADER, load_sso

from .conftest import PROC, RX, running
from .test_registry import _contract, _document

SECRET = "0123456789abcdef0123456789abcdef"
CONFIG = f"""\
schema_version: 1
secret_env: PROXY_SECRET
logout_url: /oauth2/sign_out
roles:
  - {{group: admins, role: admin}}
  - {{group: rx, role: reviewer, team: {RX}}}
  - {{group: proc, role: reviewer, team: {PROC}}}
"""


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("PROXY_SECRET", SECRET)
    (tmp_path / "sso.yaml").write_text(CONFIG, encoding="utf-8")
    with running(tmp_path / "data", sso=load_sso(tmp_path / "sso.yaml")) as it:
        it.token("rx-dev", "uploader", RX)
        yield it


def ask(live, path: str = "/", user: str | None = "ann@example.com", groups: str = "rx", secret: str | None = SECRET, method: str = "GET",
        body: bytes | None = None):
    headers = {"X-Forwarded-Groups": groups}
    headers |= {"X-Forwarded-Email": user} if user else {}
    headers |= {SECRET_HEADER: secret} if secret else {}
    return live.request(method, path, body, headers)


def test_the_proxys_word_gives_the_role_of_the_first_matching_group(live):
    page = ask(live, groups="staff, rx,proc")
    assert page.status == 200 and f"ann@example.com (reviewer, team {RX})" in page.text
    assert ask(live, "/audit").status == 403 and ask(live, "/audit", groups="admins").status == 200


@pytest.mark.parametrize("change", [{"secret": None}, {"secret": "wrong" * 8}, {"user": None}, {"user": "a\tb"}])
def test_headers_without_the_proxys_secret_or_a_clear_name_are_no_login(live, change):
    answer = ask(live, groups="admins", **change)
    assert answer.status == 303 and answer.headers["Location"].startswith("/login")


def test_a_second_copy_of_a_header_from_the_browser_is_refused(live):
    import http.client
    connection = http.client.HTTPConnection("127.0.0.1", live.server.server_address[1], timeout=10)
    connection.putrequest("GET", "/audit")
    for name, value in ((SECRET_HEADER, SECRET), ("X-Forwarded-Email", "boss@example.com"), ("X-Forwarded-Email", "ann@example.com"),
                        ("X-Forwarded-Groups", "admins")):
        connection.putheader(name, value)
    connection.endheaders()
    assert connection.getresponse().status == 303
    connection.close()


def test_a_person_in_no_listed_group_is_told_so(live):
    answer = ask(live, groups="guests")
    assert answer.status == 403 and "is in no group" in answer.text


def test_the_api_still_needs_a_token(live):
    assert ask(live, "/api/v1/runs", groups="admins").status == 401


def approve(live, number: int, **who):
    page = ask(live, f"/proposals/{number}", **who)
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
    return ask(live, f"/proposals/{number}/approve", method="POST", body=f"csrf={csrf}".encode(), **who)


def test_two_people_approve_as_two_people_and_forms_are_protected(live):
    document = _document(_contract("rx.one", RX), _contract("proc.one", PROC))
    number = live.api("POST", "/registry/pipeline/proposals", "rx-dev", document).json["id"]
    assert ask(live, f"/proposals/{number}/approve", method="POST", body=b"csrf=guess").status == 403
    other = re.search(r'name="csrf" value="([^"]+)"', ask(live, user="eve@example.com").text)[1]
    assert ask(live, f"/proposals/{number}/approve", method="POST", body=f"csrf={other}".encode()).status == 403, "another person's form"
    assert approve(live, number).status == 303
    assert live.api("GET", f"/proposals/{number}", "rx-dev").json["status"] == "open"
    assert approve(live, number, user="bob@example.com", groups="proc").status == 303
    assert live.api("GET", f"/proposals/{number}", "rx-dev").json["status"] == "active"
    assert "ann@example.com (sso:ann@example.com)" in [actor for actor, *_ in live.audit()]


def test_logging_out_goes_to_the_proxy(live):
    csrf = re.search(r'name="csrf" value="([^"]+)"', ask(live).text)[1]
    answer = ask(live, "/logout", method="POST", body=f"csrf={csrf}".encode())
    assert answer.status == 303 and answer.headers["Location"] == "/oauth2/sign_out"


@pytest.mark.parametrize("text, message", [
    (CONFIG.replace("PROXY_SECRET", "UNSET_VARIABLE"), "secret_env"), (CONFIG.replace("role: admin", "role: king"), "roles[0].role"),
    (CONFIG.replace("role: admin}", "role: admin, team: x}"), "roles[0].team"), (CONFIG + "extra: 1\n", "only the keys"),
    (CONFIG.replace("/oauth2/sign_out", "//evil.example"), "logout_url"), (CONFIG + "user_header: 'a b'\n", "user_header"),
    ("schema_version: 1\nsecret_env: PROXY_SECRET\nroles: []\n", "at least one")])
def test_a_wrong_file_names_the_field(tmp_path: Path, monkeypatch, text, message):
    monkeypatch.setenv("PROXY_SECRET", SECRET)
    monkeypatch.delenv("UNSET_VARIABLE", raising=False)
    (tmp_path / "sso.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_sso(tmp_path / "sso.yaml")
    assert message in str(caught.value)
