"""What the model may read about one invoice: records and files of its own supplier. Read-only."""

import re
import sqlite3
from dataclasses import dataclass

from desk import country, db, rules

PASSAGE = 900  # characters
# Words that people use about each kind of problem, for the fixed search.
WORDS = {"P3": "delivered delivery received second invoice", "P6": "order PO ordered invoice",
         "P7": "order PO ordered invoice", "P10": "price agreed new rate per",
         "P11": "received counted short missing delivered delivery",
         "P12": "ordered extra more", "P13": "shipping carriage delivery charge"}


@dataclass(frozen=True)
class Passage:
    document: int
    start: int
    text: str


def _documents(conn, invoice_id):
    """Every file of this invoice's supplier, and no one else's."""
    return conn.execute("""
        SELECT d.* FROM documents d JOIN invoices i ON i.vendor_id = d.vendor_id
        WHERE i.id = ? ORDER BY d.date, d.id""", (invoice_id,)).fetchall()


def files(conn, invoice_id):
    """{document id: row}, oldest first."""
    return {row["id"]: row for row in _documents(conn, invoice_id)}


def passages(document):
    """A file in pieces of about PASSAGE characters, cut at line ends."""
    pieces, start, body = [], 0, document["body"]
    while start < len(body):
        end = len(body)
        if end - start > PASSAGE:
            cut = max(body.rfind("\n\n", start, start + PASSAGE),
                      body.rfind("\n", start + PASSAGE // 2, start + PASSAGE))
            end = cut + 1 if cut > start else start + PASSAGE
        pieces.append(Passage(document["id"], start, body[start:end]))
        start = end
    return [piece for piece in pieces if piece.text.strip()]


def search(conn, invoice_id, query, limit=None):
    """The supplier's passages that best match any word of the query, best first."""
    words = re.findall(r"\w+", query)
    if not words:
        return []
    found = [(piece, row["subject"]) for row in _documents(conn, invoice_id)
             for piece in passages(row)]
    index = sqlite3.connect(":memory:")
    try:
        index.execute("CREATE VIRTUAL TABLE t USING fts5(subject, body, tokenize='porter')")
        index.executemany("INSERT INTO t (rowid, subject, body) VALUES (?, ?, ?)",
                          [(n, subject, piece.text) for n, (piece, subject) in enumerate(found)])
        rows = index.execute("SELECT rowid FROM t WHERE t MATCH ? ORDER BY rank, rowid LIMIT ?",
                             (" OR ".join(f'"{word}"' for word in words),
                              -1 if limit is None else limit)).fetchall()
    finally:
        index.close()
    return [found[n][0] for (n,) in rows]


def fixed_query(conn, invoice_id):
    """The search a program can write without understanding the problem."""
    invoice = conn.execute("""SELECT i.*, v.name FROM invoices i JOIN vendors v ON v.id = i.vendor_id
                              WHERE i.id = ?""", (invoice_id,)).fetchone()
    fired = {f.rule for f in rules.check(conn, invoice_id).findings}
    items = [row["item"] for row in rules._lines(conn, invoice_id)]
    return " ".join([invoice["number"], invoice["po_number"] or "", invoice["name"], *items,
                     *(WORDS.get(rule, "") for rule in sorted(fired))])


def facts(conn, invoice_id):
    """The records as text, worked out by code. Bank details are never included."""
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    result, sign = rules.check(conn, invoice_id), country.of(conn).sign

    def bill(row):
        lines = "; ".join(f"{x['qty']} {x['unit']} of {x['item']} at {sign}{x['unit_price']}"
                          for x in rules._lines(conn, row["id"]))
        return (f"{row['number']} dated {row['date']}, order {row['po_number'] or 'NOT GIVEN'}: "
                f"{lines}; shipping {sign}{row['shipping']}; tax {sign}{row['tax']}; total {sign}{row['total']}")

    out = [f"INVOICE TO DECIDE\n{bill(invoice)}", "PROBLEMS FOUND BY CODE"]
    for f in result.findings:
        text = f"- {f.message}" + (f" ({f.item})" if f.item else "")
        if f.rule in ("P11", "P12"):
            text += (f": {f.actual} billed on all invoices together, "
                     f"{f.expected} {'delivered' if f.rule == 'P11' else 'ordered'}")
        elif f.rule == "P13":
            text += f": {sign}{f.actual} on all invoices together, {sign}{f.expected} agreed"
        elif f.expected is not None and f.rule not in ("P1", "P6", "P10"):  # P1 holds bank details
            text += f": expected {f.expected}, found {f.actual}"
        out.append(text)
    order = rules.find_order(conn, invoice["po_number"])
    if order is not None and order["vendor_id"] == invoice["vendor_id"]:
        orders = [order]
    else:
        out.append("The right order is unknown. These are all our orders with this supplier.")
        orders = conn.execute("SELECT * FROM purchase_orders WHERE vendor_id = ? ORDER BY number",
                              (invoice["vendor_id"],)).fetchall()
    for row in orders:
        out.append(f"ORDER {row['number']}, shipping agreed {sign}{row['shipping']}")
        for line in conn.execute("SELECT * FROM po_lines WHERE po_number = ? ORDER BY rowid",
                                 (row["number"],)):
            got = conn.execute("SELECT qty, date FROM receipts WHERE po_number = ? AND item = ? "
                               "ORDER BY date, id", (row["number"], line["item"])).fetchall()
            out.append(f"- {line['item']}: ordered {line['qty']} {line['unit']} at "
                       f"{sign}{line['unit_price']}; delivery records: "
                       + (", ".join(f"{g['qty']} on {g['date']}" for g in got) or "NONE"))
    numbers = {row["number"] for row in orders}
    past = [row for row in conn.execute(f"""
        SELECT i.*, d.decision AS final, d.order_number AS settled FROM invoices i
        LEFT JOIN decisions d ON d.invoice_id = i.id AND d.decision <> 'escalate'
        WHERE i.vendor_id = ? AND i.id <> ? AND (d.order_number IN ({",".join("?" * len(numbers))})
            OR d.order_number IS NULL AND i.po_key IN ({",".join("?" * len(numbers))}))
        ORDER BY i.id""", (invoice["vendor_id"], invoice_id, *numbers, *map(db.normal, numbers)))
        if row["settled"] or (rules.find_order(conn, row["po_number"]) or {"number": None})["number"] in numbers]
    out.append("OTHER INVOICES ON THIS ORDER" if past else "No other invoices on this order.")
    out += [f"- {bill(row)}; decision: {row['final'] or 'waiting'}"
            + (f", confirmed as order {row['settled']}" if row["settled"] else "") for row in past]
    return "\n".join(out)
