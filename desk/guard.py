"""Code checks on what the model recommends. Anything that fails goes to a person instead."""

import re
import sqlite3
from datetime import date, timedelta
from decimal import Decimal

from desk import db, rules

WAITING = {"hold", "ask_supplier", "escalate"}
PAYING = {"approve", "pay_reduced"}
CENT = Decimal("0.01")
ASK = {"buyer", "supplier", "warehouse"}
AGREES = {"contract", "internal_email"}  # E1, E4
CONFIRMS = {"warehouse_note", "internal_email"}  # E2
# Files can settle only these. Paying despite any other failed check is for a person alone.
SETTLED = {"approve": {"P3", "P6", "P7", "P10"}, "pay_reduced": {"P3", "P10", "P11"}}
MONTHS = {m: n for n, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DAY = (r"(?:(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<m>[A-Za-z]{3,9})|(?P<m2>[A-Za-z]{3,9})\s+"
       r"(?P<d2>\d{1,2})(?:st|nd|rd|th)?)(?:,?\s+(?P<y>\d{4}))?|(?P<iso>\d{4}-\d\d-\d\d)")
WEEKDAY = r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?(?:the\s+)?"
STARTS = re.compile(rf"\b(?:from|starting|starts|effective|as of|after|on)\s+{WEEKDAY}(?:{DAY})", re.IGNORECASE)
ENDS = re.compile(rf"\b(?:until|till|through|up to|before)\s+(?:and including\s+)?{WEEKDAY}(?:{DAY})",
                  re.IGNORECASE)
# A sentence with one of these does not agree to a price. Wrongly refusing only costs a person a look.
DOUBT = re.compile(r"\b(?:not|never|no longer|refus\w*|reject\w*|declin\w*|request\w*|propos\w*|"
                   r"ask(?:s|ed|ing)?|want\w*|would like|if|unless|might|may|maybe|was|were|"
                   r"used to|previous\w*|old)\b|n[’']t\b", re.IGNORECASE)
CHARGE = re.compile(r"\b(?:shipping|carriage|delivery|freight|haulage|postage|total|tax)\b", re.IGNORECASE)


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


def _words(text):
    return {word for word in re.findall(r"\w+", db.tidy(text)) if len(word) > 2}


def _sentences(body, quote=None):
    """The file's own sentences, or only those the quote touches, whole."""
    start, begin = 0, body.find(quote) if quote else 0
    end = begin + len(quote) if quote else len(body)
    for piece in re.split(r"(\n\s*\n|(?<=[.!?])\s+|\n(?=\s*(?:[-*\d]|[A-Z])))", body):
        if start < end and start + len(piece) > begin and piece.strip():
            yield piece
        start += len(piece)


def _dates(pattern, sentence, written):
    """Days named in the sentence. Without a year, the one nearest the day it was written."""
    for found in pattern.finditer(sentence):
        part = found.groupdict()
        if part["iso"]:
            yield date.fromisoformat(part["iso"])
            continue
        month = MONTHS.get((part["m"] or part["m2"])[:3].lower())
        if month is None:
            continue
        years = [int(part["y"])] if part["y"] else [written.year + n for n in (-1, 0, 1)]
        days = []
        for year in years:
            try:
                days.append(date(year, month, int(part["d"] or part["d2"])))
            except ValueError:
                continue  # 31 June, or 29 February in the wrong year
        yield from sorted(days, key=lambda day: abs(day - written))[:1]


def _agreed(conn, invoice, line, row, quote=None):
    """Prices for this item that a file, or the quoted sentences of it, agrees to on that day."""
    billed_on, written = date.fromisoformat(invoice["date"]), date.fromisoformat(row["date"])
    if row["channel"] not in AGREES or written > billed_on:
        return set()
    # An email about other orders only says nothing about this one.
    orders = [o["number"] for o in conn.execute(
        "SELECT number FROM purchase_orders WHERE vendor_id = ?", (invoice["vendor_id"],))]
    named = {o for o in orders if _names(row["subject"] + "\n" + row["body"], o)}
    if row["channel"] != "contract" and named and invoice["po_number"] not in named:
        return set()
    others = [r["item"] for r in conn.execute(
        "SELECT DISTINCT p.item FROM po_lines p JOIN purchase_orders o ON o.number = p.po_number "
        "WHERE o.vendor_id = ?", (invoice["vendor_id"],)) if db.tidy(r["item"]) != db.tidy(line["item"])]
    own = _words(line["item"])
    for other in others:
        own -= _words(other)
    prices = set()
    for sentence in _sentences(row["body"], quote):
        words = _words(sentence)
        about = own & words
        # Naming no item is fine if the file is about this one and the price is per its unit.
        implied = (not any(words & (_words(o) - _words(line["item"])) for o in others)
                   and own & _words(row["subject"] + " " + row["body"])
                   and _words(line["unit"]) & words)
        elsewhere = [o for o in orders if o != invoice["po_number"] and _names(sentence, o)]
        if (not (about or implied) or DOUBT.search(sentence)
                or elsewhere and not _names(sentence, invoice["po_number"])
                or any(day > billed_on for day in _dates(STARTS, sentence, written))
                or any(day + timedelta(1) <= billed_on for day in _dates(ENDS, sentence, written))):
            continue
        last = 0
        for found in re.finditer(r"\$(\d[\d,]*(?:\.\d+)?)", sentence):
            if not CHARGE.search(sentence[last:found.start()]):
                prices.add(Decimal(found[1].replace(",", "")))
            last = found.end()
    return prices


def _names(text, reference):
    """Whether the text has this number whole, so PO-51 is not found in PO-512."""
    return reference and re.search(rf"(?<![\w-]){re.escape(reference)}(?![\w-])", text) is not None


def _on_order(conn, invoice_id, order):
    """The checks' result if the invoice had named this order. Works on a copy."""
    copy = sqlite3.connect(":memory:")
    try:
        copy.deserialize(conn.serialize())  # backup() waits forever if a change is unsaved
        copy.row_factory = sqlite3.Row
        copy.execute("UPDATE invoices SET po_number = ?, po_key = ? WHERE id = ?",
                     (order, db.normal(order), invoice_id))
        return rules.check(copy, invoice_id)
    finally:
        copy.close()


def problems(conn, invoice_id, answer, files):
    """Why this recommendation may not be shown as one. Empty if it may.

    `answer` has action, missing, quotes [(document id, exact text)], order and accepted.
    `files` is {document id: row} for this supplier. This cannot understand a sentence, only refuse
    what is clearly not proof, so a person still reads the quotes before deciding.
    """
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    result = rules.check(conn, invoice_id)
    fired = {f.rule for f in result.findings}
    action = answer["action"]
    if action not in WAITING | PAYING | {"reject_duplicate"}:
        yield "that is not one of the actions"
        return
    for document, text in answer["quotes"]:
        if document not in files or find_quote(text, files[document]["body"]) != text:
            yield f"file {document} does not contain: {text[:80]}"
            return
    if result.outcome == "escalate" and action != "escalate":
        yield "only a person may settle this kind of problem"
    if result.outcome == "reject_duplicate" and action not in ("reject_duplicate", "escalate"):
        yield "this is an exact duplicate"
    if action == "reject_duplicate" and "P2" not in fired and not {"P3", "P11"} <= fired:
        yield "separate deliveries cover both invoices, or no similar one exists, so it is no duplicate"
    if action in WAITING and answer["missing"] not in ASK:
        yield "say who must be asked: buyer, supplier or warehouse"
    if action in PAYING:
        yield from _paying(conn, invoice, result, fired, answer, files)


def _paying(conn, invoice, result, fired, answer, files):
    action, quotes = answer["action"], [(files[n], text) for n, text in answer["quotes"]]
    decided = conn.execute("SELECT decision FROM decisions WHERE invoice_id = ? "
                           "AND decision <> 'escalate'", (invoice["id"],)).fetchone()
    twins = [f.actual for f in result.findings if f.rule == "P3"]
    if decided or any(conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND "
                                   "decision = 'reject'", (twin,)).fetchone() for twin in twins):
        yield "a person has already decided this bill or refused one like it"
    if fired - SETTLED[action]:
        yield ("the whole bill cannot be approved: more was billed than ordered or delivered"
               if action == "approve" else "no file can settle this kind of problem")
    if fired & {"P6", "P7"}:
        real = answer["order"] and rules.find_order(conn, answer["order"])
        if not real or real["vendor_id"] != invoice["vendor_id"]:
            yield "name the real order, as our records spell it"
        elif not any(row["channel"] in AGREES and _names(s, real["number"])
                     and _names(s, invoice["number"]) and not re.search(r"\bnot\b|n[’']t\b", s)
                     for row, text in quotes for s in _sentences(row["body"], text)):
            yield "it needs a quote from our own staff or contract naming both this invoice and the order"
        elif _on_order(conn, invoice["id"], real["number"]).outcome != "matched":
            yield "the invoice does not match that order either"
    accepted = {db.tidy(item): (db.amount(qty), db.amount(price))
                for item, qty, price in answer["accepted"]}
    lines = {db.tidy(line["item"]): line for line in rules._lines(conn, invoice["id"])}
    for item in sorted({f.item for f in result.findings if f.rule == "P10"}):
        line = lines[db.tidy(item)]
        billed = db.amount(line["unit_price"])
        price = accepted[db.tidy(item)][1] if action == "pay_reduced" else billed
        proof = [row for row, text in quotes
                 if any(p == price or p > price == billed
                        for p in _agreed(conn, invoice, line, row, text))]
        if not proof:
            yield (f"{item}: ${price} needs a quote that agrees to it for this item, in force on the "
                   "invoice date, from a contract or our own staff")
        elif any(row["date"] > max(p["date"] for p in proof)
                 and any(p < price or p > price != billed for p in _agreed(conn, invoice, line, row))
                 for row in files.values()):
            yield f"{item}: a later file agrees to another price"
    for item in sorted({f.item for f in result.findings if f.rule == "P11"}):
        if action != "pay_reduced":
            break
        qty = accepted[db.tidy(item)][0]
        arrived = conn.execute("SELECT max(date) FROM receipts WHERE po_number = ? AND item = ?",
                               (invoice["po_number"], item)).fetchone()[0]
        number = re.escape(f"{qty.normalize():f}")
        if not any(row["channel"] in CONFIRMS and arrived and row["date"] >= arrived
                   and re.search(rf"(?<![\w.,$-]){number}(?![\w-]|[.,]\d)", text)
                   for row, text in quotes):
            yield (f"{item}: {qty} needs a quote with that number from our warehouse or own staff, "
                   "written once it arrived")
