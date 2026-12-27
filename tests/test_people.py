"""Sign-in: nobody can act under someone else's name."""

import re
import time
from functools import partial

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
    status, headers, page = door("/sign-in", {"name": name, "password": password, "country": "US"} | more)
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
    conn = db.connect(site.DATABASE.with_name("people.db"))
    assert [r["name"] for r in conn.execute("SELECT name FROM users")] == ["Ann"]


def test_a_password_is_never_stored_or_shown(door):
    enter(door)
    page = enter(door, "Ann", WORD + "x")[2]
    assert WORD not in page and "Ann" in page
    assert WORD.encode() not in site.DATABASE.with_name("people.db").read_bytes()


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
    door("/", cookie=cookie)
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


def test_each_country_has_its_own_books_and_nothing_is_lost(door):
    cookie = enter(door, country="IN")[1].split(";")[0]
    front = door("/", cookie=cookie)[2]
    assert "₹2,420.00" in front and "$" not in front
    bill = re.search(r'class="go" href="/invoice/(\d+)"', front)[1]
    page = door(f"/invoice/{bill}", cookie=cookie)[2]
    assert "₹" in page and "$" not in page.split('class="papers"')[1] and "GST" in page
    assert "₹4,00,000.00 or more needs two people" in door("/help", cookie=cookie)[2]
    seen = re.search(r'name="seen" value="(\w+)"', page)[1]
    form = {"decision": "reject", "note": "no", "seen": seen}
    assert door("/people", {"country": "NZ"}, cookie)[0] == 303
    assert door(f"/invoice/{bill}", form, cookie)[0] == 400  # an old tab cannot decide in other books
    assert "₹" not in door("/", cookie=cookie)[2]
    assert door("/people", {"country": "IN"}, cookie)[0] == 303
    assert door(f"/invoice/{bill}", form, cookie)[0] == 303
    assert door("/people", {"country": "XX"}, cookie)[0] == 400
    assert sorted(p.name for p in site.DATABASE.parent.glob("*.db")) == ["people.db", "web-IN.db", "web-NZ.db"]


def test_an_account_needs_a_country_and_only_the_first_person_changes_it(door):
    assert enter(door, country="")[0] == 400 and "first account" in door("/sign-in")[2]
    ann = enter(door)[1].split(";")[0]
    door("/people", {"name": "Bo", "password": "a long password"}, ann)
    bo = enter(door, "Bo", "a long password")[1].split(";")[0]
    assert door("/people", {"country": "IN"}, bo)[0] == 403


def test_accounts_from_before_there_were_countries_still_work(door):
    conn = db.connect(site.DATABASE)
    people.add(conn, "Ann", WORD)
    conn.commit()
    conn.close()
    assert "first account" not in door("/sign-in")[2]
    cookie = enter(door)[1].split(";")[0]
    assert "$2,420.00" in door("/", cookie=cookie)[2]


def test_a_new_person_is_shown_where_to_start_until_they_decide(visit):  # noqa: F811
    visit = partial(visit, person="Dee")
    front = visit("/")[2]
    assert '<details class="start" open>' in front
    bill = re.search(r'class="go" href="/invoice/(\d+)"', front)[1]
    assert visit(f"/invoice/{bill}", {"decision": "reject", "note": "x", "seen": look(visit, bill)})[0] == 303
    assert 'class="start" open' not in visit("/")[2]
    assert "Where your data is" in visit("/help")[2]


def test_your_own_invoice_uses_your_countrys_numbers(door):
    cookie = enter(door, country="EU")[1].split(";")[0]
    assert "VAT" in door("/check", cookie=cookie)[2]
    typed = OWN | {"books": "EU", "order_price": ["4,00", ""], "price": ["4,50", ""], "total": "50,00"}
    assert door("/check", typed, cookie)[0] == 303
    conn = db.connect(site.DATABASE.with_name("web-EU.db"))
    row = conn.execute("SELECT currency, total FROM invoices ORDER BY id DESC").fetchone()
    assert tuple(row) == ("EUR", "50.00")
    assert "not a number" in door("/check", typed | {"number": "9", "order": "PO-9", "total": "1.500"}, cookie)[2]


def test_an_old_tab_cannot_write_or_ask_in_another_countrys_books(door, monkeypatch):
    cookie = enter(door, country="IN")[1].split(";")[0]
    door("/", cookie=cookie)
    door("/people", {"country": "US"}, cookie)
    monkeypatch.setattr(site, "take_turn", lambda *a: pytest.fail("it asked"))
    orders = "supplier,order,shipping,item,unit,quantity,price\nA,P-1,0,W,each,1,1\n"
    for path, form in (("/check", OWN), ("/invoice/1/ask", {"to": ""}),
                       ("/import", {"kind": "orders", "text": orders, "new": "yes"})):
        for books in ("IN", ""):
            status, _, page = door(path, form | {"books": books}, cookie)
            assert status == 400 and "country changed" in page, path
            if path != "/invoice/1/ask":  # sending the page that came back must not get past it
                assert f'name="books" value="{books}"' in page
    for path in ("/check", "/import"):
        assert 'name="books" value="US"' in door(path, cookie=cookie)[2]
    assert 'name="books" value="US"' in door(f"/invoice/{waiting('RC-8817')}", cookie=cookie)[2]


def test_a_moved_account_leaves_no_old_password_behind(door):
    conn = db.connect(site.DATABASE)
    people.add(conn, "Ann", WORD)
    conn.commit()
    stored = conn.execute("SELECT password FROM users").fetchone()[0].encode()
    conn.close()
    cookie = enter(door)[1].split(";")[0]
    door("/", cookie=cookie)
    assert stored not in site.DATABASE.read_bytes()


def test_damaged_american_books_do_not_lock_everyone_out(door):
    cookie = enter(door, country="NZ")[1].split(";")[0]
    door("/", cookie=cookie)
    site.DATABASE.write_bytes(b"not a database at all" * 500)
    assert door("/", cookie=cookie)[0] == 200 and door("/sign-in")[0] == 200


def test_busy_books_never_offer_someone_elses_first_account(door, monkeypatch):
    conn = db.connect(site.DATABASE)
    people.add(conn, "Ann", WORD)
    conn.commit()
    conn.execute("BEGIN EXCLUSIVE")
    real = db.connect

    def hurried(path):
        opened = real(path)
        opened.execute("PRAGMA busy_timeout = 50")
        return opened

    monkeypatch.setattr(site.db, "connect", hurried)
    status, _, page = door("/sign-in")
    assert status == 503 and "Create" not in page
    assert door("/sign-in", {"name": "Ann", "password": "a stranger's word", "country": "NZ"})[0] == 503
    conn.rollback()
    conn.close()
    assert "Create" not in door("/sign-in")[2] and enter(door)[0] == 303
    with site.closing(site.open_people()) as conn:
        assert people.find(conn, "Ann", WORD)


def test_damaged_books_with_no_accounts_yet_say_what_to_do(door):
    site.DATABASE.write_bytes(b"not a database at all" * 500)
    status, _, page = door("/sign-in")
    assert status == 500 and "desk.backup --restore" in page and "Create" not in page


def test_someone_with_american_books_can_go_back_to_them(door):
    cookie = enter(door, country="US")[1].split(";")[0]
    door("/", cookie=cookie)
    door("/people", {"country": "NZ"}, cookie)
    assert re.findall(r'<option value="(\w+)"', door("/people", cookie=cookie)[2]) == ["US", "IN", "NZ"]


def test_the_us_and_europe_are_paused_for_new_people(door):
    page = door("/sign-in")[2]
    assert re.findall(r'<option value="(\w+)"', page) == ["IN", "NZ"]


def test_an_old_backup_adds_its_people_and_changes_nobody(door):
    enter(door)
    conn = db.connect(site.DATABASE)
    people.add(conn, "Ann", "another password")
    people.add(conn, "Cy", WORD)
    conn.commit()
    conn.close()
    site.open_database().close()
    with site.closing(site.open_people()) as conn:
        assert people.everyone(conn)[0] == "Ann" and set(people.everyone(conn)) == {"Ann", "Cy"}
        assert people.find(conn, "Ann", WORD) and people.find(conn, "Cy", WORD)
        assert not people.find(conn, "Ann", "another password")


def test_a_small_foreign_bill_says_why_it_needs_two_people(door):
    cookie = enter(door)[1].split(";")[0]
    door("/", cookie=cookie)
    bill = waiting("LS-0562")
    conn = db.connect(site.DATABASE)
    conn.execute("UPDATE invoices SET currency = 'EUR' WHERE id = ?", (bill,))
    conn.commit()
    conn.close()
    page = door(f"/invoice/{bill}", cookie=cookie)[2]
    assert "This bill is in another currency: your approval counts as the first" in page
