"""Matching rules P1 to P15 and P18 of docs/POLICY.md. Read-only."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from desk.db import amount

CENT = Decimal("0.01")
MAX_TAX = Decimal("0.15")
ESCALATE = {"P1", "P4", "P5", "P9", "P18"}


@dataclass
class Finding:
    rule: str
    item: str | None
    expected: object
    actual: object
    message: str


@dataclass
class Result:
    outcome: str
    findings: list[Finding]
    notes: list[str]


def check(conn, invoice_id):
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        raise LookupError(f"no invoice {invoice_id}")
    lines = conn.execute(
        "SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY id", (invoice_id,)
    ).fetchall()
    findings = []

    def fail(rule, expected, actual, message, item=None):
        findings.append(Finding(rule, item, expected, actual, message))

    _header(conn, invoice, fail)
    _duplicates(conn, invoice, fail)
    _arithmetic(invoice, lines, fail)

    order = conn.execute(
        "SELECT * FROM purchase_orders WHERE number = ?", (invoice["po_number"],)
    ).fetchone()
    if order is None:
        fail("P6", "an existing order number", invoice["po_number"], "order missing or unknown")
    else:
        _order(conn, invoice, lines, order, fail)

    rules = {f.rule for f in findings}
    if rules & ESCALATE:
        outcome = "escalate"
    elif "P2" in rules:
        outcome = "reject_duplicate"
    else:
        outcome = "investigate" if rules else "matched"
    return Result(outcome, findings, _notes(invoice))


def _header(conn, invoice, fail):
    on_file = conn.execute(
        "SELECT bank_account FROM vendors WHERE id = ?", (invoice["vendor_id"],)
    ).fetchone()[0]
    if invoice["bank_account"] is not None and invoice["bank_account"] != on_file:
        fail("P1", on_file, invoice["bank_account"], "bank details differ from those on file")
    if invoice["currency"] != "USD":
        fail("P5", "USD", invoice["currency"], "currency is not USD")


def _number(text):
    return re.sub(r"[\W_]+", "", text).casefold()


def _duplicates(conn, invoice, fail):
    earlier = conn.execute(
        "SELECT * FROM invoices WHERE vendor_id = ? AND kind = ? AND id < ? ORDER BY id",
        (invoice["vendor_id"], invoice["kind"], invoice["id"]),
    )
    total = amount(invoice["total"])
    for other in earlier:
        same_number = _number(other["number"]) == _number(invoice["number"])
        same_total = amount(other["total"]) == total
        if same_number and same_total:
            fail("P2", None, other["id"], f"exact duplicate of invoice id {other['id']}")
            continue
        same_order = (invoice["po_number"] is not None
                      and other["po_number"] == invoice["po_number"])
        days = date.fromisoformat(invoice["date"]) - date.fromisoformat(other["date"])
        if same_number or (same_order and same_total and abs(days.days) <= 30):
            fail("P3", None, other["id"], f"near duplicate of invoice id {other['id']}")


def _arithmetic(invoice, lines, fail):
    if not lines:
        fail("P4", "at least one line", 0, "invoice has no lines")
    for line in lines:
        product = amount(line["qty"]) * amount(line["unit_price"])
        if abs(product - amount(line["amount"])) > CENT:
            fail("P4", product, amount(line["amount"]), "line amount is wrong", line["item"])
    tolerance = CENT * max(len(lines), 1)
    subtotal, total = amount(invoice["subtotal"]), amount(invoice["total"])
    line_sum = sum((amount(line["amount"]) for line in lines), Decimal(0))
    if abs(line_sum - subtotal) > tolerance:
        fail("P4", line_sum, subtotal, "lines do not add up to the subtotal")
    parts = subtotal + amount(invoice["tax"]) + amount(invoice["shipping"])
    if abs(parts - total) > tolerance:
        fail("P4", parts, total, "subtotal, tax and shipping do not add up to the total")
    tax_limit = (subtotal + amount(invoice["shipping"])) * MAX_TAX
    if amount(invoice["tax"]) > tax_limit:
        fail("P18", tax_limit, amount(invoice["tax"]), "tax is implausibly high")


def _order(conn, invoice, lines, order, fail):
    """P7 to P14: everything that needs the purchase order."""
    if order["vendor_id"] != invoice["vendor_id"]:
        fail("P7", invoice["vendor_id"], order["vendor_id"], "order belongs to another supplier")
        return  # the other supplier's prices and quantities must not leak into this case

    ordered = {row["item"]: row for row in conn.execute(
        "SELECT * FROM po_lines WHERE po_number = ?", (order["number"],))}
    effects = {}  # item -> [price effect, value at order price], so splitting lines gains nothing
    for line in lines:
        item = line["item"]
        if item not in ordered:
            fail("P8", None, item, "item is not on the order", item)
            continue
        if line["unit"] != ordered[item]["unit"]:
            fail("P9", ordered[item]["unit"], line["unit"], "unit differs from the order", item)
        qty, price = amount(line["qty"]), amount(line["unit_price"])
        order_price = amount(ordered[item]["unit_price"])
        total = effects.setdefault(item, [Decimal(0), Decimal(0), order_price, price])
        total[0] += abs(price - order_price) * qty
        total[1] += order_price * qty
        if price != order_price:
            total[3] = price
    for item, (effect, value, order_price, price) in effects.items():
        if effect > 10 or effect > value * CENT:
            fail("P10", order_price, price, "unit price differs from the order", item)

    # Billed so far: this document and earlier ones on the order that were not rejected.
    # A waiting credit note counts only against another credit note, never to free up room.
    billed_invoices = """
        SELECT b.id FROM invoices b LEFT JOIN decisions d ON d.invoice_id = b.id
        WHERE b.po_number = ? AND b.id <= ?
        AND (b.id = ? OR d.decision IS NOT 'reject')
        AND (b.kind = 'invoice' OR ? = 'credit_note' OR d.decision = 'approve')
    """
    params = (order["number"], invoice["id"], invoice["id"], invoice["kind"])
    billed = {}
    for row in conn.execute(
        f"SELECT l.item, l.qty, i.kind FROM invoice_lines l JOIN invoices i ON i.id = l.invoice_id"
        f" WHERE i.id IN ({billed_invoices})", params):
        sign = -1 if row["kind"] == "credit_note" else 1
        billed[row["item"]] = billed.get(row["item"], Decimal(0)) + sign * amount(row["qty"])
    shipping = sum(
        (-amount(row["shipping"]) if row["kind"] == "credit_note" else amount(row["shipping"])
         for row in conn.execute(
             f"SELECT shipping, kind FROM invoices WHERE id IN ({billed_invoices})", params)),
        Decimal(0))
    items = dict.fromkeys(line["item"] for line in lines)

    if invoice["kind"] == "credit_note":
        for item in items:
            if billed[item] < 0:
                fail("P14", Decimal(0), billed[item], "credit exceeds quantity billed", item)
        if shipping < 0:
            fail("P14", Decimal(0), shipping, "credit exceeds shipping billed")
        return

    for item in items:
        if item not in ordered:
            continue  # already reported by P8
        received = sum((amount(row["qty"]) for row in conn.execute(
            "SELECT qty FROM receipts WHERE po_number = ? AND item = ?",
            (order["number"], item))), Decimal(0))
        if billed[item] > received:
            fail("P11", received, billed[item], "billed more than received", item)
        if billed[item] > amount(ordered[item]["qty"]):
            fail("P12", amount(ordered[item]["qty"]), billed[item], "billed more than ordered",
                 item)

    if shipping > amount(order["shipping"]):
        fail("P13", amount(order["shipping"]), shipping, "shipping billed exceeds the order")


def _notes(invoice):
    """P15: the discount is a payment term, never a mismatch."""
    if invoice["discount_percent"] is None:
        return []
    total = amount(invoice["total"])
    discount = (total * amount(invoice["discount_percent"]) / 100).quantize(CENT, ROUND_HALF_UP)
    deadline = date.fromisoformat(invoice["date"]) + timedelta(days=invoice["discount_days"])
    return [f"P15: early-payment discount, {total - discount:.2f} if paid by {deadline}"]
