"""Orders, deliveries and invoices from CSV text. Every value is checked, and the caller commits."""

import csv
import io
import re
from decimal import ROUND_HALF_UP, Decimal

from desk import country, db, rules

ROWS = 2000
# Columns each file must have. Those after "|" may be missing or empty.
COLUMNS = {
    "orders": "supplier order shipping item unit quantity price",
    "receipts": "order item quantity date",
    "invoices": "supplier invoice order date item unit quantity price total | "
                "tax shipping kind currency bank_account",
}
NUMBERS = {"shipping", "quantity", "price", "total", "tax"}


def number(value, label, place):
    """A typed number, written as in that country. Anything unclear is refused, never guessed."""
    value = value.strip()
    if not value:
        raise ValueError(f"Fill in {label}. Use 0 if there is none.")
    try:
        return db.amount(place.number(value))
    except ValueError:
        raise ValueError(f"{label}: “{value}” is not a number we can use. Write it like "
                         f"{'1234,50 or 1234.50' if place.code == 'EU' else '1,234.50'}.") from None


def vendor(conn, name):
    """The id of the supplier with this name, or None. Only case and spaces may differ."""
    return next((row["id"] for row in conn.execute("SELECT id, name FROM vendors ORDER BY id")
                 if db.tidy(row["name"]) == db.tidy(name)), None)


def _table(kind, text, place):
    """[(row number, {column: value})], without empty rows."""
    text = text.removeprefix("\ufeff")
    if not text.strip():
        raise ValueError("The file is empty.")
    first = text.lstrip().splitlines()[0]
    split = max(",;\t", key=first.count)
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True, delimiter=split))
    except csv.Error as problem:
        raise ValueError(f"This is not a CSV file we can read: {problem}.") from None
    names = [name.strip().lower().replace(" ", "_") for name in rows[0]]
    needed, _, extra = COLUMNS[kind].partition("|")
    if absent := [name for name in needed.split() if name not in names]:
        raise ValueError(f"The first row must name the columns. Missing: {', '.join(absent)}.")
    named = [name for name in names if name]
    if len(set(named)) < len(named):
        raise ValueError("A column is named twice.")
    # Skipping one could hide changed bank details or another currency.
    if unknown := [name for name in named if name not in needed.split() + extra.split()]:
        raise ValueError(f"We do not know these columns, so rename or remove them: {', '.join(unknown)}.")
    found = []
    for at, row in enumerate(rows[1:], 2):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != len(names):
            raise ValueError(f"Row {at}: it has {len(row)} cells, and the first row has {len(names)}.")
        if any(cell.strip() for name, cell in zip(names, row, strict=True) if not name):
            raise ValueError(f"Row {at}: it has a value in a column with no name.")
        # Files split by semicolons or tabs can come from places where 1,500 and 1.500 can each mean two things.
        if split != "," and place.code != "EU" and any(name in NUMBERS and ("," in cell or re.search(r"\.\d{3}\s*$", cell))
                                for name, cell in zip(names, row, strict=True)):
            raise ValueError(f"Row {at}: write numbers without a thousands sign, like 1500 or 1500.00.")
        found.append((at, {name: cell.strip() for name, cell in zip(names, row, strict=True)}))
    if not found:
        raise ValueError("The file has no rows under the column names.")
    if len(found) > ROWS:
        raise ValueError(f"At most {ROWS:,} rows at a time.")
    return found


def load(conn, kind, text, who, new=False):
    """Save the whole file, or raise ValueError naming the row. Returns how many were added.

    `new` says that a supplier we do not know is really new. Another spelling of one we know would
    get past the duplicate checks, which look at one supplier at a time.
    """
    if kind not in COLUMNS:
        raise ValueError("Choose what the file holds.")
    needed = COLUMNS[kind].partition("|")[0].split()
    state, place = {}, country.of(conn)
    for at, row in _table(kind, text, place):
        try:
            for name in needed:
                if not row[name] and (kind, name) != ("invoices", "order"):  # P6 is for that
                    raise ValueError(f"{name} is empty.")
            {"orders": _order, "receipts": _receipt, "invoices": _invoice}[kind](conn, row, state, new, place)
        except ValueError as problem:
            raise ValueError(f"Row {at}: {problem}") from None
    if kind == "invoices":
        for head, lines in state["all"]:
            _save(conn, head, lines, who)
        return len(state["all"])
    return len(state)


def _day(value):
    try:
        return db.checked(date=value)["date"]
    except ValueError:
        raise ValueError(f"“{value}” is not a date we can use. Write it like 2026-12-31.") from None


def _order(conn, row, orders, new, place):
    key, shipping = db.normal(row["order"]), number(row["shipping"], "shipping", place)
    supplier = vendor(conn, row["supplier"])
    if key not in orders:
        if conn.execute("SELECT 1 FROM purchase_orders WHERE number_key = ?", (key,)).fetchone():
            raise ValueError(f"Order {row['order']} is already here.")
        if supplier is None:
            for known in conn.execute("SELECT name FROM vendors ORDER BY id"):
                if db.normal(known["name"]) == db.normal(row["supplier"]):
                    raise ValueError(f"This supplier looks the same as {known['name']}. Use that spelling.")
            if not new:
                raise ValueError(f"There is no supplier {row['supplier']}. Check the spelling. If it is "
                                 "really new, tick “This file has new suppliers”.")
            supplier = db.insert(conn, "vendors", name=row["supplier"])
        db.insert(conn, "purchase_orders", number=row["order"], vendor_id=supplier, shipping=shipping)
        orders[key] = {"number": row["order"], "is": (row["order"], supplier, shipping), "items": set()}
    order = orders[key]
    if order["is"] != (row["order"], supplier, shipping):
        raise ValueError(f"The supplier and shipping must be the same on every row of {row['order']}.")
    if db.tidy(row["item"]) in order["items"]:
        raise ValueError(f"{row['item']} is on this order twice.")
    order["items"].add(db.tidy(row["item"]))
    db.insert(conn, "po_lines", po_number=order["number"], item=row["item"], unit=row["unit"],
              qty=number(row["quantity"], "quantity", place), unit_price=number(row["price"], "price", place))


def _receipt(conn, row, seen, _, place):
    order = rules.find_order(conn, row["order"])
    if order is None:
        raise ValueError(f"There is no order {row['order']}. Bring in the orders first.")
    line = rules._find_line(conn, order, row["item"])
    if line is None:
        raise ValueError(f"{row['item']} is not on order {order['number']}.")
    qty, date = number(row["quantity"], "quantity", place), _day(row["date"])
    # Counting one delivery twice would let twice as much be paid.
    for same in conn.execute("SELECT qty FROM receipts WHERE po_number = ? AND item = ? AND date = ?",
                             (order["number"], line["item"], date)):
        if Decimal(same["qty"]) == qty:
            raise ValueError(f"This delivery of {line['item']} is already here. If two like it came "
                             "on one day, add them up in one row.")
    seen[len(seen)] = db.insert(conn, "receipts", po_number=order["number"], item=line["item"],
                                qty=qty, date=date)


def _invoice(conn, row, state, _, place):
    """Collects lines. Rows next to each other with the same supplier and number are one invoice."""
    supplier = vendor(conn, row["supplier"])
    if supplier is None:  # an invoice must not be able to create the supplier it is from
        raise ValueError(f"There is no supplier {row['supplier']}. Bring in their orders first.")
    head = {"vendor_id": supplier, "number": row["invoice"], "po_number": row["order"] or None,
            "kind": row.get("kind") or "invoice", "currency": (row.get("currency") or place.currency).upper(),
            "date": _day(row["date"]), "tax": number(row.get("tax") or "0", "tax", place),
            "shipping": number(row.get("shipping") or "0", "shipping", place),
            "total": number(row["total"], "total", place), "bank_account": row.get("bank_account") or None}
    if head["kind"] not in ("invoice", "credit_note"):
        raise ValueError("kind must be invoice or credit_note.")
    qty, price = number(row["quantity"], "quantity", place), number(row["price"], "price", place)
    line = {"item": row["item"], "unit": row["unit"], "qty": qty, "unit_price": price,
            "amount": (qty * price).quantize(Decimal("0.01"), ROUND_HALF_UP)}
    found = state.setdefault("all", [])
    if found and all(found[-1][0][k] == head[k] for k in ("vendor_id", "number")):
        if found[-1][0] != head:
            raise ValueError(f"The order, date, tax, shipping and total must be the same on every row "
                             f"of {row['invoice']}.")
        found[-1][1].append(line)
    else:
        found.append((head, [line]))


def _save(conn, head, lines, who):
    invoice = db.insert(conn, "invoices", **head, subtotal=sum(line["amount"] for line in lines),
                        uploaded_by=who)
    for line in lines:
        db.insert(conn, "invoice_lines", invoice_id=invoice, **line)
