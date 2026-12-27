"""The evaluation cases in evals/cases/, one JSON file each. Those about GST are in evals/gst/, scored apart."""

import json
from pathlib import Path

from desk import db

CASES = Path(__file__).parent / "cases"
GST = Path(__file__).parent / "gst"


def all_cases(folder=None):
    for path in sorted((folder or CASES).glob("*.json")):
        yield json.loads(path.read_text(encoding="utf-8"))


def load(conn, case):
    """Put a case in an empty database. Returns (invoice to investigate, {document key: id})."""
    vendors = {}
    for vendor in case["vendors"]:
        fields = dict(vendor)
        key = fields.pop("key")
        vendors[key] = db.insert(conn, "vendors", **fields)
    for order in case["orders"]:
        number = order["number"]
        db.insert(conn, "purchase_orders", number=number, vendor_id=vendors[order["vendor"]],
                  shipping=order["shipping"])
        for line in order["lines"]:
            db.insert(conn, "po_lines", po_number=number, **line)
        for receipt in order["receipts"]:
            db.insert(conn, "receipts", po_number=number, **receipt)
    for invoice in case["invoices"]:
        fields = dict(invoice)
        lines, decision = fields.pop("lines"), fields.pop("decision", None)
        fields["vendor_id"] = vendors[fields.pop("vendor")]
        invoice_id = db.insert(conn, "invoices", **fields)
        for line in lines:
            db.insert(conn, "invoice_lines", invoice_id=invoice_id, **line)
        if decision:
            db.insert(conn, "decisions", invoice_id=invoice_id, **decision)
    documents = {}
    for document in case["documents"]:
        fields = dict(document)
        key = fields.pop("key")
        fields["vendor_id"] = vendors[fields.pop("vendor")]
        documents[key] = db.insert(conn, "documents", **fields)
    return invoice_id, documents
