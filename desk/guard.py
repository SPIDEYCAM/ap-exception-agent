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
NAMES = rf"(?:{'|'.join(MONTHS)})[a-z]*"
DAY = (r"(?:(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<m>{M})|(?P<m2>{M})\s+"
       r"(?P<d2>\d{1,2})(?:st|nd|rd|th)?)(?:,?\s+(?P<y>\d{4}))?|(?P<iso>\d{4}-\d\d-\d\d)").replace("{M}", NAMES)
WEEKDAY = r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?(?:the\s+)?"
STARTS = re.compile(rf"\b(?:with effect|from|starting|starts|effective|as of|after|on)\s+{WEEKDAY}(?:{DAY})", re.IGNORECASE)
ENDS = re.compile(rf"\b(?:until|till|through|up to|before)\s+(?:and including\s+)?{WEEKDAY}(?:{DAY})",
                  re.IGNORECASE)
# A sentence with one of these does not agree to a price. Wrongly refusing only costs a person a look.
DOUBT = re.compile(r"\b(?:not|never|no longer|refus\w*|reject\w*|declin\w*|request\w*|propos\w*|"
                   r"ask(?:s|ed|ing)?|want\w*|would like|if|unless|might|may|maybe|was|were|"
                   r"used to|previous\w*|old|says?|said|claim\w*|told|suggest\w*|offer\w*)\b|n[’']t\b|\?",
                   re.IGNORECASE)
# A start or end that is not a full date, such as "from February", "from 01/02/2026", "next month".
VAGUE = re.compile(r"\b(?:from|effective|effect|starting|starts|as of|until|till|valid)\s+(?:from\s+|on\s+|"
                   rf"the\s+)*(?:next|\d|(?:{'|'.join(MONTHS)})[a-z]*\b)|\bnext (?:month|year)", re.IGNORECASE)
COPIED = re.compile(r"\s*(?:>|-+\s*(?:original|forwarded))|\s*From:|.*\bwrote:\s*$", re.IGNORECASE)
SIZE = re.compile(r"\b\d+(?:\.\d+)?\s?(?:g|kg|ml|cl|l|oz|lb|mm|cm|m)\b", re.IGNORECASE)
CHARGE = re.compile(r"\b(?:shipping|carriage|delivery|freight|haulage|postage|total|tax)\b", re.IGNORECASE)


def find_quote(text, shown):
    """The quote exactly as the file has it. Only spaces and line breaks may differ."""
    words = text.split()
    if len(words) < 4:
        return None
    # Whole words only, so "8 widgets" is not found in "18 widgets".
    found = re.search(r"(?<!\w)(?<!\d[.,])" + r"\s+".join(map(re.escape, words)) + r"(?!\w|[.,]\d)", shown)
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
    """Words that can name goods: letters only, and singular."""
    return {word.rstrip("s") for word in re.findall(r"[^\W\d_]{3,}", db.tidy(text))}


def _sentences(body, quote=None):
    """The file's own sentences, or only those the quote touches, whole."""
    return [body[a:b] for a, b in _spans(body, quote)]


def _own_words(conn, row):
    """The file with anything pasted from someone else blanked out, so positions stay the same.

    A pasted email counts only if its From line is the address or full name of one of our staff.
    """
    if row["channel"] == "contract":
        return row["body"]
    ours = [sender.lower() for (sender,) in conn.execute(
        "SELECT DISTINCT sender FROM documents WHERE channel IN ('internal_email', 'warehouse_note')")]
    names = {frozenset(re.findall(r"[a-z]+", s.split("@")[0])) for s in ours}
    out, keep, quoted = [], True, False
    for text in row["body"].splitlines(keepends=True):
        marked = text.lstrip().startswith(">")
        author = re.match(r"[\s>]*From:\s*(.+)", text, re.IGNORECASE)
        if author:
            who = author[1].strip().lower()
            words = re.findall(r"[a-z]+", who)
            keep = who in ours or len(words) > 1 and frozenset(words) in names
        elif quoted and not marked and text.strip():
            keep = True  # our own reply goes on after the quoted lines
        elif COPIED.match(text) and not (marked and quoted):
            keep = False
        quoted = marked or quoted and not text.strip()
        out.append(text if keep else re.sub(r"\S", " ", text))
    return "".join(out)


def _spans(body, quote=None):
    if quote and quote not in body:
        return
    start, begin = 0, body.find(quote) if quote else 0
    end = begin + len(quote) if quote else len(body)
    for piece in re.split(r"(\n\s*\n|(?<=[.!?])\s+|\n(?=\s*(?:[-*\d]|[A-Z])))", body):
        if start < end and start + len(piece) > begin and piece.strip():
            yield start, start + len(piece)
        start += len(piece)


def _around(body, at):
    """The paragraph up to here, and the heading over it, since either can limit a sentence."""
    before = re.split(r"\n\s*\n", body[:at])
    heading = before[-2].splitlines()[-1] if len(before) > 1 and before[-2].strip() else ""
    lines = before[-1].splitlines()
    if len(heading) > 90 or heading.rstrip().endswith("."):
        heading = ""
    titles = [x for x in lines if x.strip() and not x.rstrip().endswith(".") and len(x) < 90
              and "$" not in x]
    return before[-1], "\n".join([heading, *titles])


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
    own = _words(line["item"]) - _words(line["unit"])
    for other in others:
        own -= _words(other)
    body = row["body"]
    prices = set()
    for start, end in _spans(body, quote):
        sentence = body[start:end]
        paragraph, headings = _around(body, start)
        limits = headings + "\n" + sentence
        elsewhere = [o for o in orders if o != invoice["po_number"] and _names(sentence, o)]
        if (DOUBT.search(sentence) or VAGUE.search(re.sub(rf"(?i:{DAY})", "date", limits))
                or elsewhere and not _names(sentence, invoice["po_number"])
                or any(day > billed_on for day in _dates(STARTS, limits, written))
                or any(day + timedelta(1) <= billed_on for day in _dates(ENDS, limits, written))):
            continue
        found, last = list(re.finditer(r"\$(\d[\d,]*(?:\.\d+)?)", sentence)), 0
        stated = []  # (price, the words before it that say what it is for)
        for price in found:
            label = sentence[last:price.start()]
            if not CHARGE.search(label):
                stated.append((Decimal(price[1].replace(",", "")), label))
            last = price.end()
        for price, label in stated:
            # One price may be named anywhere in its sentence. In a list, only just before it.
            about = sentence if len(stated) == 1 else label
            named = own & _words(about)
            if not named and len(stated) == 1 and _words(line["unit"]) & _words(sentence):
                about = paragraph + sentence  # "the price is $5 per tray", under a clause for the item
                named = own & _words(about)
            sizes, size = ({re.sub(r"\s", "", x).lower() for x in SIZE.findall(text)}
                           for text in (about, line["item"]))
            if (named and not (sizes and size and not sizes & size)
                    and not any(_words(about) & (_words(o) - _words(line["item"])) for o in others)):
                prices.add(price)
    return prices


def _names(text, reference):
    """Whether the text has this number whole, so PO-51 is not found in PO-512."""
    return reference and re.search(rf"(?<![\w-]){re.escape(reference)}(?![\w-])", text) is not None


def _settles_order(conn, invoice, real, row, quote):
    """Whether our own words tie this invoice to that one order, without doubt or another order."""
    orders = [o["number"] for o in conn.execute("SELECT number FROM purchase_orders")]
    body = row["body"]
    paragraph = next((p for p in re.split(r"\n\s*\n", body) if quote in p), "")
    # Usually one sentence names both. Two next to each other may too, if they name one order.
    return any(_names(text, real["number"]) and _names(text, invoice["number"])
               and not DOUBT.search(text) and not re.search(r"\b(?:or|rather|instead)\b", text)
               and not any(_names(text, o) for o in orders if o != real["number"])
               for text in [*_sentences(body, quote), paragraph] if quote in body)


def _counts(line, number, sentence):
    """Whether the sentence gives this count of these goods, and is not a date, a denial or a question."""
    number = re.escape(number)
    return (re.search(rf"(?<![\w.,$/-]){number}(?![\w/-]|[.,]\d|\s+(?:{'|'.join(MONTHS)})[a-z]*\b)",
                      sentence, re.IGNORECASE)
            and not re.search(rf"(?:\bnot|\bnever|n[’']t)\s+(?:\w+\s+){{0,2}}{number}\b|\?", sentence)
            and _words(sentence) & (_words(line["item"]) | _words(line["unit"])))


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
    files = {n: dict(row) | {"body": _own_words(conn, row)} for n, row in files.items()}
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
        elif not any(row["channel"] in AGREES and _settles_order(conn, invoice, real, row, text)
                     for row, text in quotes):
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
        if not any(row["channel"] in CONFIRMS and arrived and row["date"] >= arrived
                   and _counts(lines[db.tidy(item)], f"{qty.normalize():f}", s)
                   for row, text in quotes for s in _sentences(row["body"], text)):
            yield (f"{item}: {qty} needs a quote with that number from our warehouse or own staff, "
                   "written once it arrived")
