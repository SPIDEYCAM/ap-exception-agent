"""Matching rules P1 to P15 and P18 to P20, and E6, of docs/POLICY.md. Read-only."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from desk import country
from desk.db import amount, normal, tidy

CENT = Decimal("0.01")
ESCALATE = {"P1", "P4", "P5", "P9", "P18", "P20"}


@dataclass
class Finding:
    rule: str
    item: str | None
    expected: object
    actual: object
    message: str


@dataclass
class Count:
    """Quantities the checks used for one order line, including this invoice."""
    billed: Decimal
    credited: Decimal
    received: Decimal
    recorded: bool  # whether there is any delivery record, even of 0


@dataclass
class Result:
    invoice_id: int  # so a result can never be mistaken for another invoice's
    outcome: str
    findings: list[Finding]
    notes: list[str]
    counts: dict[str, Count]  # by item as the order spells it, for screens to show


def check(conn, invoice_id):
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        raise LookupError(f"no invoice {invoice_id}")
    lines = _lines(conn, invoice_id)
    findings, counts, place = [], {}, country.of(conn)

    def fail(rule, expected, actual, message, item=None):
        findings.append(Finding(rule, item, expected, actual, message))

    _header(conn, invoice, place, fail)
    others = _others(conn, invoice)
    _duplicates(invoice, others, fail)
    _arithmetic(invoice, lines, place, fail)

    order = find_order(conn, invoice["po_number"])
    if order is None:
        fail("P6", "an existing order number", invoice["po_number"], "order missing or unknown")
    else:
        _order(conn, invoice, lines, order, others, place, fail, counts)

    rules = {f.rule for f in findings}
    if rules & ESCALATE:
        outcome = "escalate"
    elif "P2" in rules:
        outcome = "reject_duplicate"
    else:
        outcome = "investigate" if rules else "matched"
    return Result(invoice_id, outcome, findings, _notes(invoice), counts)


def twin(conn, invoice_id, result):
    """E5 for two similar bills: "approve", "reject_duplicate", or None if records cannot tell.

    Records settle it only if those two are all the order has, and neither was rejected. Otherwise
    nothing here shows which bill the delivery belongs to.
    """
    fired = {f.rule for f in result.findings}
    twins = [f.actual for f in result.findings if f.rule == "P3"]
    invoice = conn.execute("SELECT po_key, po_number FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    order = find_order(conn, invoice["po_number"])
    on_order = conn.execute("""
        SELECT i.id, coalesce(d.decision = 'reject', 0) AS rejected FROM invoices i
        LEFT JOIN decisions d ON d.invoice_id = i.id AND d.decision <> 'escalate'
        WHERE i.id <> ? AND (i.po_key = ? OR d.order_number = ?) ORDER BY i.id""",
        (invoice_id, invoice["po_key"], order and order["number"])).fetchall()
    if (result.outcome != "investigate" or len(twins) != 1 or fired & {"P6", "P7", "P8"}
            or [tuple(row) for row in on_order] != [(twins[0], 0)]):
        return None
    if fired == {"P3"}:
        return "approve"  # separate deliveries cover both
    billed = {}
    for line in _lines(conn, invoice_id):
        billed[tidy(line["item"])] = billed.get(tidy(line["item"]), 0) + amount(line["qty"])
    # Items of which something was delivered, and earlier bills already claimed all of it.
    used_up = {tidy(f.item) for f in result.findings if f.rule == "P11"
               and 0 < f.expected <= f.actual - billed[tidy(f.item)]}
    return "reject_duplicate" if used_up == billed.keys() else None  # one delivery, two bills


def payable(conn, invoice_id, accepted):
    """E6: what to pay when only part of an invoice is accepted.

    `accepted` is (item, quantity, unit price) for every item on the invoice, 0 to refuse one.
    Refuses to pay for more than was billed, received or ordered, or above the billed price.
    """
    result = check(conn, invoice_id)
    fired = {f.rule for f in result.findings}
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    decided = conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND decision <> 'escalate'",
                           (invoice_id,)).fetchone()
    lines = _lines(conn, invoice_id)
    billed = {tidy(line["item"]): amount(line["qty"]) for line in lines}
    prices = {tidy(line["item"]): amount(line["unit_price"]) for line in lines}
    # shortcut: one item on two lines goes to a person, until real invoices show it is common.
    if (result.outcome in ("escalate", "reject_duplicate") or fired & {"P6", "P7"} or decided
            or invoice["kind"] != "invoice" or len(billed) != len(lines)):
        raise ValueError("cannot work out an amount, a person must settle this invoice")

    limits = dict(billed)  # item -> quantity that may be paid
    shipping = amount(invoice["shipping"])
    for finding in result.findings:
        if finding.rule == "P8":
            limits[tidy(finding.item)] = Decimal(0)
        elif finding.rule in ("P11", "P12"):
            item = tidy(finding.item)
            limits[item] = min(limits[item], billed[item] - (finding.actual - finding.expected))
        elif finding.rule == "P13":
            shipping = max(Decimal(0), shipping - (finding.actual - finding.expected))

    claims = [(tidy(item), amount(qty), amount(price)) for item, qty, price in accepted]
    if len({item for item, _, _ in claims}) != len(claims):
        raise ValueError("an item is listed twice")
    if {item for item, _, _ in claims} != limits.keys():
        raise ValueError("list every item on the invoice, and no others")
    subtotal = Decimal(0)
    for item, qty, price in claims:
        if qty > max(limits[item], Decimal(0)):
            raise ValueError(f"{item}: more than was billed, received or ordered")
        if price > prices[item]:
            raise ValueError(f"{item}: price is above the billed price")
        subtotal += qty * price
    if not subtotal.quantize(CENT, ROUND_HALF_UP) or not amount(invoice["subtotal"]):
        raise ValueError("nothing is accepted, so there is no reduced amount to pay")
    tax = amount(invoice["tax"]) * subtotal / amount(invoice["subtotal"])
    # P4 forgives small rounding on each line, which can add up to more than the bill.
    return min((subtotal + shipping + tax).quantize(CENT, ROUND_HALF_UP), amount(invoice["total"]))


def _header(conn, invoice, place, fail):
    on_file = conn.execute(
        "SELECT bank_account FROM vendors WHERE id = ?", (invoice["vendor_id"],)
    ).fetchone()[0]
    if invoice["bank_account"] is not None and invoice["bank_account"] != on_file:
        fail("P1", on_file, invoice["bank_account"],
             "no bank details on file to compare with" if on_file is None else "bank details differ from those on file")
    if invoice["currency"] != place.currency:
        fail("P5", place.currency, invoice["currency"], f"currency is not {place.currency}")


def _match(rows, key, text):
    """The row with this exact text, or the only one that differs just in case or extra spaces."""
    alike = [row for row in rows if text is not None and tidy(row[key]) == tidy(text)]
    exact = [row for row in alike if row[key] == text]
    if exact:
        return exact[0]
    return alike[0] if len(alike) == 1 else None


def find_order(conn, number):
    return _match(conn.execute(
        "SELECT * FROM purchase_orders WHERE number_key = ?", (normal(number),)),
        "number", number)


def _find_line(conn, order, item):
    return _match(conn.execute(
        "SELECT * FROM po_lines WHERE po_number = ?", (order["number"],)), "item", item)


def _lines(conn, invoice_id):
    return conn.execute(
        "SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY id", (invoice_id,)).fetchall()


def _others(conn, invoice):
    """Every other document that can affect this one: earlier ones, and later ones once approved.

    The only place that decides this. `final` is approve, reject or None while waiting.
    A supplier can have tens of thousands of documents, so the last condition keeps only those
    that share a number or order, or that do not fit an order exactly (candidates for P19).
    `real_order` is the order on the document, or the one a person confirmed when approving it.
    """
    return conn.execute("""
        SELECT b.*, d.decision AS final, coalesce(d.order_number, b.po_number) AS real_order FROM invoices b
        LEFT JOIN decisions d ON d.invoice_id = b.id AND d.decision <> 'escalate'
        WHERE b.id <> ? AND (b.id < ? OR d.decision = 'approve')
        AND (b.po_key = ? OR b.vendor_id = ? AND (b.number_key = ? OR d.order_number IS NOT NULL
            OR NOT EXISTS (SELECT 1 FROM purchase_orders o
                WHERE o.number = b.po_number AND o.vendor_id = b.vendor_id)
            OR EXISTS (SELECT 1 FROM invoice_lines l WHERE l.invoice_id = b.id
                AND NOT EXISTS (SELECT 1 FROM po_lines p
                    WHERE p.po_number = b.po_number AND p.item = l.item))))
        ORDER BY b.id
        """, (invoice["id"], invoice["id"], invoice["po_key"], invoice["vendor_id"],
              invoice["number_key"])).fetchall()


def _duplicates(invoice, others, fail):
    total = amount(invoice["total"])
    for other in others:
        if other["vendor_id"] != invoice["vendor_id"] or other["kind"] != invoice["kind"]:
            continue
        same_total = amount(other["total"]) == total
        if same_total and tidy(other["number"]) == tidy(invoice["number"]):
            fail("P2", None, other["id"], f"exact duplicate of invoice id {other['id']}")
            continue
        same_number = normal(other["number"]) == normal(invoice["number"])
        if same_total and same_number:
            fail("P20", None, other["id"],
                 f"same total and nearly the same number as invoice id {other['id']}")
            continue
        same_order = (invoice["po_number"] is not None
                      and normal(other["real_order"]) == normal(invoice["po_number"]))
        days = date.fromisoformat(invoice["date"]) - date.fromisoformat(other["date"])
        if same_number or (same_order and same_total and abs(days.days) <= 30):
            fail("P3", None, other["id"], f"near duplicate of invoice id {other['id']}")


def _arithmetic(invoice, lines, place, fail):
    if not lines:
        fail("P4", "at least one line", 0, "invoice has no lines")
    exact = Decimal(0)
    for line in lines:
        product = amount(line["qty"]) * amount(line["unit_price"])
        exact += product
        if abs(product - amount(line["amount"])) > CENT:
            fail("P4", product, amount(line["amount"]), "line amount is wrong", line["item"])
    charged = sum(1 for line in lines if amount(line["amount"]))
    tolerance = min(CENT * max(charged, 1), Decimal(1))
    subtotal, total = amount(invoice["subtotal"]), amount(invoice["total"])
    line_sum = sum((amount(line["amount"]) for line in lines), Decimal(0))
    if abs(line_sum - subtotal) > tolerance or abs(exact - subtotal) > tolerance:
        fail("P4", exact, subtotal, "lines do not add up to the subtotal")
    parts = subtotal + amount(invoice["tax"]) + amount(invoice["shipping"])
    if abs(parts - total) > place.rounding:
        fail("P4", parts, total, "subtotal, tax and shipping do not add up to the total")
    tax_limit = (subtotal + amount(invoice["shipping"])) * place.tax_cap
    if amount(invoice["tax"]) > tax_limit:
        fail("P18", tax_limit, amount(invoice["tax"]), "tax is implausibly high")


def _order(conn, invoice, lines, order, others, place, fail, counts):
    """P7 to P14 and P19: everything that needs the purchase order."""
    if order["vendor_id"] != invoice["vendor_id"]:
        fail("P7", invoice["vendor_id"], order["vendor_id"], "order belongs to another supplier")
        return  # the other supplier's prices and quantities must not leak into this case

    ordered = {}  # item as the order spells it -> order line
    for line in lines:
        on_order = _find_line(conn, order, line["item"])
        if on_order is None:
            fail("P8", None, line["item"], "item is not on the order", line["item"])
            continue
        ordered[on_order["item"]] = on_order
        if line["unit"] != on_order["unit"]:
            fail("P9", on_order["unit"], line["unit"], "unit differs from the order",
                 on_order["item"])

    is_credit = invoice["kind"] == "credit_note"
    items = {normal(line["item"]) for line in lines}
    bills = dict.fromkeys(ordered, Decimal(0))  # quantity on invoices
    credits = dict.fromkeys(ordered, Decimal(0))  # quantity on credit notes
    effects = dict.fromkeys(ordered, Decimal(0))  # price differences on invoices, in money
    shipping = Decimal(0)

    for other in others:
        if other["final"] == "reject":
            continue
        theirs = find_order(conn, other["real_order"])
        ours = other["vendor_id"] == invoice["vendor_id"]
        valid = theirs is not None and theirs["vendor_id"] == other["vendor_id"]
        rows = _lines(conn, other["id"])

        # Our earlier bills that fit no order line may be for the same goods or shipping.
        if ours and not is_credit and other["kind"] == "invoice":
            lost = {row["item"] for row in rows if normal(row["item"]) in items
                    and not (valid and _find_line(conn, theirs, row["item"]))}
            for item in sorted(lost):
                fail("P19", None, other["id"],
                     f"invoice id {other['id']} billed this item but fits no order line", item)
            if not valid and amount(other["shipping"]) and amount(invoice["shipping"]):
                fail("P19", None, other["id"],
                     f"invoice id {other['id']} billed shipping without a valid order")

        if theirs is None or theirs["number"] != order["number"]:
            continue
        if other["kind"] == "credit_note":
            # A waiting credit note counts only against another credit note.
            if not ours or not (is_credit or other["final"] == "approve"):
                continue
            shipping -= amount(other["shipping"])
        elif is_credit and not ours:
            continue  # another supplier's bill gives this one nothing to credit
        else:
            shipping += amount(other["shipping"])
        for row in rows:
            on_order = _find_line(conn, order, row["item"])
            if on_order is None or on_order["item"] not in ordered:
                continue
            _add(row, on_order, other["kind"], ours, bills, credits, effects)

    own = {item: [Decimal(0), Decimal(0)] for item in ordered}
    for line in lines:
        on_order = _find_line(conn, order, line["item"])
        if on_order is not None:
            _add(line, on_order, invoice["kind"], True, bills, credits, effects)
            effect, value = _price_effect(line, on_order)
            own[on_order["item"]][0] += effect
            own[on_order["item"]][1] += value
    shipping += amount(invoice["shipping"]) * (-1 if is_credit else 1)

    for item, on_order in ordered.items():
        effect, value = own[item]
        # The order-wide sum stops a supplier splitting an overcharge across invoices.
        limit = min(place.slack, value * CENT)
        if effect > limit:
            fail("P10", limit, effect,
                 f"price difference from the order, in {place.unit}, is over the limit", item)
        elif effect and not is_credit and effects[item] > place.slack:
            fail("P10", place.slack, effects[item],
                 "price differences on all invoices for the order are over the limit", item)

        net = bills[item] - credits[item]
        receipts = conn.execute("SELECT qty FROM receipts WHERE po_number = ? AND item = ?",
                                (order["number"], item)).fetchall()
        received = sum((amount(row["qty"]) for row in receipts), Decimal(0))
        counts[item] = Count(bills[item], credits[item], received, bool(receipts))
        if is_credit:
            if net < 0:
                fail("P14", Decimal(0), net, "credit exceeds quantity billed", item)
            continue
        # Credits are left out: returned goods were received once, so only a delivery makes room.
        if bills[item] > received:
            fail("P11", received, bills[item], "billed more than received", item)
        if net > amount(on_order["qty"]):
            fail("P12", amount(on_order["qty"]), net, "billed more than ordered", item)

    if is_credit and shipping < 0:
        fail("P14", Decimal(0), shipping, "credit exceeds shipping billed")
    if not is_credit and shipping > amount(order["shipping"]):
        fail("P13", amount(order["shipping"]), shipping, "shipping billed exceeds the order")


def _price_effect(line, on_order):
    qty, order_price = amount(line["qty"]), amount(on_order["unit_price"])
    return abs(amount(line["unit_price"]) - order_price) * qty, order_price * qty


def _add(line, on_order, kind, ours, bills, credits, effects):
    item = on_order["item"]
    if kind == "credit_note":
        credits[item] += amount(line["qty"])
        return
    bills[item] += amount(line["qty"])
    if ours:
        effects[item] += _price_effect(line, on_order)[0]


def _notes(invoice):
    """P15: the discount is a payment term, never a mismatch."""
    if invoice["discount_percent"] is None:
        return []
    total = amount(invoice["total"])
    discount = (total * amount(invoice["discount_percent"]) / 100).quantize(CENT, ROUND_HALF_UP)
    deadline = date.fromisoformat(invoice["date"]) + timedelta(days=invoice["discount_days"])
    return [f"P15: early-payment discount, {total - discount:.2f} if paid by {deadline}"]
