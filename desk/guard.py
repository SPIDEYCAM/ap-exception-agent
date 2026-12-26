"""Code checks on what the model recommends. Anything that fails goes to a person instead."""

import re
import sqlite3
from decimal import Decimal

from desk import db, rules

WAITING = {"hold", "ask_supplier", "escalate"}
PAYING = {"approve", "pay_reduced"}
ASK = {"buyer", "supplier", "warehouse"}
AGREES = {"contract", "internal_email"}  # E1, E4
CONFIRMS = {"warehouse_note", "internal_email"}  # E2
# Paying the whole bill can be right only for these. The rest mean too much was billed.
WHOLE = {"P3", "P6", "P7", "P10", "P19"}


def find_quote(text, shown):
    """The quote exactly as the file has it. Only spaces and line breaks may differ."""
    words = text.split()
    if len(words) < 4:
        return None
    found = re.search(r"\s+".join(map(re.escape, words)), shown)
    return found and found[0]


def amount(conn, invoice_id, action, accepted):
    """What the recommendation would pay, worked out by code. None if it pays nothing."""
    total = db.amount(conn.execute("SELECT total FROM invoices WHERE id = ?",
                                   (invoice_id,)).fetchone()[0])
    if action == "approve":
        return total
    if action != "pay_reduced":
        return None
    reduced = rules.payable(conn, invoice_id, accepted)
    if reduced >= total:
        raise ValueError("that is not less than the bill")
    return reduced


def _prices(text):
    return {Decimal(x.replace(",", "")) for x in re.findall(r"\$(\d[\d,]*(?:\.\d+)?)", text)}


def _allows(item, billed, quotes):
    """A quote states the billed price, or a higher one in a sentence about this item."""
    names = {word for word in re.findall(r"[^\W\d_]{4,}", db.tidy(item))}
    for sentence in (s for quote in quotes for s in re.split(r"\n|(?<=\.)\s", quote)):
        about = names & set(re.findall(r"[^\W\d_]{4,}", db.tidy(sentence)))
        if any(price == billed or (price > billed and about) for price in _prices(sentence)):
            return True
    return False


def _on_order(conn, invoice_id, order):
    """The checks' result if the invoice had named this order. Works on a copy."""
    copy = sqlite3.connect(":memory:")
    try:
        conn.backup(copy)
        copy.row_factory = sqlite3.Row
        copy.execute("UPDATE invoices SET po_number = ?, po_key = ? WHERE id = ?",
                     (order, db.normal(order), invoice_id))
        return rules.check(copy, invoice_id)
    finally:
        copy.close()


def problems(conn, invoice_id, answer, files):
    """Why this recommendation may not be shown as one. Empty if it may.

    `answer` has action, missing, quotes [(document id, exact text)], order and accepted.
    `files` is {document id: row} for this supplier.
    """
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    result = rules.check(conn, invoice_id)
    fired = {f.rule for f in result.findings}
    action, order = answer["action"], answer["order"]
    if result.outcome == "escalate" and action != "escalate":
        yield "only a person may settle this kind of problem"
    if result.outcome == "reject_duplicate" and action not in ("reject_duplicate", "escalate"):
        yield "this is an exact duplicate"
    if action == "reject_duplicate" and not fired & {"P2", "P3"}:
        yield "no similar invoice was found, so it cannot be a duplicate"
    if action in WAITING and answer["missing"] not in ASK:
        yield "say who must be asked: buyer, supplier or warehouse"
    if action not in PAYING:
        return

    quotes = [(files[document], text) for document, text in answer["quotes"]]
    agreed = [text for row, text in quotes
              if row["channel"] in AGREES and row["date"] <= invoice["date"]]
    if action == "approve" and fired - WHOLE:
        yield "the whole bill cannot be approved: more was billed than ordered or delivered"
    if "P11" in fired and not any(row["channel"] in CONFIRMS for row, _ in quotes):
        yield "a short delivery needs a quote from our warehouse or our own staff"
    if fired & {"P6", "P7"}:
        # E4 has no date limit: our buyer usually names the order after the invoice arrives.
        named = [text for row, text in quotes if row["channel"] in AGREES]
        real = order and rules.find_order(conn, order)
        if not real or real["vendor_id"] != invoice["vendor_id"]:
            yield "name the real order, as our records spell it"
        elif not any(re.search(rf"(?<!\w){re.escape(real['number'])}(?!\w)", x) for x in named):
            yield "the order needs a quote from our own staff or contract that names it"
        elif _on_order(conn, invoice_id, real["number"]).outcome != "matched":
            yield "the invoice does not match that order either"
    accepted = {db.tidy(item): db.amount(price) for item, _, price in answer["accepted"]}
    prices = set().union(*map(_prices, agreed))
    for item in sorted({f.item for f in result.findings if f.rule == "P10"}):
        billed = [db.amount(line["unit_price"]) for line in rules._lines(conn, invoice_id)
                  if db.tidy(line["item"]) == db.tidy(item)]
        if action == "approve" and not _allows(item, max(billed), agreed):
            yield (f"{item}: the billed price needs a quote that states it, from a contract or "
                   "our own staff, dated by the invoice date")
        if action == "pay_reduced" and accepted.get(db.tidy(item)) not in prices:
            yield (f"{item}: the price to pay needs a quote that states it, from a contract or "
                   "our own staff, dated by the invoice date")
