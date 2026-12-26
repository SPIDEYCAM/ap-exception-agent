"""Regressions from the Phase 1 code review: ways a bad document once came out clean."""

import sqlite3

import pytest

from desk import db


def bill(shop, qty, **over):
    return shop.invoice([("widget", qty, "10.00")], **over)


def test_older_waiting_invoice_sees_a_newer_approved_one(shop):
    old = bill(shop, "100", date="2025-01-01")
    new = bill(shop, "100", date="2025-06-01")
    assert shop.fired(old) == set()
    shop.reject(new, "approve")
    assert shop.fired(old) == {"P11", "P12"}


def test_older_waiting_invoice_sees_newer_approved_duplicate_and_orderless_bill(shop):
    old = bill(shop, "10", number="A-1", date="2025-01-01")
    shop.reject(bill(shop, "10", number="A-1", po_number=None, date="2025-06-01"), "approve")
    assert shop.fired(old) == {"P2", "P19"}


def test_escalated_invoice_can_still_be_decided_once(shop):
    invoice_id = bill(shop, "100", date="2025-01-01")
    shop.reject(invoice_id, "escalate")
    shop.reject(invoice_id, "escalate")
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == {"P11", "P12"}
    shop.reject(invoice_id)
    assert shop.fired(bill(shop, "100", date="2025-12-01")) == {"P11", "P12"}  # the second waits
    for decision in ("approve", "reject", "escalate"):
        with pytest.raises(sqlite3.IntegrityError):
            shop.reject(invoice_id, decision)


def test_decision_needs_an_invoice(shop):
    bill(shop, "1")
    with pytest.raises(sqlite3.IntegrityError):
        db.insert(shop.conn, "decisions", invoice_id=None, decision="approve", decided_by="bo")
    with pytest.raises(sqlite3.IntegrityError):
        db.insert(shop.conn, "decisions", decision="approve", decided_by="bo")


def test_another_suppliers_documents_never_make_room(shop):
    other = shop.add("vendors", name="Other")
    bill(shop, "100", vendor_id=other, date="2025-01-01")
    note = bill(shop, "100", kind="credit_note", date="2025-02-01")
    assert shop.fired(note) == {"P14"}
    shop.reject(note)
    shop.reject(1)  # the other supplier's bill
    bill(shop, "100", date="2025-06-01")
    theirs = bill(shop, "100", vendor_id=other, kind="credit_note", date="2025-07-01")
    shop.reject(theirs, "approve")
    assert shop.fired(bill(shop, "1", date="2025-09-01")) == {"P11", "P12"}


def test_credit_for_returned_goods_needs_a_new_delivery(shop):
    bill(shop, "100", date="2025-01-01")
    shop.reject(bill(shop, "40", kind="credit_note", date="2025-02-01"), "approve")
    again = bill(shop, "40", date="2025-06-01")
    assert shop.fired(again) == {"P11"}
    shop.receive("40")
    assert shop.fired(again) == set()


def test_shipping_on_an_earlier_bill_without_a_valid_order(shop):
    first = shop.invoice([("bolt", "1", "5.00")], po_number="PO 1", shipping="20",
                         date="2025-01-01")
    shop.reject(first, "approve")
    assert shop.fired(bill(shop, "10", shipping="20", date="2025-06-01")) == {"P19"}
    assert shop.fired(bill(shop, "11", date="2025-08-01")) == set()


def test_numbers_that_differ_in_separators_are_not_exact_duplicates(shop):
    bill(shop, "10", number="2026-1-11", date="2026-01-11")
    result = shop.check(bill(shop, "10", number="2026-11-1", date="2026-11-01"))
    assert result.outcome == "escalate"
    assert {f.rule for f in result.findings} == {"P20"}


def test_unicode_forms_of_one_code_are_the_same(shop):
    shop.add("po_lines", po_number="PO-1", item="CAF\u00c9-1", unit="each", qty="100",
             unit_price="10.00")
    shop.receive("100", item="CAF\u00c9-1")
    first = shop.invoice([("CAFE\u0301-1", "100", "10.00")], date="2025-01-01")
    assert shop.fired(first) == set()
    second = shop.invoice([("CAF\u00c9-1", "100", "10.00")], date="2025-06-01")
    assert shop.fired(second) == {"P11", "P12"}
    assert db.normal("\uff21\uff22-1") == db.normal("AB1")  # full-width letters


def test_price_limit_cannot_be_avoided_by_splitting_invoices(shop):
    shop.order("PO-2", shop.vendor, qty="1000", price="100.00", received="1000")

    def priced(qty, price, day):
        return shop.fired(shop.invoice([("widget", qty, price)], po_number="PO-2", date=day))

    assert priced("11", "100.90", "2025-01-01") == set()
    assert priced("10", "100.90", "2025-03-01") == {"P10"}
    assert priced("12", "100.00", "2025-05-01") == set()  # its own price is right


def test_many_lines_do_not_widen_the_total_check(shop):
    lines = [("widget", "10", "10.00")] + [("widget", "0", "10.00")] * 999
    assert shop.check(shop.invoice(lines, total="110.00")).outcome == "escalate"
    assert shop.check(shop.invoice(lines, subtotal="100.02")).outcome == "escalate"


def test_small_line_overcharges_do_not_add_up(shop):
    lines = [("widget", "0.001", "10.00", "each", "0.02")] * 200  # each a cent over
    assert shop.check(shop.invoice(lines)).outcome == "escalate"


def test_rejecting_an_escalated_invoice_frees_its_quantity(shop):
    first = bill(shop, "100", date="2025-01-01")
    shop.reject(first, "escalate")
    shop.reject(first)
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == set()


def test_total_must_add_up_however_many_lines(shop):
    lines = [("widget", "1", "10.00")] * 10
    assert shop.fired(shop.invoice(lines, total="100.05")) == {"P4"}


def test_same_number_from_another_supplier_is_not_a_duplicate(shop):
    other = shop.add("vendors", name="Other")
    bill(shop, "10", vendor_id=other, number="A-1")
    assert shop.fired(bill(shop, "10", number="A-1")) == set()


def test_replace_cannot_overwrite_an_escalation(shop):
    invoice_id = bill(shop, "1")
    shop.reject(invoice_id, "escalate")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        shop.conn.execute("REPLACE INTO decisions (id, invoice_id, decision, decided_by)"
                          " VALUES (1, ?, 'approve', 'x')", (invoice_id,))


def test_order_wide_price_limit_reports_the_limit_it_used(shop):
    shop.order("PO-2", shop.vendor, qty="1000", price="100.00", received="1000")
    other = shop.add("vendors", name="Other")

    def priced(day, **over):
        return shop.invoice([("widget", "10", "100.90")], po_number="PO-2", date=day, **over)

    priced("2025-01-01", vendor_id=other)
    first = priced("2025-03-01")
    assert shop.fired(first) == set()  # another supplier's prices do not count
    second = shop.check(priced("2025-06-01"))
    assert [(f.rule, f.expected, f.actual) for f in second.findings] == [("P10", 10, 18)]
    assert shop.fired(priced("2025-09-01", kind="credit_note")) == set()


def test_dollar_limit_applies_to_a_credit_note(shop):
    shop.order("PO-2", shop.vendor, qty="1000", price="100.00", received="1000")
    shop.invoice([("widget", "20", "100.00")], po_number="PO-2", date="2025-01-01")
    note = shop.invoice([("widget", "20", "100.60")], po_number="PO-2", kind="credit_note",
                        date="2025-06-01")  # $12 off, but only 0.6%
    assert shop.fired(note) == {"P10"}


def test_duplicate_on_two_valid_orders(shop):
    shop.order("PO-2", shop.vendor)
    bill(shop, "10", number="A-1", date="2025-01-01")
    second = bill(shop, "10", number="A-1", po_number="PO-2", date="2025-06-01")
    assert shop.fired(second) == {"P2"}


def test_earlier_item_missing_from_an_otherwise_valid_order(shop):
    shop.order("PO-2", shop.vendor)
    shop.add("po_lines", po_number="PO-2", item="bolt", unit="each", qty="5", unit_price="5.00")
    shop.receive("5", po="PO-2", item="bolt")
    shop.reject(shop.invoice([("bolt", "5", "5.00")], date="2025-01-01"), "approve")
    later = shop.invoice([("bolt", "5", "5.00")], po_number="PO-2", date="2025-06-01")
    assert shop.fired(later) == {"P19"}
