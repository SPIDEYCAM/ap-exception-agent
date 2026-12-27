"""The public demo: what a stranger can reach, and that nobody sees anyone else's data."""

import asyncio
import re
from urllib.parse import urlencode

import pytest

from web import app as site
from web import demo


@pytest.fixture
def go(monkeypatch):
    monkeypatch.setattr(demo, "VISITORS", {})
    monkeypatch.setattr(demo, "ARRIVED", [])

    def go(path, form=None, cookie=None, origin="http://localhost", host="localhost", length=None):
        """(status, headers, text, cookie) of one request."""
        body = b"" if form is None else urlencode(form, doseq=True).encode()
        headers = [(b"host", host.encode()), (b"content-length", str(length or len(body)).encode()),
                   (b"content-type", b"application/x-www-form-urlencoded"), (b"origin", origin.encode())]
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        sent = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(demo.app({"type": "http", "method": "GET" if form is None else "POST", "path": path, "raw_path": path.encode(),
                              "root_path": "", "query_string": b"", "scheme": "http", "server": ("localhost", 80),
                              "client": ("127.0.0.1", 1), "http_version": "1.1", "headers": headers}, receive, send))
        head = dict(sent[0]["headers"])
        mine = head.get(b"set-cookie", b"").decode().split(";")[0] or cookie
        return sent[0]["status"], head, b"".join(m.get("body", b"") for m in sent[1:]).decode(), mine

    yield go
    for token in list(demo.VISITORS):
        demo.forget(token)


def bill(page, name):
    return re.search(rf'href="(/invoice/\d+)">\s*<span class="who">{name}', page)[1]


def seen(page):
    return re.search(r'name="seen" value="(\w+)"', page)[1]


def test_a_stranger_gets_invented_bills_and_a_note_on_privacy(go):
    status, head, page, cookie = go("/")
    assert status == 200 and len(set(re.findall(r'href="/invoice/(\d+)"', page))) >= len(site.REPLAY)
    assert "Demo with invented bills" in page and "NZ$" in page
    assert b"httponly" in head[b"set-cookie"].lower() and b"samesite=lax" in head[b"set-cookie"].lower()
    assert "default-src 'none'" in head[b"content-security-policy"].decode()
    for text in ("two unused hours", "not enter real", "IP address"):
        assert text in go("/help", cookie=cookie)[2]


def test_two_visitors_never_see_each_other(go):
    one, two = go("/"), go("/")
    assert one[3] != two[3]
    path = bill(one[2], "Penhale Dry Goods")
    page = go(path, cookie=one[3])[2]
    done = go(path, {"seen": seen(page), "decision": "reject", "note": "only-mine-7391"}, cookie=one[3])
    assert done[0] == 303 and "only-mine-7391" in go(path, cookie=one[3])[2]
    for cookie in (two[3], None, "demo_visitor=guess", "demo_visitor=../../x"):
        for where in (path, "/", "/history.csv"):
            assert "only-mine-7391" not in go(where, cookie=cookie)[2]
    assert "only-mine-7391" in go("/history.csv", cookie=one[3])[2]
    assert "only-mine-7391" not in go(bill(go("/")[2], "Penhale Dry Goods"))[2]  # nor does the next one


@pytest.mark.parametrize("path", ["/check", "/import", "/read-pdf", "/model", "/people", "/sign-in", "/sign-out", "/invoice/1/correct"])
def test_nothing_of_your_own_can_be_brought_in(go, path):
    cookie = go("/")[3]
    assert go(path, cookie=cookie)[0] == go(path, {"x": "1"}, cookie=cookie)[0] == 404


def test_no_page_links_to_what_is_off(go):
    _, _, front, cookie = go("/")
    pages = [front, *(go(path, cookie=cookie)[2] for path in ("/help", "/replay", "/replay/g08", "/nothing", bill(front, "Penhale Dry Goods")))]
    for page in pages:
        for off in ("/check", "/import", "/model", "/people", "/sign-in", "/sign-out", "/correct"):
            assert f'"{off}' not in page and f'{off}"' not in page, off


def test_every_bill_can_be_asked_about_and_gives_the_recorded_answer(go):
    _, _, front, cookie = go("/")
    asked = 0
    for path in dict.fromkeys(re.findall(r'href="(/invoice/\d+)"', front)):
        before = go(path, cookie=cookie)[2]
        if "/ask" not in before:
            continue  # code settles it, or there is no recording
        asked += 1
        assert "recorded" in before
        assert go(path + "/ask", {"books": "NZ"}, cookie=cookie)[0] == 303
        after = go(path, cookie=cookie)[2]
        assert "The AI suggests" in after and "recorded" in after or "Our records suggest" in after
        assert "on this computer" not in after
    assert asked == len(site.REPLAY)


def test_a_recorded_payment_still_needs_its_tick(go):
    _, _, front, cookie = go("/")
    path = bill(front, "Penhale Dry Goods")
    go(path + "/ask", {"books": "NZ"}, cookie=cookie)
    page = go(path, cookie=cookie)[2]
    form = {"seen": seen(page), "decision": "approve", "note": "ok"}
    assert go(path, form, cookie=cookie)[0] == 400
    tick = re.search(r'name="confirmed" value="([^"]+)"', page)[1]
    assert go(path, form | {"confirmed": tick}, cookie=cookie)[0] == 303


def test_no_model_and_no_network_is_ever_used(go, monkeypatch):
    monkeypatch.setattr(site.model, "post", lambda *a, **k: pytest.fail("asked the local model"))
    monkeypatch.setattr(site.model, "hosted", lambda *a, **k: pytest.fail("asked a provider"))
    _, _, front, cookie = go("/")
    assert go(bill(front, "Penhale Dry Goods") + "/ask", {"books": "NZ"}, cookie=cookie)[0] == 303


def test_a_long_reason_in_hindi_is_saved(go):
    _, _, front, cookie = go("/")
    path = bill(front, "Penhale Dry Goods")
    form = {"seen": seen(go(path, cookie=cookie)[2]), "decision": "reject", "note": "क" * 1000}
    assert go(path, form, cookie=cookie)[0] == 303


def test_limits(go, monkeypatch):
    _, _, front, cookie = go("/")
    path = bill(front, "Penhale Dry Goods")
    assert go(path, {"note": "x" * demo.LARGEST}, cookie=cookie)[0] == 413
    assert go(path, {}, cookie=cookie, origin="http://evil.example")[0] == 403
    assert go("/", host="evil.example")[0] == 400
    monkeypatch.setattr(demo, "POSTS", 2)
    assert [go(path, {"decision": "x"}, cookie=cookie)[0] for _ in range(3)] == [400, 400, 429]
    monkeypatch.setattr(demo, "A_MINUTE", len(demo.ARRIVED))
    assert go("/")[0] == 503 and go("/", cookie=cookie)[0] == 200


def test_old_and_surplus_visitors_are_deleted_from_disk(go, monkeypatch):
    first = go("/")[3]
    folder = demo.VISITORS[first.split("=")[1]].folder
    assert folder.exists()
    monkeypatch.setattr(demo, "MOST", 1)
    second = go("/")[3].split("=")[1]
    assert list(demo.VISITORS) == [second] and not folder.exists()
    demo.VISITORS[second].last -= demo.IDLE + 1
    folder = demo.VISITORS[second].folder
    demo.sweep()
    assert not demo.VISITORS and not folder.exists()


def test_a_request_cannot_bring_a_deleted_visitor_back(go, monkeypatch):
    cookie = go("/")[3]
    token = cookie.split("=")[1]
    folder, real = demo.VISITORS[token].folder, site.open_database
    monkeypatch.setattr(site, "open_database", lambda: (demo.forget(token), real())[1])
    go("/history.csv", cookie=cookie)
    assert not demo.VISITORS and not folder.exists()


def test_reading_pages_makes_no_database(go):
    for path in ("/replay", "/replay/g08", "/help", "/static/none.js", "/nothing"):
        assert b"set-cookie" not in go(path)[1]
    assert not demo.VISITORS


def test_the_cookie_is_secure_when_hosted(go, monkeypatch):
    monkeypatch.setattr(demo, "HOSTED", True)
    _, head, page, cookie = go("/")
    path = bill(page, "Penhale Dry Goods")
    assert go(path, {"decision": "x"}, cookie=cookie, origin="https://localhost")[0] == 400  # the host ends https for us
    assert b"secure" in head[b"set-cookie"].lower() and b"strict-transport-security" in head
