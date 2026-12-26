"""Matching rules P1 to P15, P18 and P19 of docs/POLICY.md. Read-only."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from desk.db import amount, normal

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

    order = _find_order(conn, invoice["po_number"])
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


def _tidy(text):
    return " ".join(text.split()).casefold()


def _match(rows, key, text):
    """The row with this exact text, or the only one that differs just in case or extra spaces.

    Stricter than normal(), which is for suspecting duplicates: 5.5mm must never pass as 55mm.
    """
    alike = [row for row in rows if text is not None and _tidy(row[key]) == _tidy(text)]
    exact = [row for row in alike if row[key] == text]
    if exact:
        return exact[0]
    return alike[0] if len(alike) == 1 else None


def _find_order(conn, number):
    return _match(conn.execute(
        "SELECT * FROM purchase_orders WHERE normal(number) = normal(?)", (number,)),
        "number", number)


def _find_line(conn, order, item):
    return _match(conn.execute(
        "SELECT * FROM po_lines WHERE po_number = ?", (order["number"],)), "item", item)


def _duplicates(conn, invoice, fail):
    earlier = conn.execute(
        "SELECT * FROM invoices WHERE vendor_id = ? AND kind = ? AND id < ? ORDER BY id",
        (invoice["vendor_id"], invoice["kind"], invoice["id"]),
    )
    total = amount(invoice["total"])
    for other in earlier:
        same_number = normal(other["number"]) == normal(invoice["number"])
        same_total = amount(other["total"]) == total
        if same_number and same_total:
            fail("P2", None, other["id"], f"exact duplicate of invoice id {other['id']}")
            continue
        same_order = (invoice["po_number"] is not None
                      and normal(other["po_number"]) == normal(invoice["po_number"]))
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

    ordered = {}  # item as the order spells it -> order line
    effects = {}  # item -> [price effect, value at order price], so splitting lines gains nothing
    for line in lines:
        on_order = _find_line(conn, order, line["item"])
        if on_order is None:
            fail("P8", None, line["item"], "item is not on the order", line["item"])
            continue
        item = on_order["item"]
        ordered[item] = on_order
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
    billed, shipping = {}, Decimal(0)
    for other in conn.execute("""
            SELECT b.* FROM invoices b LEFT JOIN decisions d ON d.invoice_id = b.id
            WHERE normal(b.po_number) = normal(?) AND b.id <= ?
            AND (b.id = ? OR d.decision IS NOT 'reject')
            AND (b.kind = 'invoice' OR ? = 'credit_note' OR d.decision = 'approve')
            """, (order["number"], invoice["id"], invoice["id"], invoice["kind"])).fetchall():
        theirs = _find_order(conn, other["po_number"])
        if theirs is None or theirs["number"] != order["number"]:
            continue  # P19 reports the ones that fit no order
        sign = -1 if other["kind"] == "credit_note" else 1
        shipping += sign * amount(other["shipping"])
        for row in conn.execute("SELECT item, qty FROM invoice_lines WHERE invoice_id = ?",
                                (other["id"],)):
            on_order = _find_line(conn, order, row["item"])
            if on_order is not None:  # P19 reports the ones that fit no order line
                item = on_order["item"]
                billed[item] = billed.get(item, Decimal(0)) + sign * amount(row["qty"])

    if invoice["kind"] == "credit_note":
        for item in ordered:
            if billed[item] < 0:
                fail("P14", Decimal(0), billed[item], "credit exceeds quantity billed", item)
        if shipping < 0:
            fail("P14", Decimal(0), shipping, "credit exceeds shipping billed")
        return

    # Earlier bills for these items that fit no order line: possible double billing.
    items = {normal(line["item"]) for line in lines}
    for other in conn.execute("""
            SELECT DISTINCT b.id, b.po_number, l.item FROM invoices b
            JOIN invoice_lines l ON l.invoice_id = b.id
            LEFT JOIN decisions d ON d.invoice_id = b.id
            WHERE b.vendor_id = ? AND b.kind = 'invoice' AND b.id < ?
            AND d.decision IS NOT 'reject'
            """, (invoice["vendor_id"], invoice["id"])).fetchall():
        if normal(other["item"]) in items:
            theirs = _find_order(conn, other["po_number"])
            if (theirs is None or theirs["vendor_id"] != invoice["vendor_id"]
                    or _find_line(conn, theirs, other["item"]) is None):
                fail("P19", None, other["id"],
                     f"invoice id {other['id']} billed this item but fits no order line",
                     other["item"])

    for item in ordered:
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
