"""Correct what we have on record about an order, or add a bank account that was not known.

Every change is logged with who and why. Whoever makes one cannot approve any bill of that supplier (`barred`),
or a wrong bill could be made to match and then paid by one person. It is every bill, and not only those on that order,
because the checks and the advice also look across orders. The model never calls this.
"""

import json

from desk import db, load, rules


def history(conn, invoice):
    """The corrections of this supplier's records, oldest first."""
    return [dict(row) | {"was": json.loads(row["was"]), "now": json.loads(row["now"])} for row in conn.execute(
        "SELECT * FROM corrections WHERE vendor_id = ? ORDER BY id", (invoice["vendor_id"],))]


def barred(conn, invoice, who):
    """Whether this person ever changed a record of this supplier."""
    return any(db.tidy(row["corrected_by"]) == db.tidy(who) for row in history(conn, invoice))


def rows(conn, invoice):
    """{item: [ordered, order price, arrived]} to fill in, with "" for unknown, and the shipping agreed."""
    order = rules.find_order(conn, invoice["po_number"])
    if order is not None and order["vendor_id"] != invoice["vendor_id"]:
        return {}, ""  # another supplier's order is never shown
    known = {}
    for line in order and conn.execute("SELECT * FROM po_lines WHERE po_number = ? ORDER BY rowid", (order["number"],)) or ():
        got = [db.amount(r["qty"]) for r in _receipts(conn, order["number"], line["item"])]
        known[line["item"]] = [line["qty"], line["unit_price"], str(sum(got)) if got else ""]
    for line in rules._lines(conn, invoice["id"]):
        if order is None or rules._find_line(conn, order, line["item"]) is None:
            known.setdefault(line["item"], ["", "", ""])
    return known, order["shipping"] if order else ""


def bank(conn, invoice, who, account, reason):
    """Add the supplier's account when there is none. The caller commits."""
    account = account.strip()
    if not account:
        raise ValueError("Fill in the bank account.")
    if conn.execute("SELECT bank_account FROM vendors WHERE id = ?", (invoice["vendor_id"],)).fetchone()[0] is not None:
        raise ValueError("There is a bank account on file already. It can never be replaced here.")
    _open(conn, invoice)
    _log(conn, invoice, None, who, reason, {}, {"bank account": account})
    conn.execute("UPDATE vendors SET bank_account = ? WHERE id = ?", (account, invoice["vendor_id"]))


def order(conn, invoice, who, typed, shipping, reason, place, arrived_on=""):
    """Set the order to `typed`, {item: [ordered, order price, arrived]}. Blank arrived is unknown. The caller commits.

    `arrived_on` is the date for what arrived in one delivery. A count from our warehouse must not be older than that."""
    _open(conn, invoice)
    if not invoice["po_number"]:
        raise ValueError("This bill names no order, so there is none to correct.")
    found = rules.find_order(conn, invoice["po_number"])
    if found is not None and found["vendor_id"] != invoice["vendor_id"]:
        raise ValueError("This order belongs to another supplier, so it cannot be corrected here.")
    if found is None and conn.execute("SELECT 1 FROM purchase_orders WHERE number_key = ?", (invoice["po_key"],)).fetchone():
        raise ValueError("There is an order with almost this number, so a new one cannot be added here.")
    number = found["number"] if found else invoice["po_number"]
    if conn.execute("SELECT 1 FROM invoices i JOIN decisions d ON d.invoice_id = i.id WHERE d.decision = 'approve' "
                    "AND (i.po_key = ? OR d.order_number = ?)", (invoice["po_key"], number)).fetchone():
        raise ValueError("A bill on this order was approved already, so the order can no longer be corrected.")
    known, agreed = rows(conn, invoice)
    if typed.keys() != known.keys():
        raise ValueError("Fill in every item of the order, and no others.")
    # An item that is on the bill but not on the order may stay so. It is never saved as 0 ordered.
    typed = {item: values for item, values in typed.items() if any(v.strip() for v in values) or any(known[item])}
    known = {item: known[item] for item in typed}
    if not typed:
        raise ValueError("Fill in ordered and order price for at least one item.")
    new = {item: [str(load.number(ordered, f"{item}, ordered", place)), str(load.number(price, f"{item}, order price", place)),
                  str(load.number(arrived, f"{item}, arrived", place)) if arrived.strip() else ""]
           for item, (ordered, price, arrived) in typed.items()}
    shipping = str(load.number(shipping, "Shipping agreed", place))
    was, now = known | {"shipping agreed": agreed}, new | {"shipping agreed": shipping}
    if arrived_on:
        try:
            arrived_on = db.checked(date=arrived_on)["date"]
        except ValueError:
            raise ValueError("Fill in the date the goods arrived, or leave it blank.") from None
        if not any(one[2] for one in new.values()):
            raise ValueError("You gave the date the goods arrived, but not how many.")
        if several := next((item for item in new if len(_receipts(conn, number, item)) > 1), None):
            raise ValueError(f"{several} came in several deliveries, so leave the date blank.")
    dates = ", ".join(row[0] for row in conn.execute(
        "SELECT DISTINCT date FROM receipts WHERE po_number = ? ORDER BY date", (number,)))
    if found and _same(was, now) and arrived_on in ("", dates):
        raise ValueError("Nothing was changed.")
    if arrived_on:
        was["arrived on"], now["arrived on"] = dates, arrived_on
    _log(conn, invoice, number, who, reason, was if found else {}, now)
    if found:
        conn.execute("UPDATE purchase_orders SET shipping = ? WHERE number = ?", (shipping, number))
    else:
        db.insert(conn, "purchase_orders", number=number, vendor_id=invoice["vendor_id"], shipping=shipping)
    units = {line["item"]: line["unit"] for line in rules._lines(conn, invoice["id"])}
    for item, (ordered, price, arrived) in new.items():
        if not conn.execute("UPDATE po_lines SET qty = ?, unit_price = ? WHERE po_number = ? AND item = ?",
                            (ordered, price, number, item)).rowcount:
            db.insert(conn, "po_lines", po_number=number, item=item, unit=units[item], qty=ordered, unit_price=price)
        before, same = _receipts(conn, number, item), _same(arrived, known[item][2])
        if same and not (arrived_on and len(before) == 1):
            continue
        if len(before) > 1:
            raise ValueError(f"{item} came in several deliveries, so what arrived cannot be corrected here.")
        if before and arrived:
            conn.execute("UPDATE receipts SET qty = ?, date = coalesce(?, date) WHERE id = ?",
                         (arrived, arrived_on or None, before[0]["id"]))
        elif before:
            conn.execute("DELETE FROM receipts WHERE id = ?", (before[0]["id"],))
        else:
            db.insert(conn, "receipts", po_number=number, item=item, qty=arrived, date=arrived_on or invoice["date"])


def _receipts(conn, number, item):
    return conn.execute("SELECT id, qty FROM receipts WHERE po_number = ? AND item = ? ORDER BY id", (number, item)).fetchall()


def _same(one, two):
    """Equal as amounts, so 10 is 10.00, but unknown is never 0."""
    if isinstance(one, dict):
        return one.keys() == two.keys() and all(_same(one[key], two[key]) for key in one)
    if isinstance(one, list):
        return all(map(_same, one, two))
    return one == two if "" in (one, two) else db.amount(one) == db.amount(two)


def _open(conn, invoice):
    if conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND decision <> 'escalate'", (invoice["id"],)).fetchone():
        raise ValueError("This bill was decided already, so nothing behind it can be corrected.")


def _log(conn, invoice, number, who, reason, was, now):
    if not reason.strip():
        raise ValueError("Write a short reason, and where you know it from.")
    db.insert(conn, "corrections", vendor_id=invoice["vendor_id"], order_number=number, corrected_by=who.strip(),
              reason=reason.strip(), was=json.dumps(was), now=json.dumps(now))
