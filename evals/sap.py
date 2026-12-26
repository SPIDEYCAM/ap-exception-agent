"""Clean the SAP demo files in data/raw/sap and load the US dollar part into data/sap.db.

uv run python -m evals.sap

SAP demo data, not a real company. Source and licence: docs/DATA.md.
"""

import csv
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from desk import db

RAW = Path("data/raw/sap")
TARGET = Path("data/sap.db")
CLIENT = "250"  # the demo company; other clients hold a handful of SAP test records


def read(name):
    with open(RAW / f"{name}.csv", encoding="utf-8", errors="replace", newline="") as file:
        yield from (row for row in csv.DictReader(file) if row["mandt"] == CLIENT)


def latest(rows, *key):
    """The files are change logs. Keep the newest version of each record, unless deleted."""
    newest = {}
    for row in rows:
        k = tuple(row[c] for c in key)
        if k not in newest or row["recordstamp"] > newest[k]["recordstamp"]:
            newest[k] = row
    return {k: row for k, row in newest.items() if not row.get("loekz")}


def plain(value):
    """'75.000000000' becomes '75'. More than 6 decimals would be refused by desk.db."""
    return format(Decimal(value or 0).normalize(), "f")


def load(conn, tables):
    """Fill conn from {table name: rows}. Returns counts of what was loaded and skipped."""
    counts = Counter()
    names = {row["lifnr"]: row["name1"] for row in latest(tables["lfa1"], "lifnr").values()}
    headers = latest(tables["ekko"], "ebeln")
    vendors, orders, seen = {}, {}, set()
    for (number, line), row in latest(tables["ekpo"], "ebeln", "ebelp").items():
        head = headers.get((number,))
        if head is None or head["waers"] != "USD" or not head["lifnr"]:
            counts["order lines skipped: deleted, no supplier or not USD"] += 1
            continue
        code = head["lifnr"]
        if code not in vendors:
            vendors[code] = db.insert(conn, "vendors", name=names.get(code) or code)
        if number not in seen:
            seen.add(number)
            db.insert(conn, "purchase_orders", number=number, vendor_id=vendors[code],
                      shipping="0")
        db.insert(conn, "po_lines", po_number=number, item=row["txz01"], unit=row["meins"],
                  qty=plain(row["menge"]), unit_price=plain(row["netpr"]))
        orders[number, line] = row
        counts["order lines"] += 1

    received = []
    for row in sorted(tables["ekbe"], key=lambda r: (r["budat"], r["bwart"])):
        order = orders.get((row["ebeln"], row["ebelp"]))
        if order is None or row["vgabe"] != "1":
            continue
        receipt = (row["ebeln"], order["txz01"], plain(row["menge"]))
        if row["bwart"] == "101":
            received.append((*receipt, row["budat"]))
        elif row["bwart"] == "102":  # cancels an earlier receipt of the same quantity
            received.remove(next(r for r in reversed(received) if r[:3] == receipt))
            counts["receipts cancelled"] += 1
    for number, item, qty, day in received:
        db.insert(conn, "receipts", po_number=number, item=item, qty=qty, date=day)
    counts["receipts"] = len(received)

    lines = {(row["belnr"], row["gjahr"]): row for row in tables["rseg"]}
    for head in sorted(tables["rbkp"], key=lambda r: (r["bldat"], r["belnr"])):
        line = lines.get((head["belnr"], head["gjahr"]))
        order = line and orders.get((line["ebeln"], line["ebelp"]))
        if not order or head["waers"] != "USD" or head["stblg"]:
            counts["invoices skipped: no loaded order, reversed or not USD"] += 1
            continue
        qty, net = Decimal(line["menge"]), Decimal(line["wrbtr"])
        price = Decimal(order["netpr"])
        if qty and qty * price != net:
            price = round(net / qty, 6)
        code = head["lifnr"]
        if code not in vendors:
            vendors[code] = db.insert(conn, "vendors", name=names.get(code) or code)
        discount = {}
        if head["zbd1p"]:
            discount = {"discount_percent": plain(head["zbd1p"]),
                        "discount_days": int(Decimal(head["zbd1t"]))}
        invoice = db.insert(
            conn, "invoices", vendor_id=vendors[code], number=head["belnr"],
            po_number=line["ebeln"], kind="credit_note" if line["shkzg"] == "H" else "invoice",
            currency="USD", date=head["bldat"], subtotal=plain(net), tax=plain(head["wmwst1"]),
            shipping="0", total=plain(head["rmwwr"]), uploaded_by="sap-demo", **discount)
        db.insert(conn, "invoice_lines", invoice_id=invoice, item=order["txz01"],
                  unit=line["meins"], qty=plain(qty), unit_price=plain(price), amount=plain(net))
        counts["invoices"] += 1
    return counts


def main():
    TARGET.unlink(missing_ok=True)  # rebuilt from the raw files every time
    conn = db.connect(TARGET)
    counts = load(conn, {name: list(read(name))
                         for name in ("lfa1", "ekko", "ekpo", "ekbe", "rbkp", "rseg")})
    conn.commit()
    for what, count in sorted(counts.items()):
        print(f"{count:7,} {what}")


if __name__ == "__main__":
    sys.exit(main())
