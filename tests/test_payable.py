"""E6 in docs/POLICY.md: the reduced amount is worked out and capped by code."""

from decimal import Decimal

import pytest

from desk import rules


def short(shop, **over):
    """100 widgets billed at $10.00, 90 received."""
    shop.order("PO-9", shop.vendor, received="90")
    return shop.invoice([("widget", "100", "10.00")], po_number="PO-9", **over)


def pay(shop, invoice_id, *accepted):
    return rules.payable(shop.conn, invoice_id, accepted)


def test_short_delivery_pays_for_what_arrived(shop):
    assert pay(shop, short(shop, shipping="20"), ("widget", "90", "10.00")) == Decimal("920.00")


def test_tax_shrinks_with_the_subtotal(shop):
    assert pay(shop, short(shop, tax="80"), ("widget", "90", "10.00")) == Decimal("972.00")


def test_half_a_cent_rounds_up(shop):
    invoice_id = short(shop, tax="0.05")  # 900 + 0.045
    assert pay(shop, invoice_id, ("widget", "90", "10.00")) == Decimal("900.05")


def test_shipping_stops_at_the_agreed_amount(shop):
    assert pay(shop, short(shop, shipping="50"), ("widget", "90", "10.00")) == Decimal("920.00")


def test_shipping_already_billed_is_not_paid_again(shop):
    shop.order("PO-9", shop.vendor, received="90")
    shop.invoice([("widget", "10", "10.00")], po_number="PO-9", shipping="20")
    later = shop.invoice([("widget", "90", "10.00")], po_number="PO-9", shipping="20")
    assert pay(shop, later, ("widget", "80", "10.00")) == Decimal("800.00")


def test_a_lower_agreed_price_is_used(shop):
    invoice_id = shop.invoice([("widget", "100", "12.00")])
    assert pay(shop, invoice_id, ("widget", "100", "11.00")) == Decimal("1100.00")


def test_an_item_can_be_refused_with_zero(shop):
    invoice_id = shop.invoice([("widget", "10", "10.00"), ("gadget", "5", "4.00")])
    assert pay(shop, invoice_id, ("widget", "10", "10.00"), ("gadget", "0", "4.00")) == 100


def test_an_item_that_was_never_ordered_is_not_paid(shop):
    invoice_id = shop.invoice([("widget", "10", "10.00"), ("gadget", "5", "400.00")])
    with pytest.raises(ValueError, match="more than"):
        pay(shop, invoice_id, ("widget", "10", "10.00"), ("gadget", "5", "400.00"))


def test_more_than_ordered_is_not_paid_even_if_it_arrived(shop):
    shop.order("PO-9", shop.vendor, received="120")
    invoice_id = shop.invoice([("widget", "120", "10.00")], po_number="PO-9")
    with pytest.raises(ValueError, match="more than"):
        pay(shop, invoice_id, ("widget", "101", "10.00"))
    assert pay(shop, invoice_id, ("widget", "100", "10.00")) == Decimal("1000.00")


@pytest.mark.parametrize("second", ["widget", "Widget"])
def test_one_item_on_two_lines_goes_to_a_person(shop, second):
    # Two prices for one item leave no single price or quantity to cap against.
    invoice_id = shop.invoice([("widget", "90", "10.00"), (second, "10", "5.00")])
    with pytest.raises(ValueError, match="cannot"):
        pay(shop, invoice_id, ("widget", "100", "10.00"))


def test_shipping_alone_is_not_a_reduced_payment(shop):
    with pytest.raises(ValueError, match="nothing"):
        pay(shop, short(shop, shipping="20"), ("widget", "0", "10.00"))


def test_no_amount_for_a_credit_note_a_duplicate_or_another_suppliers_order(shop):
    claim = ("widget", "10", "10.00")
    shop.invoice(number="A-1")
    duplicate = shop.invoice(number="A-1")
    shop.order("PO-8", shop.add("vendors", name="Other", bank_account="ACC-2"))
    for invoice_id in (duplicate, shop.invoice(po_number="PO-8"),
                       shop.invoice(kind="credit_note")):
        with pytest.raises(ValueError, match="cannot"):
            pay(shop, invoice_id, claim)


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_no_amount_once_a_person_has_decided(shop, decision):
    invoice_id = shop.invoice()
    shop.reject(invoice_id, decision)
    with pytest.raises(ValueError, match="cannot"):
        pay(shop, invoice_id, ("widget", "10", "10.00"))


@pytest.mark.parametrize("accepted, message", [
    ([("widget", "91", "10.00")], "more than"),  # only 90 arrived
    ([("widget", "90", "10.01")], "price"),
    ([], "every item"),
    ([("gadget", "1", "1.00")], "every item"),
    ([("widget", "45", "10.00"), ("widget", "45", "10.00")], "twice"),
])
def test_bad_claims_are_refused(shop, accepted, message):
    with pytest.raises(ValueError, match=message):
        pay(shop, short(shop), *accepted)


def test_an_earlier_bill_uses_up_what_was_received(shop):
    shop.order("PO-9", shop.vendor, received="90")
    shop.invoice([("widget", "50", "10.00")], po_number="PO-9")
    later = shop.invoice([("widget", "50", "10.00")], po_number="PO-9")
    with pytest.raises(ValueError, match="more than"):
        pay(shop, later, ("widget", "41", "10.00"))
    assert pay(shop, later, ("widget", "40", "10.00")) == Decimal("400.00")


@pytest.mark.parametrize("over", [{"po_number": None}, {"bank_account": "ACC-X"}])
def test_no_amount_without_a_valid_order_or_when_a_person_must_decide(shop, over):
    with pytest.raises(ValueError, match="cannot"):
        pay(shop, shop.invoice(**over), ("widget", "10", "10.00"))


def test_line_rounding_never_lifts_the_amount_above_the_invoice(shop):
    names = [f"part {n}" for n in range(61)]
    shop.add("purchase_orders", number="PO-9", vendor_id=shop.vendor, shipping="0")
    for name in names:
        shop.add("po_lines", po_number="PO-9", item=name, unit="each", qty="1",
                 unit_price="1.0099")
        shop.receive("1", po="PO-9", item=name)
    invoice_id = shop.invoice([(name, "1", "1.0099", "each", "1.00") for name in names],
                              po_number="PO-9")
    assert shop.check(invoice_id).outcome == "matched"
    assert pay(shop, invoice_id, *((name, "1", "1.0099") for name in names)) == Decimal("61.00")


def test_a_sliver_of_goods_does_not_release_the_shipping(shop):
    with pytest.raises(ValueError, match="nothing"):
        pay(shop, short(shop, shipping="20"), ("widget", "0.000001", "10.00"))


def test_an_invoice_with_a_zero_subtotal_is_refused(shop):
    invoice_id = shop.invoice([("widget", "1", "0.01")], subtotal="0", total="0")
    with pytest.raises(ValueError, match="nothing"):
        pay(shop, invoice_id, ("widget", "1", "0.01"))
