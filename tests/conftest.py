import pytest

from desk import db, rules


class Shop:
    """One supplier with order PO-1: 100 widgets at $10.00, shipping $20, all received."""

    def __init__(self):
        self.conn = db.connect(":memory:")
        self.count = 0
        self.vendor = self.add("vendors", name="Acme", bank_account="ACC-1")
        self.order("PO-1", self.vendor)

    def add(self, table, **values):
        return db.insert(self.conn, table, **values)

    def order(self, number, vendor, qty="100", price="10.00", received="100", shipping="20"):
        self.add("purchase_orders", number=number, vendor_id=vendor, shipping=shipping)
        self.add("po_lines", po_number=number, item="widget", unit="each", qty=qty,
                 unit_price=price)
        if received is not None:
            self.receive(received, po=number)

    def receive(self, qty, po="PO-1", item="widget"):
        self.add("receipts", po_number=po, item=item, qty=qty, date="2026-01-05")

    def invoice(self, lines=(("widget", "10", "10.00"),), **over):
        """Lines are (item, qty, unit_price[, unit[, amount]]). Totals are computed."""
        self.count += 1
        rows = []
        for item, qty, price, *rest in lines:
            unit = rest[0] if rest else "each"
            amount = rest[1] if len(rest) > 1 else db.amount(qty) * db.amount(price)
            rows.append({"item": item, "unit": unit, "qty": qty, "unit_price": price,
                         "amount": amount})
        subtotal = sum((db.amount(r["amount"]) for r in rows), db.amount("0"))
        head = {"vendor_id": self.vendor, "number": f"N-{self.count}", "po_number": "PO-1",
                "kind": "invoice", "currency": "USD", "date": "2026-01-10",
                "subtotal": subtotal, "tax": "0", "shipping": "0", "uploaded_by": "ann"} | over
        head.setdefault("total", sum(db.amount(head[k]) for k in ("subtotal", "tax", "shipping")))
        invoice_id = self.add("invoices", **head)
        for row in rows:
            self.add("invoice_lines", invoice_id=invoice_id, **row)
        return invoice_id

    def reject(self, invoice_id, decision="reject"):
        self.add("decisions", invoice_id=invoice_id, decision=decision, decided_by="bo")

    def check(self, invoice_id):
        return rules.check(self.conn, invoice_id)

    def fired(self, invoice_id):
        return {f.rule for f in self.check(invoice_id).findings}


@pytest.fixture
def shop():
    return Shop()
