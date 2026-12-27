"""Correcting what we typed about an order, and adding a bank account that was not known."""

import json
import sqlite3
from contextlib import closing

import pytest

from desk import db, rules
from tests.test_web import OWN, UNKNOWN, look, visit, waiting  # noqa: F401
from web import app as site

ZEROS = OWN | {"ordered": ["0", ""], "order_price": ["0", ""], "arrived": ["0", ""], "order_shipping": "0"}
RIGHT = {"item": ["Candle"], "ordered": ["10"], "order_price": ["4.50"], "arrived": ["10"], "order_shipping": "5",
         "reason": "I typed zeros"}


@pytest.fixture
def fix(visit):  # noqa: F811
    def fix(number, change, who="ann"):
        bill = waiting(number)
        with closing(db.connect(site.DATABASE)) as conn:
            seen = site.load_case(conn, bill)["seen"]  # a decided bill has no form to read it from
        return visit(f"/invoice/{bill}/correct", {"seen": seen, "who": who} | change)
    return fix


def fired(number):
    with closing(db.connect(site.DATABASE)) as conn:
        return {f.rule for f in rules.check(conn, waiting(number)).findings}


def log():
    with closing(db.connect(site.DATABASE)) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM corrections ORDER BY id")]


def approve(visit, number, who):  # noqa: F811
    bill = waiting(number)
    return visit(f"/invoice/{bill}", {"seen": look(visit, bill), "who": who, "decision": "approve", "note": "ok"})


def test_typed_zeros_can_be_corrected_and_the_page_says_who_did_it(visit, fix):  # noqa: F811
    visit("/check", ZEROS)
    assert {"P10", "P11", "P12", "P13"} == fired("TW-1")
    assert fix("TW-1", RIGHT, "cat")[0] == 303 and fired("TW-1") == set()
    (row,) = log()
    assert row["corrected_by"] == "cat" and row["reason"] == "I typed zeros" and row["order_number"] == "PO-1"
    was, now = json.loads(row["was"]), json.loads(row["now"])
    assert was["Candle"] == ["0", "0", "0"] and now["Candle"] == ["10", "4.50", "10"]
    page = visit(f"/invoice/{waiting('TW-1')}")[2]
    assert "Corrected by cat" in page and "I typed zeros" in page


def test_whoever_corrects_cannot_approve_what_it_affects(visit, fix):  # noqa: F811
    visit("/check", ZEROS)
    fix("TW-1", RIGHT, "cat")
    status, _, page = approve(visit, "TW-1", "CAT")
    assert status == 400 and "corrected" in page
    assert approve(visit, "TW-1", "bo")[0] == 303


def test_an_order_we_did_not_know_can_be_filled_in_later(visit, fix):  # noqa: F811
    visit("/check", OWN | UNKNOWN)
    assert fired("TW-1") == {"P6"}
    assert fix("TW-1", RIGHT)[0] == 303 and fired("TW-1") == set()
    assert json.loads(log()[0]["was"]) == {}


def test_what_arrived_can_go_back_to_unknown(visit, fix):  # noqa: F811
    visit("/check", OWN | {"arrived": ["10", ""], "price": ["4.00", ""], "total": "45.00"})
    assert fired("TW-1") == set()
    assert fix("TW-1", RIGHT | {"order_price": ["4.00"], "arrived": [""]})[0] == 303
    assert "No delivery is recorded" in visit(f"/invoice/{waiting('TW-1')}")[2]


@pytest.mark.parametrize("change, why", [
    ({"reason": " "}, "reason"), ({"ordered": [""]}, "ordered"), ({"order_price": ["x"]}, "order price"),
    ({"order_shipping": ""}, "Shipping agreed"), ({"item": ["Wick"]}, "every item"), ({"arrived": ["-1"]}, "arrived"),
    ({"seen": "old"}, "Something changed"), ({"books": "IN"}, "country changed"),
    ({"ordered": ["0"], "order_price": ["0"], "arrived": ["0"], "order_shipping": "0"}, "Nothing was changed")])
def test_a_bad_correction_changes_nothing(visit, fix, change, why):  # noqa: F811
    visit("/check", ZEROS)
    before = fired("TW-1")
    status, _, page = fix("TW-1", RIGHT | change)
    assert status == 400 and why in page and fired("TW-1") == before and log() == []


def test_a_decided_or_already_used_order_is_left_alone(visit, fix):  # noqa: F811
    visit("/check", OWN | {"arrived": ["10", ""], "price": ["4.00", ""], "total": "45.00"})
    with closing(db.connect(site.DATABASE)) as conn, conn:  # a second bill on the same order
        vendor = conn.execute("SELECT vendor_id FROM invoices WHERE number = 'TW-1'").fetchone()[0]
        two = db.insert(conn, "invoices", vendor_id=vendor, number="TW-2", po_number="po-1", kind="invoice", currency="USD",
                        date="2026-12-02", subtotal="4.00", tax="0", shipping="0", total="4.00", uploaded_by="ann")
        db.insert(conn, "invoice_lines", invoice_id=two, item="Candle", unit="each", qty="1", unit_price="4.00", amount="4.00")
    assert approve(visit, "TW-1", "bo")[0] == 303
    for number in ("TW-1", "TW-2"):
        status, _, page = fix(number, RIGHT)
        assert status == 400 and "decided" in page
    assert log() == []


def test_another_suppliers_order_cannot_be_corrected(visit, fix):  # noqa: F811
    visit("/check", ZEROS)
    with closing(db.connect(site.DATABASE)) as conn, conn:
        conn.execute("UPDATE invoices SET po_number = 'PO-7733', po_key = 'po7733' WHERE number = 'TW-1'")
        before = [tuple(r) for r in conn.execute("SELECT * FROM po_lines WHERE po_number = 'PO-7733'")]
    status, _, page = fix("TW-1", RIGHT)
    assert status == 400 and "another supplier" in page
    with closing(db.connect(site.DATABASE)) as conn:
        assert before == [tuple(r) for r in conn.execute("SELECT * FROM po_lines WHERE po_number = 'PO-7733'")]


def test_several_deliveries_are_not_overwritten(visit, fix):  # noqa: F811
    visit("/check", ZEROS | {"arrived": ["4", ""]})
    with closing(db.connect(site.DATABASE)) as conn, conn:
        db.insert(conn, "receipts", po_number="PO-1", item="Candle", qty="3", date="2026-12-02")
    status, _, page = fix("TW-1", RIGHT)
    assert status == 400 and "several deliveries" in page
    assert fix("TW-1", RIGHT | {"arrived": ["7"]})[0] == 303  # the rest can still be corrected


def test_a_bank_account_can_be_added_once_and_someone_else_must_approve(visit, fix):  # noqa: F811
    visit("/check", OWN | {"arrived": ["10", ""], "price": ["4.00", ""], "total": "45.00", "bank": "ACC-1"})
    visit("/check", OWN | {"number": "TW-2", "order": "PO-2", "arrived": ["10", ""], "price": ["4.00", ""],
                           "total": "45.00", "bank": "ACC-2"})
    assert fired("TW-1") == fired("TW-2") == {"P1"}
    assert fix("TW-1", {"bank_on_file": "ACC-1", "reason": " "}, "cat")[0] == 400
    assert fix("TW-1", {"bank_on_file": "ACC-1", "reason": "our 2024 contract"}, "cat")[0] == 303
    assert fired("TW-1") == set() and fired("TW-2") == {"P1"}
    for number in ("TW-1", "TW-2"):  # said on every bill of theirs, and barred on every one
        page = visit(f"/invoice/{waiting(number)}")[2]
        assert "Bank account added by cat" in page and "our 2024 contract" in page
        assert approve(visit, number, "cat")[0] == 400
    status, _, page = fix("TW-2", {"bank_on_file": "ACC-2", "reason": "new one"}, "bo")
    assert status == 400 and "never be replaced" in page and len(log()) == 1
    assert "The bank details are not the ones we have on file." in visit(f"/invoice/{waiting('TW-2')}")[2]
    assert approve(visit, "TW-1", "bo")[0] == 303


def test_a_first_approval_lapses_when_a_record_is_corrected(visit, fix):  # noqa: F811
    visit("/check", OWN | {"ordered": ["2000", ""], "arrived": ["2000", ""], "billed": ["2000", ""], "price": ["4.00", ""],
                           "total": "8005.00"})
    assert approve(visit, "TW-1", "bo")[0] == 303
    assert "First approval by bo" in visit(f"/invoice/{waiting('TW-1')}")[2]
    assert fix("TW-1", RIGHT | {"ordered": ["2000"], "order_price": ["4.00"], "arrived": ["1999"]})[0] == 303
    assert "First approval by bo" not in visit(f"/invoice/{waiting('TW-1')}")[2]


def test_the_first_approver_cannot_correct_and_leave_the_approval_standing(visit, fix):  # noqa: F811
    visit("/check", OWN | {"ordered": ["2000", ""], "arrived": ["2000", ""], "billed": ["2000", ""], "price": ["4.00", ""],
                           "total": "8005.00"})
    approve(visit, "TW-1", "bo")
    # Ordering more changes no check, but the approval must lapse all the same.
    assert fix("TW-1", RIGHT | {"ordered": ["3000"], "order_price": ["4.00"], "arrived": ["2000"]}, "bo")[0] == 303
    assert fired("TW-1") == set() and "First approval by bo" not in visit(f"/invoice/{waiting('TW-1')}")[2]
    assert approve(visit, "TW-1", "cat")[0] == 303
    with closing(db.connect(site.DATABASE)) as conn:
        assert not conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND decision = 'approve'",
                                (waiting("TW-1"),)).fetchone()  # cat is now the first, and bo is barred


def test_the_log_cannot_be_changed(visit, fix):  # noqa: F811
    visit("/check", ZEROS)
    fix("TW-1", RIGHT)
    with closing(db.connect(site.DATABASE)) as conn:
        for sql in ("UPDATE corrections SET corrected_by = 'x'", "DELETE FROM corrections",
                    "INSERT OR REPLACE INTO corrections SELECT * FROM corrections"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(sql)
