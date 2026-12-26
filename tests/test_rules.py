import pytest


def test_clean_invoice_matches_and_check_only_reads(shop):
    invoice_id = shop.invoice(bank_account="ACC-1", shipping="20", tax="7.00")
    shop.conn.execute("PRAGMA query_only = ON")
    result = shop.check(invoice_id)
    assert (result.outcome, result.findings, result.notes) == ("matched", [], [])


def test_unknown_invoice(shop):
    with pytest.raises(LookupError):
        shop.check(999)


@pytest.mark.parametrize("over, rule, outcome", [
    ({"bank_account": "ACC-1"}, None, "matched"),
    ({"bank_account": None}, None, "matched"),
    ({"bank_account": "ACC-2"}, "P1", "escalate"),
    ({"currency": "USD"}, None, "matched"),
    ({"currency": "EUR"}, "P5", "escalate"),
    ({"po_number": "PO-1"}, None, "matched"),
    ({"po_number": None}, "P6", "investigate"),
    ({"po_number": "PO-404"}, "P6", "investigate"),
])
def test_header_rules(shop, over, rule, outcome):
    result = shop.check(shop.invoice(**over))
    assert [f.rule for f in result.findings] == ([rule] if rule else [])
    assert result.outcome == outcome


@pytest.mark.parametrize("number, total, date, rules, outcome", [
    ("inv-001 ", "100.00", "2027-01-10", {"P2"}, "reject_duplicate"),
    ("inv 001", "100.00", "2027-01-10", {"P3"}, "investigate"),
    ("INV/0.0_1", "100", "2027-01-10", {"P3"}, "investigate"),
    ("INV-002", "100.00", "2027-01-10", set(), "matched"),
    ("inv 001", "90.00", "2026-02-09", {"P3"}, "investigate"),  # 30 days
    ("inv 001", "90.00", "2027-02-10", {"P3"}, "investigate"),  # same number, any date
    ("INV-002", "100.00", "2026-02-09", {"P3"}, "investigate"),
    ("INV-002", "100.00", "2025-12-11", {"P3"}, "investigate"),  # 30 days before
    ("INV-002", "100.00", "2026-02-10", set(), "matched"),
    ("INV-002", "90.00", "2026-01-10", set(), "matched"),
])
def test_duplicates(shop, number, total, date, rules, outcome):
    shop.invoice(number="INV-001")
    qty = "9" if total == "90.00" else "10"
    second = shop.invoice([("widget", qty, "10.00")], number=number, date=date)
    assert shop.fired(second) == rules
    assert shop.check(second).outcome == outcome


def test_duplicate_only_looks_earlier_and_same_supplier_and_kind(shop):
    first = shop.invoice(number="A")
    shop.invoice(number="A")
    assert shop.fired(first) == set()
    other = shop.add("vendors", name="Other", bank_account="ACC-9")
    shop.order("PO-2", other)
    assert shop.fired(shop.invoice(number="A", vendor_id=other, po_number="PO-2")) == set()
    assert shop.fired(shop.invoice(number="A", kind="credit_note")) == set()


@pytest.mark.parametrize("lines, over, fails", [
    ([("widget", "3", "10.00", "each", "30.01")], {}, False),
    ([("widget", "3", "10.00", "each", "30.02")], {}, True),
    ([("widget", "10", "10.00")], {"subtotal": "100.01", "total": "100.01"}, False),
    ([("widget", "10", "10.00")], {"subtotal": "100.02", "total": "100.02"}, True),
    ([("widget", "1", "10.00")] * 2, {"subtotal": "20.02", "total": "20.02"}, False),
    ([("widget", "10", "10.00")], {"tax": "5", "total": "105.01"}, False),
    ([("widget", "10", "10.00")], {"tax": "5", "total": "105.02"}, True),
    ([("widget", "10", "10.00")], {"total": "99.98"}, True),
])
def test_p4_arithmetic(shop, lines, over, fails):
    result = shop.check(shop.invoice(lines, **over))
    assert ({f.rule for f in result.findings} == {"P4"}) is fails
    assert result.outcome == ("escalate" if fails else "matched")


def test_p7_order_of_another_supplier(shop):
    other = shop.add("vendors", name="Other")
    shop.order("PO-2", other)
    assert shop.fired(shop.invoice()) == set()
    assert shop.fired(shop.invoice(po_number="PO-2")) == {"P7"}


def test_p8_item_not_on_order(shop):
    assert shop.fired(shop.invoice()) == set()
    result = shop.check(shop.invoice([("gadget", "1", "5.00")]))
    assert [(f.rule, f.item) for f in result.findings] == [("P8", "gadget")]


def test_p9_unit(shop):
    assert shop.fired(shop.invoice([("widget", "1", "10.00", "each")])) == set()
    result = shop.check(shop.invoice([("widget", "1", "10.00", "case of 12")], date="2026-06-01"))
    assert [f.rule for f in result.findings] == ["P9"]
    assert result.outcome == "escalate"


@pytest.mark.parametrize("order_price, qty, price, fails", [
    ("10.00", "10", "10.00", False),
    ("10.00", "10", "10.10", False),  # exactly 1%
    ("10.00", "10", "9.90", False),
    ("10.00", "10", "10.101", True),  # just over 1%, about $1
    ("10.00", "10", "9.899", True),
    ("100.00", "20", "100.50", False),  # exactly $10, 0.5%
    ("100.00", "20", "99.50", False),
    ("100.00", "20", "100.5005", True),  # $10.01
    ("100.00", "20", "99.4995", True),
])
def test_p10_price_tolerance(shop, order_price, qty, price, fails):
    shop.order("PO-2", shop.vendor, price=order_price)
    invoice_id = shop.invoice([("widget", qty, price)], po_number="PO-2")
    assert shop.fired(invoice_id) == ({"P10"} if fails else set())


@pytest.mark.parametrize("percent, days, total, expected", [
    ("2", 10, "100.25", "98.24 if paid by 2026-01-20"),  # discount 2.005 rounds up to 2.01
    ("2", 0, "100.00", "98.00 if paid by 2026-01-10"),
])
def test_p15_discount_note(shop, percent, days, total, expected):
    invoice_id = shop.invoice([("widget", "1", total)], discount_percent=percent,
                              discount_days=days)
    shop.conn.execute("UPDATE po_lines SET unit_price = ?", (total,))
    result = shop.check(invoice_id)
    assert result.outcome == "matched"
    assert result.notes == [f"P15: early-payment discount, {expected}"]


def test_p6_failure_skips_order_rules(shop):
    result = shop.check(shop.invoice([("gadget", "500", "1", "box")], po_number=None,
                                     shipping="999"))
    assert [f.rule for f in result.findings] == ["P6"]


def test_precedence_reports_everything(shop):
    shop.invoice(number="A")
    dup = shop.invoice(number="A", bank_account="BAD")
    assert shop.fired(dup) == {"P1", "P2"}
    assert shop.check(dup).outcome == "escalate"
    dup2 = shop.invoice([("widget", "10", "10.00"), ("gadget", "1", "0")], number="a")
    assert shop.fired(dup2) == {"P2", "P8"}
    assert shop.check(dup2).outcome == "reject_duplicate"


def test_p4_invoice_without_lines(shop):
    assert shop.check(shop.invoice([], shipping="20")).outcome == "escalate"


@pytest.mark.parametrize("tax, fails", [("18.00", False), ("18.01", True), ("5000", True)])
def test_p18_tax_limit(shop, tax, fails):
    result = shop.check(shop.invoice(shipping="20", tax=tax))  # 15% of 100 + 20
    assert {f.rule for f in result.findings} == ({"P18"} if fails else set())
    assert result.outcome == ("escalate" if fails else "matched")


def test_p10_cannot_be_avoided_by_splitting_lines(shop):
    shop.order("PO-2", shop.vendor, qty="1000", price="100.00", received="1000")
    line = ("widget", "10", "100.90")  # $9 over on each line, under 1%
    assert shop.fired(shop.invoice([line], po_number="PO-2")) == set()
    assert shop.fired(shop.invoice([line, line], po_number="PO-2")) == {"P10"}


def test_p7_hides_the_other_suppliers_order(shop):
    shop.order("PO-2", shop.add("vendors", name="Other"), qty="1", price="77.77")
    result = shop.check(shop.invoice(po_number="PO-2", shipping="50"))
    assert [f.rule for f in result.findings] == ["P7"]


@pytest.mark.parametrize("qty, rule", [("10", "P2"), ("9", "P3")])
def test_duplicate_of_a_rejected_invoice_is_still_caught(shop, qty, rule):
    shop.reject(shop.invoice(number="INV-001"))
    assert shop.fired(shop.invoice([("widget", qty, "10.00")], number="INV-001")) == {rule}


def test_p3_ignores_order_number_spelling(shop):
    shop.invoice(po_number="po 1")
    assert shop.fired(shop.invoice()) == {"P3", "P19"}
