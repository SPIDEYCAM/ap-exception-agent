"""Three-way match: invoice vs purchase order vs goods receipt. No payment is ever approved here."""
from decimal import Decimal

PRICE_TOLERANCE = Decimal("0.02")  # 2%


def D(x):
    return Decimal(str(x))


def investigate(invoice, purchase_orders, receipts, seen_invoices=()):
    """Return a list of exceptions; an empty list means the invoice matched."""
    found = []

    def flag(code, detail):
        found.append({"code": code, "detail": detail})

    key = (invoice["vendor"], invoice["number"].strip().lower())
    if key in {(v, n.strip().lower()) for v, n in seen_invoices}:
        flag("DUPLICATE", f"{invoice['number']} from {invoice['vendor']} was already received")

    po = purchase_orders.get(invoice.get("po"))
    if po is None:
        flag("NO_PO", f"purchase order {invoice.get('po')!r} not found")
        return found
    if po["vendor"] != invoice["vendor"]:
        flag("VENDOR_MISMATCH", f"PO belongs to {po['vendor']}")

    received = receipts.get(invoice["po"], {})
    billed = {}
    for line in invoice["lines"]:
        sku = line["sku"]
        billed[sku] = billed.get(sku, 0) + line["qty"]
        ordered = po["lines"].get(sku)
        if ordered is None:
            flag("NOT_ORDERED", f"{sku} is not on the PO")
            continue
        agreed, charged = D(ordered["unit_price"]), D(line["unit_price"])
        if charged - agreed > agreed * PRICE_TOLERANCE:
            flag("PRICE", f"{sku}: billed {charged}, agreed {agreed}")
    for sku, qty in billed.items():
        if sku in po["lines"] and qty > received.get(sku, 0):
            flag("QUANTITY", f"{sku}: billed {qty}, received {received.get(sku, 0)}")

    total = sum(D(l["unit_price"]) * l["qty"] for l in invoice["lines"])
    if total != D(invoice["total"]):
        flag("TOTAL", f"lines add to {total}, invoice says {invoice['total']}")
    return found
