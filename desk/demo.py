"""A few hand-written invoices, one per kind of problem. Every name and number is invented."""

from desk import db


def fill(conn):
    bolts = db.insert(conn, "vendors", name="Northside Fasteners", bank_account="ACC-1001")
    paint = db.insert(conn, "vendors", name="Harbor Paint Supply", bank_account="ACC-2002")
    for number, vendor, item, unit, qty, price, shipping, received in [
            ("PO-101", bolts, "Hex bolt M8", "box", "100", "10.00", "20", "90"),
            ("PO-102", bolts, "Steel washer", "box", "40", "5.00", "0", "40"),
            ("PO-201", paint, "White primer", "can", "50", "24.00", "35", "50"),
            ("PO-202", paint, "Blue enamel", "can", "30", "31.00", "0", "30")]:
        db.insert(conn, "purchase_orders", number=number, vendor_id=vendor, shipping=shipping)
        db.insert(conn, "po_lines", po_number=number, item=item, unit=unit, qty=qty,
                  unit_price=price)
        db.insert(conn, "receipts", po_number=number, item=item, qty=received, date="2026-03-02")

    def bill(vendor, number, po, day, item, unit, qty, price, shipping="0", **extra):
        amount = db.amount(qty) * db.amount(price)
        invoice = db.insert(conn, "invoices", vendor_id=vendor, number=number, po_number=po,
                            kind="invoice", currency="USD", date=day, subtotal=amount, tax="0",
                            shipping=shipping, total=amount + db.amount(shipping),
                            uploaded_by="ann", **extra)
        db.insert(conn, "invoice_lines", invoice_id=invoice, item=item, unit=unit, qty=qty,
                  unit_price=price, amount=amount)

    bill(bolts, "NF-5001", "PO-102", "2026-03-05", "Steel washer", "box", "40", "5.00",
         discount_percent="2", discount_days=10)
    bill(bolts, "NF-5002", "PO-101", "2026-03-06", "Hex bolt M8", "box", "100", "12.00", "20")
    bill(bolts, "NF-5001", "PO-102", "2026-03-20", "Steel washer", "box", "40", "5.00")
    bill(paint, "HP-0310", "PO-201", "2026-03-10", "White primer", "can", "50", "24.00", "35",
         bank_account="ACC-9999")
    bill(paint, "HP-0311", None, "2026-03-11", "Blue enamel", "can", "30", "31.00")
    bill(paint, "HP-0498", "PO-202", "2026-05-02", "Blue enamel", "can", "30", "31.00")
