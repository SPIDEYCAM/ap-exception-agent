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
