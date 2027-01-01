"""Code checks on what the model recommends. Anything that fails goes to a person instead."""

import re
import sqlite3
from decimal import Decimal

from desk import country, db, money, rules

WAITING = {"hold", "ask_supplier", "escalate"}
PAYING = {"approve", "pay_reduced"}
CENT = Decimal("0.01")
ASK = {"buyer", "supplier", "warehouse"}
AGREES = {"contract", "internal_email"}  # E1, E4
CONFIRMS = {"warehouse_note", "internal_email"}  # E2
# Files can settle only these. Paying despite any other failed check is for a person alone.
SETTLED = {"approve": {"P3", "P6", "P7", "P10"}, "pay_reduced": {"P3", "P10", "P11"}}
CHARGE = re.compile(r"\b(?:shipping|carriage|delivery|freight|haulage|postage|total|tax)\b", re.IGNORECASE)
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# Where someone else's words start. Everything from there on is not ours, even our own reply below.
PASTED = re.compile(r"\s*[>|]|\W*From:|\W*(?:begin\s+)?(?:original message|forwarded\b)|\W*-{3,}\s*original\b"
                    r"|.*\bwrote:\s*$|\W*on\b.*\bwrote\W*$",
                    re.IGNORECASE)  # tried on one line at a time, so a long file stays quick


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


def own_words(row):
    """The file up to the first pasted email. Contracts are kept whole."""
    if row["channel"] == "contract":
        return row["body"]
    kept = []
    for line in row["body"].splitlines(keepends=True):
        if PASTED.match(line):
            break
        kept.append(line)
    return "".join(kept)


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


def review(conn, invoice_id, answer, files):
    """What is wrong with a recommendation, and what a person must confirm before following it.

    `answer` has action, missing, quotes [(document id, exact text)], order and accepted. `files` is
    {document id: row} for this supplier. Returns (problems, claims). A claim is {"file", "quote",
    "says"}: code proved the quote is real, ours and has the right number in it. Only a person can
    say whether it means that, so nothing resting on a claim may be paid until they have read it.
    """
    problems, claims = list(_basics(conn, invoice_id, answer, files)), []
    if not problems and answer["action"] in PAYING:
        for kind, found in _paying(conn, invoice_id, answer, files):
            (problems if kind == "problem" else claims).append(found)
    return problems, [] if problems else claims


def _basics(conn, invoice_id, answer, files):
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


def _paying(conn, invoice_id, answer, files):
    """("problem", text) or ("claim", {...}) for each thing the payment rests on."""
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    result = rules.check(conn, invoice_id)
    fired, action = {f.rule for f in result.findings}, answer["action"]
    ours = {n: own_words(row) for n, row in files.items()}
    quotes = [(files[n], text) for n, text in answer["quotes"] if text in ours[n]]

    def claim(row, text, says):
        return "claim", {"file": row["id"], "quote": text, "says": says}

    twins = [f.actual for f in result.findings if f.rule == "P3"]
    if any(conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND (decision = 'reject' OR "
                        "invoice_id = ? AND decision <> 'escalate')", (n, invoice_id)).fetchone()
           for n in [invoice_id, *twins]):
        yield "problem", "a person has already decided this bill or refused one like it"
    if fired - SETTLED[action]:
        yield "problem", ("the whole bill cannot be approved: more was billed than ordered or delivered"
                          if action == "approve" else "no file can settle this kind of problem")
    if fired & {"P6", "P7"}:
        yield _order(conn, invoice, answer, files, ours, quotes, claim)
    accepted = {db.tidy(item): (db.amount(qty), db.amount(price))
                for item, qty, price in answer["accepted"]}
    lines = {db.tidy(line["item"]): line for line in rules._lines(conn, invoice_id)}
    if len(lines) != len(rules._lines(conn, invoice_id)):
        yield "problem", "one item is billed on two lines"
        return
    if action == "pay_reduced":
        # The model may only choose a price, and a person confirms that. The rest is the records'.
        for item, (qty, price) in accepted.items():
            billed = db.amount(lines[item]["qty"])
            short = [f for f in result.findings if f.rule == "P11" and db.tidy(f.item) == item]
            due = billed - (short[0].actual - short[0].expected) if short else billed
            disputed = any(f.rule == "P10" and db.tidy(f.item) == item for f in result.findings)
            if qty != due:
                yield "problem", f"{item}: our records leave {due} to pay for, not {qty}"
            if not disputed and price != db.amount(lines[item]["unit_price"]):
                yield "problem", f"{item}: nothing disputes the billed price, so it cannot change"
    for item in sorted({f.item for f in result.findings if f.rule == "P10"}):
        line = lines[db.tidy(item)]
        price = accepted[db.tidy(item)][1] if action == "pay_reduced" else db.amount(line["unit_price"])
        yield _price(country.of(conn), invoice, line, price, files, ours, quotes, claim)
    for item in sorted({f.item for f in result.findings if f.rule == "P11"}):
        if action == "pay_reduced":
            yield _count(conn, invoice, item, accepted[db.tidy(item)][0], quotes, claim)


def order_quote(conn, invoice_id, order, files, shown):
    """The sentence of our own that says this invoice is for this order, and that the model was shown.

    Only the plain form counts: "<invoice> is for the bolts I ordered on <order>." If any file of our
    side writes of both numbers in another way, shown or not, it may be saying the opposite, so nothing is put forward.
    `review` still checks it, and a person confirms it.
    """
    number = conn.execute("SELECT number FROM invoices WHERE id = ?", (invoice_id,)).fetchone()[0]
    real = rules.find_order(conn, order)
    if not real:
        return None
    says_so = re.compile(rf"(?:invoice |bill )?{re.escape(number)} (?:is|was) (?:for|the)\b(?P<rest>[^,;:?()]*) "
                         rf"{re.escape(real['number'])}[.!]?", re.IGNORECASE)
    doubt = re.compile(r"n['’]t\b|\b(?:not|never|no|nor|neither|cannot|unless|if|maybe|might|may|than|wrong|instead|except"
                       r"|cancel\w*|closed|mistake|reject\w*|duplicate\w*|copy|twice|again|already|second|third|other|refus\w*|return\w*|disput\w*|quer\w*|claim\w*|damag\w*"
                       r"|hold|held|credit\w*|overcharg\w*|short)\b", re.IGNORECASE)
    found = None
    for n, row in sorted(files.items(), key=lambda item: item[1]["date"]):
        if row["channel"] not in AGREES:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+|\n", own_words(row)):
            said = sentence.strip()
            if not (_names(said, number) and _names(said, real["number"])):
                continue
            plain = says_so.fullmatch(said)
            if not plain or doubt.search(plain["rest"]):
                return None
            if said in shown.get(n, ""):
                found = n, said
    return found


def _order(conn, invoice, answer, files, ours, quotes, claim):
    real = answer["order"] and rules.find_order(conn, answer["order"])
    if not real or real["vendor_id"] != invoice["vendor_id"]:
        return "problem", "name the real order, as our records spell it"
    if _on_order(conn, invoice["id"], real["number"]).outcome != "matched":
        return "problem", "the invoice does not match that order either"
    orders = [o["number"] for o in conn.execute("SELECT number FROM purchase_orders WHERE number <> ?",
                                                (real["number"],))]
    proof = next(((row, text) for row, text in quotes if row["channel"] in AGREES
                  and _names(text, real["number"]) and _names(ours[row["id"]], invoice["number"])
                  and not any(_names(text, o) for o in orders)), None)
    if proof is None:
        return "problem", ("it needs a quote from our own staff or contract naming the order, in a file "
                           "that also names this invoice")
    if any(row["channel"] in AGREES and n != proof[0]["id"] and row["date"] >= proof[0]["date"]
           and _names(row["body"], invoice["number"]) and any(_names(row["body"], o) for o in orders)
           for n, row in files.items()):
        return "problem", "a later file of ours names this invoice with another order"
    return claim(*proof, f"invoice {invoice['number']} is for order {real['number']}")


def _priced(place, price, row, text):
    """(kind, how the quoted text writes this price), or None if it is not surely in our currency."""
    if place.code != "US" and money.scaled(row["subject"] + "\n" + row["body"]):
        return None
    for kind, value, written in money.read(text, place):
        if value == price and (kind == "sure" or (kind == "own" or place.code == "US")
                               and not money.foreign(row["subject"] + "\n" + row["body"], place)):
            return kind, written
    return None


def _price(place, invoice, line, price, files, ours, quotes, claim):
    names = _words(line["item"]) - _words(line["unit"])
    proof = next(((row, text) for row, text in quotes
                  if row["channel"] in AGREES and row["date"] <= invoice["date"]
                  and _priced(place, price, row, text)
                  and names & _words(row["subject"] + " " + ours[row["id"]])), None)
    if proof is None:
        return "problem", (f"{line['item']}: {place.sign}{price} needs a quote with that price from a contract or our "
                           "own staff, in a file about this item, dated on or before the invoice"
                           + ("" if place.code == "US" else
                              f". Quote the price with its currency, as in {place.sign}{price}"))
    # $12.00 with GST in it is not $12.00 plus GST.
    adds_tax = place.code != "US" and db.amount(invoice["tax"]) > 0
    if adds_tax and money.taxed(proof[0]["subject"] + "\n" + proof[0]["body"]):
        return "problem", (f"{line['item']}: our file says {place.tax} is included, and this bill adds it on top, "
                           "so a person must compare them")
    # A later file may replace the agreement in words code cannot follow, so a person settles it.
    for n, row in files.items():
        text = row["subject"] + " " + row["body"]  # all of it, since we may reply below a quote
        if (adds_tax and row["channel"] in AGREES and money.taxed(text)
                and (names & _words(text) or re.search(r"\b(?:prices|rates)\b", text, re.IGNORECASE))):
            return "problem", f"{line['item']}: another file of ours says {place.tax} is included"
        if (row["channel"] in AGREES and n != proof[0]["id"] and row["date"] >= proof[0]["date"]
                and names & _words(text) and place.amounts(text, unclear=True) - {price}):
            return "problem", f"{line['item']}: a later file of ours gives another amount"
    kind, written = _priced(place, price, *proof)
    # A plain $ may be someone else's, so the person sees how the file puts it.
    written = "" if kind == "sure" or place.code == "US" else f", written as “{written}”,"
    # No word list finds every "includes GST", so the tick asks about it.
    before = f", before {place.tax}, which this bill adds on top" if adds_tax else ""
    return claim(*proof, f"we agreed to {place.sign}{price}{written} for {line['item']}{before}, "
                         f"and it applied on {invoice['date']}")


def _count(conn, invoice, item, qty, quotes, claim):
    order = rules.find_order(conn, invoice["po_number"])  # as our records spell it: po-1 is PO-1
    arrived = order and conn.execute("SELECT max(date) FROM receipts WHERE po_number = ? AND item = ?",
                                     (order["number"], item)).fetchone()[0]
    number = re.escape(f"{qty.normalize():f}")
    exact = re.compile(rf"(?<![\w.,$/-]){number}(?![\w/-]|[.,]\d|\s+{MONTH}\b)", re.IGNORECASE)
    for row, text in quotes:
        if row["channel"] in CONFIRMS and arrived and row["date"] >= arrived and exact.search(text):
            return claim(row, text, f"{qty.normalize():f} of {item} arrived, and no more are coming")
    return "problem", (f"{item}: {qty} needs a quote with that number from our warehouse or own staff, "
                       "written once it arrived")
