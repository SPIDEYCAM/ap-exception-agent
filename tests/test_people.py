"""Sign-in: nobody can act under someone else's name."""

import re
import time

import pytest

from desk import db, people
from tests.test_web import OWN, decisions, look, visit, waiting  # noqa: F401
from web import app as site

WORD = "correct horse battery"


@pytest.fixture
def door(visit, monkeypatch):  # noqa: F811
    """door(path, form, cookie) as a stranger, and nobody has an account yet."""
    monkeypatch.setattr(site, "MISSES", {})
    return lambda path, form=None, cookie=None: visit(path, form, cookie=cookie, person=None)


def enter(door, name="Ann", password=WORD, **more):
    status, headers, page = door("/sign-in", {"name": name, "password": password} | more)
    return status, headers.get(b"set-cookie", b"").decode(), page


def test_nothing_opens_or_saves_without_signing_in(door, visit):  # noqa: F811
    visit("/")
    bill = waiting("LS-0562")
    form = {"decision": "reject", "who": "bo", "note": "x", "seen": look(visit, bill)}
    for path, body in [("/", None), (f"/invoice/{bill}", None), (f"/invoice/{bill}", form),
                       (f"/invoice/{bill}/ask", {"to": ""}), ("/check", OWN), ("/check", None),
                       ("/model", None), ("/people", None), ("/people", {"name": "x", "password": WORD}),
                       ("/nowhere", None), ("/static/../people", None)]:
        status, headers, _ = door(path, body)
        assert (status, headers[b"location"]) == (303, b"/sign-in"), path
    assert decisions(bill) == []
    assert door("/static/nowhere.css")[0] == 404  # so the sign-in page can have its style


def test_the_first_visitor_makes_the_first_account_and_only_the_first(door):
    assert "first account" in door("/sign-in")[2]
    status, cookie, _ = enter(door)
    assert status == 303 and "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert door("/", cookie=cookie.split(";")[0])[0] == 200
    assert "first account" not in door("/sign-in")[2]
    assert enter(door, "Eve", "another long password")[0] == 400  # signing in, not signing up
    conn = db.connect(site.DATABASE)
    assert [r["name"] for r in conn.execute("SELECT name FROM users")] == ["Ann"]


def test_a_password_is_never_stored_or_shown(door):
    enter(door)
    page = enter(door, "Ann", WORD + "x")[2]
    assert WORD not in page and "Ann" in page
    assert WORD.encode() not in site.DATABASE.read_bytes()


def test_wrong_name_and_wrong_password_look_the_same_and_guessing_stops(door, monkeypatch):
    enter(door)
    said = [re.search(r'role="alert">([^<]+)', enter(door, *who)[2])[1]
            for who in (("Ann", "wrong password"), ("Nobody", "wrong password"))]
    assert said[0] == said[1]
    for _ in range(site.TRIES):
        enter(door, " ANN", "wrong password")
    assert "minutes" in enter(door)[2]  # even the right one, for now
    now = time.monotonic()
    monkeypatch.setattr(site.time, "monotonic", lambda: now + site.WAIT + 1)
    assert enter(door)[0] == 303


def test_a_decision_and_an_upload_use_the_signed_in_name(door, visit):  # noqa: F811
    cookie = enter(door)[1].split(";")[0]
    bill = waiting("LS-0562")
    seen = re.search(r'name="seen" value="(\w+)"', door(f"/invoice/{bill}", cookie=cookie)[2])[1]
    assert door(f"/invoice/{bill}", {"seen": seen, "who": "Someone Else", "note": "ok",
                                     "decision": "reject"}, cookie)[0] == 303
    assert decisions(bill) == [("reject", "Ann")]
    assert door("/check", OWN | {"who": "Someone Else"}, cookie)[0] == 303
    conn = db.connect(site.DATABASE)
    assert conn.execute("SELECT uploaded_by FROM invoices ORDER BY id DESC").fetchone()[0] == "Ann"


def test_only_the_first_person_adds_people(door):
    ann = enter(door)[1].split(";")[0]
    assert door("/people", {"name": "Bo", "password": "a long password"}, ann)[0] == 303
    for name, password, why in [("bo ", "a long password", "already"), ("Cy", "short", "10"),
                                (" ", "a long password", "name"), ("Cy", "x" * 201, "200")]:
        status, _, page = door("/people", {"name": name, "password": password}, ann)
        assert status == 400 and why in page
    bo = enter(door, "bo", "a long password")[1].split(";")[0]
    assert door("/people", {"name": "Cy", "password": "a long password"}, bo)[0] == 403
    assert "Add a person" not in door("/people", cookie=bo)[2]


def test_changing_a_password_needs_the_old_one_and_signs_out_other_browsers(door):
    here, there = (enter(door)[1].split(";")[0] for _ in range(2))
    form = {"old": "wrong password", "new": "brand new password"}
    assert door("/people", form, here)[0] == 400
    assert door("/people", form | {"old": WORD}, here)[0] == 303
    assert door("/", cookie=here)[0] == 200 and door("/", cookie=there)[0] == 303
    assert enter(door)[0] == 400 and enter(door, "Ann", "brand new password")[0] == 303


def test_signing_out_or_two_idle_hours_ends_it_and_drops_the_api_key(door, monkeypatch):
    cookie = enter(door)[1].split(";")[0]
    site.KEYS["mine"] = ["groq", "k" * 20, time.monotonic()]
    both = f"{cookie}; {site.COOKIE}=mine"
    assert door("/sign-out", {"x": "y"}, both)[0] == 303
    assert door("/", cookie=cookie)[0] == 303 and "mine" not in site.KEYS
    cookie = enter(door)[1].split(";")[0]
    now = time.monotonic()
    monkeypatch.setattr(site.time, "monotonic", lambda: now + site.IDLE + 1)
    assert door("/", cookie=cookie)[0] == 303


def test_another_person_signing_in_does_not_inherit_the_api_key(door):
    enter(door)
    site.KEYS["mine"] = ["groq", "k" * 20, time.monotonic()]
    door("/sign-in", {"name": "Ann", "password": WORD}, f"{site.COOKIE}=mine")
    assert "mine" not in site.KEYS


def test_two_hashes_of_one_password_differ():
    conn = db.connect(":memory:")
    people.add(conn, "a", WORD)
    people.add(conn, "b", WORD)
    one, two = (r[0] for r in conn.execute("SELECT password FROM users"))
    assert one != two and people.find(conn, "A ", WORD) == "a" and people.find(conn, "b", "x") is None


def test_a_large_bill_needs_two_people_on_the_page(visit):  # noqa: F811
    visit("/check", OWN | {"ordered": ["1000", ""], "arrived": ["1000", ""], "billed": ["1000", ""],
                           "order_price": ["9.00", ""], "price": ["9.00", ""], "total": "9005.00"})
    bill = waiting("TW-1")
    assert "second person" in visit(f"/invoice/{bill}")[2]
    form = {"decision": "approve", "note": "", "seen": look(visit, bill)}
    assert visit(f"/invoice/{bill}", form | {"who": "bo"})[0] == 303
    page = visit(f"/invoice/{bill}")[2]
    assert "First approval" in page and "bo" in page and "Your decision" in page
    assert "Approved once" in visit("/")[2]
    form["seen"] = look(visit, bill)
    assert "P17" in visit(f"/invoice/{bill}", form | {"who": "bo"})[2]
    assert visit(f"/invoice/{bill}", form | {"who": "cy"})[0] == 303
    assert decisions(bill) == [("escalate", "bo"), ("approve", "cy")]
