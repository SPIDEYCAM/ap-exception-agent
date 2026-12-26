import pytest


def bill(shop, qty, **over):
    return shop.invoice([("widget", qty, "10.00")], **over)


@pytest.fixture
def partial(shop):
    shop.order("PO-2", shop.vendor, received=None)
    return shop


def test_three_partial_invoices_against_partial_receipts(partial):
    partial.receive("40", po="PO-2")
    first = bill(partial, "30", po_number="PO-2", date="2026-01-01")
    second = bill(partial, "20", po_number="PO-2", date="2026-03-01")
    assert partial.fired(first) == set()  # later invoices do not count against earlier ones
    assert partial.fired(second) == {"P11"}
    partial.receive("60", po="PO-2")
    assert partial.fired(second) == set()
    third = bill(partial, "50", po_number="PO-2", date="2026-05-01")
    assert partial.fired(third) == set()  # exactly 100 billed, received and ordered
    fourth = bill(partial, "1", po_number="PO-2", date="2026-07-01")
    result = partial.check(fourth)
    assert [(f.rule, f.item, f.expected, f.actual) for f in result.findings] == [
        ("P11", "widget", 100, 101), ("P12", "widget", 100, 101)]


def test_p12_ordered_without_p11(shop):
    shop.receive("50")
    assert shop.fired(bill(shop, "101")) == {"P12"}


def test_lines_of_one_item_are_added(shop):
    two = shop.invoice([("widget", "60", "10.00")] * 2)
    assert shop.fired(two) == {"P11", "P12"}


@pytest.mark.parametrize("decision, rules", [
    ("reject", set()), ("approve", {"P11", "P12"}), ("escalate", {"P11", "P12"}),
])
def test_only_rejected_earlier_invoices_are_ignored(shop, decision, rules):
    shop.reject(bill(shop, "100", date="2025-01-01"), decision)
    assert shop.fired(bill(shop, "100")) == rules


def test_earlier_invoice_of_another_supplier_still_counts(shop):
    other = shop.add("vendors", name="Other")
    bill(shop, "100", vendor_id=other)
    assert shop.fired(bill(shop, "1")) == {"P11", "P12"}


def test_credit_note_frees_quantity(shop):
    bill(shop, "100", date="2025-01-01")
    note = bill(shop, "40", kind="credit_note", date="2025-02-01")
    assert shop.fired(note) == set()
    more = bill(shop, "40", date="2025-09-01")
    assert shop.fired(more) == {"P11", "P12"}  # a waiting credit note frees nothing
    shop.reject(note, "approve")
    assert shop.fired(more) == {"P11"}  # the order has room again, the warehouse does not


def test_p14_credit_note_below_zero(shop):
    bill(shop, "10", date="2025-01-01")
    assert shop.fired(bill(shop, "10", kind="credit_note", date="2025-03-01")) == set()
    result = shop.check(bill(shop, "1", kind="credit_note", date="2025-05-01"))
    assert [(f.rule, f.actual) for f in result.findings] == [("P14", -1)]
    assert result.outcome == "investigate"


def test_p14_aggregates_lines(shop):
    bill(shop, "10", date="2025-01-01")
    note = shop.invoice([("widget", "6", "10.00")] * 2, kind="credit_note")
    assert shop.fired(note) == {"P14"}


def test_p11_p12_p13_do_not_apply_to_a_credit_note(shop):
    bill(shop, "200", shipping="50", date="2025-01-01")
    note = bill(shop, "1", kind="credit_note", date="2025-03-01")
    assert shop.fired(note) == set()


def test_p13_shipping(shop):
    assert shop.fired(bill(shop, "1", shipping="12", date="2025-01-01")) == set()
    assert shop.fired(bill(shop, "1", shipping="8", date="2025-03-01")) == set()
    over = bill(shop, "1", shipping="0.01", date="2025-05-01")
    assert shop.fired(over) == {"P13"}
    note = bill(shop, "1", shipping="5", kind="credit_note", date="2025-07-01")
    more = bill(shop, "1", shipping="4", date="2025-09-01")
    assert shop.fired(more) == {"P13"}
    shop.reject(note, "approve")
    assert shop.fired(more) == set()


def test_p14_waiting_credit_notes_count_against_each_other(shop):
    bill(shop, "10", date="2025-01-01")
    assert shop.fired(bill(shop, "6", kind="credit_note", date="2025-03-01")) == set()
    assert shop.fired(bill(shop, "5", kind="credit_note", date="2025-05-01")) == {"P14"}


def test_p14_shipping_below_zero(shop):
    bill(shop, "10", shipping="5", date="2025-01-01")
    note = bill(shop, "1", shipping="6", kind="credit_note", date="2025-03-01")
    assert shop.fired(note) == {"P14"}


@pytest.mark.parametrize("po", ["po-1", "PO-1 "])
def test_order_number_spelling_does_not_hide_billing(shop, po):
    first = bill(shop, "100", po_number=po, date="2025-01-01")
    assert shop.fired(first) == set()
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == {"P11", "P12"}


def test_order_number_spelling_that_fits_two_orders_is_not_guessed(shop):
    shop.order("po-1", shop.vendor)
    assert shop.fired(bill(shop, "1", po_number="Po-1")) == {"P6"}
    assert shop.fired(bill(shop, "1", po_number="po-1", date="2026-06-01")) == {"P19"}


@pytest.mark.parametrize("po", [None, "PO-999", "PO 1", "PO-2"])  # the last is another supplier's
def test_p19_earlier_bill_without_a_valid_order(shop, po):
    shop.order("PO-2", shop.add("vendors", name="Other"))
    first = bill(shop, "100", po_number=po, date="2025-01-01")
    shop.reject(first, "approve")
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == {"P19"}


def test_p19_ignores_rejected_and_unrelated_bills(shop):
    shop.reject(bill(shop, "100", po_number=None, date="2025-01-01"))
    shop.invoice([("gadget", "1", "10.00")], po_number=None, date="2025-02-01")
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == set()


def test_item_spelling_does_not_hide_billing(shop):
    first = shop.invoice([("Widget ", "60", "10.00"), ("WIDGET", "40", "10.00")],
                         date="2025-01-01")
    assert shop.fired(first) == set()
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == {"P11", "P12"}


def test_item_spelling_that_fits_two_items_is_not_guessed(shop):
    shop.add("po_lines", po_number="PO-1", item="Widget", unit="each", qty="5",
             unit_price="10.00")
    first = shop.invoice([("WIDGET", "100", "10.00")], date="2025-01-01")
    assert shop.fired(first) == {"P8"}
    shop.reject(first, "approve")
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == {"P19"}


def test_p19_does_not_apply_to_or_count_credit_notes(shop):
    bill(shop, "10", date="2025-01-01")
    bill(shop, "1", po_number=None, kind="credit_note", date="2025-02-01")
    assert shop.fired(bill(shop, "10", date="2025-04-01")) == set()
    bill(shop, "1", po_number=None, date="2025-05-01")
    assert shop.fired(bill(shop, "5", kind="credit_note", date="2025-06-01")) == set()


def test_billing_on_an_order_with_a_similar_number_is_not_mixed_in(shop):
    shop.order("PO1", shop.vendor)
    bill(shop, "100", po_number="PO1", date="2025-01-01")
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == set()


@pytest.mark.parametrize("item", ["wid-get", "wid get", "w.idget"])
def test_punctuation_never_passes_but_is_remembered(shop, item):
    first = shop.invoice([(item, "100", "10.00")], date="2025-01-01")
    assert shop.fired(first) == {"P8"}
    shop.reject(first, "approve")
    assert shop.fired(bill(shop, "100", date="2025-06-01")) == {"P19"}
