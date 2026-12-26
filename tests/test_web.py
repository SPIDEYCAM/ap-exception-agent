import asyncio
import re
from urllib.parse import urlencode

import pytest

from desk import db
from evals import cases
from web import app as site


@pytest.fixture
def visit(tmp_path, monkeypatch):
    monkeypatch.setattr(site, "DATABASE", tmp_path / "web.db")

    def visit(path, form=None, origin="http://localhost", host="localhost"):
        """One request straight to the app. Returns (status, headers, text)."""
        body = urlencode(form, doseq=True).encode() if form is not None else b""
        headers = [(b"host", host.encode()), (b"content-length", str(len(body)).encode()),
                   (b"content-type", b"application/x-www-form-urlencoded")]
        if origin:
            headers.append((b"origin", origin.encode()))
        sent = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "GET" if form is None else "POST", "path": path,
                 "raw_path": path.encode(), "root_path": "", "query_string": b"",
                 "scheme": "http", "server": ("localhost", 80), "client": ("127.0.0.1", 1),
                 "http_version": "1.1", "headers": headers}
        asyncio.run(site.app(scope, receive, send))
        return (sent[0]["status"], dict(sent[0]["headers"]),
                b"".join(m.get("body", b"") for m in sent[1:]).decode())

    return visit


def look(visit, invoice_id):
    return re.search(r'name="seen" value="(\w+)"', visit(f"/invoice/{invoice_id}")[2])[1]


def waiting(number):
    conn = db.connect(site.DATABASE)
    try:
        return conn.execute("SELECT id FROM invoices WHERE number = ? ORDER BY id DESC",
                            (number,)).fetchone()[0]
    finally:
        conn.close()


def decisions(invoice_id):
    conn = db.connect(site.DATABASE)
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT decision, decided_by FROM decisions WHERE invoice_id = ?", (invoice_id,))]
    finally:
        conn.close()


OWN = {"supplier": "Tallow & Wick", "number": "TW-1", "date": "2026-12-01", "order": "PO-1",
       "item": ["Candle", ""], "ordered": ["10", ""], "order_price": ["4.00", ""],
       "arrived": ["8", ""], "billed": ["10", ""], "price": ["4.50", ""],
       "order_shipping": "5", "shipping": "5", "tax": "", "total": "50.00", "who": "ann",
       "channel": ["supplier_email"], "file_date": [""], "body": ["<script>alert(1)</script>"]}


def test_every_page_opens_and_no_answer_is_shown(visit):
    status, headers, front = visit("/")
    assert status == 200 and b"default-src 'none'" in headers[b"content-security-policy"]
    links = re.findall(r'href="/invoice/(\d+)"', front)
    assert len(links) == len(set(links)) > 26
    pages = [visit(f"/invoice/{i}") for i in links]
    assert {status for status, _, _ in pages} == {200}
    everything = front + "".join(text for _, _, text in pages)
    for case in cases.all_cases():
        assert case["title"] not in everything
    assert "evidence_rules" not in everything


def test_a_decision_is_saved_once(visit):
    visit("/")
    bill = waiting("LS-0562")
    form = {"seen": look(visit, bill), "who": "bo", "note": "Priya agreed", "decision": "approve"}
    assert visit(f"/invoice/{bill}", form)[0] == 303
    assert "already" in visit(f"/invoice/{bill}", form)[2] or decisions(bill) == [("approve", "bo")]
    assert decisions(bill) == [("approve", "bo")]
    assert "Approved" in visit(f"/invoice/{bill}")[2]


@pytest.mark.parametrize("change, message", [
    ({"who": ""}, "name"), ({"note": ""}, "reason"), ({"seen": "old"}, "changed"),
    ({"seen": ""}, "changed"), ({"decision": "pay"}, "Choose"), ({"who": "Ann"}, "P16")])
def test_a_refused_decision_keeps_what_was_typed(visit, change, message):
    visit("/")
    bill = waiting("LS-0562")
    form = {"seen": look(visit, bill), "who": "bo", "note": "my reason", "decision": "approve"}
    status, _, text = visit(f"/invoice/{bill}", form | change)
    assert status == 400 and message in text and decisions(bill) == []
    assert "my reason" in text or "note" in change


@pytest.mark.parametrize("origin", [None, "null", "http://evil.example", "http://localhost:9999"])
def test_another_website_cannot_decide_or_add(visit, origin):
    visit("/")
    bill = waiting("LS-0562")
    form = {"seen": look(visit, bill), "who": "bo", "note": "x", "decision": "approve"}
    assert visit(f"/invoice/{bill}", form, origin=origin)[0] == 403
    assert visit("/check", OWN, origin=origin)[0] == 403
    assert decisions(bill) == []


def test_other_host_names_and_huge_posts_are_refused(visit):
    assert visit("/", host="evil.example")[0] == 400
    assert visit("/check", OWN | {"body": ["x" * site.MAX_BODY]})[0] == 413


def test_missing_invoice(visit):
    assert visit("/invoice/99999")[0] == 404
    assert visit("/invoice/99999", {"decision": "approve"})[0] == 404


def test_own_invoice_is_checked_and_its_text_stays_text(visit):
    status, headers, _ = visit("/check", OWN)
    assert status == 303
    text = visit(headers[b"location"].decode())[2]
    assert "It bills for more than arrived." in text
    assert "billed at $4.50" in text
    assert "<script>alert" not in text and "&lt;script&gt;alert" in text
    assert "Tallow &amp; Wick" in visit("/")[2]


@pytest.mark.parametrize("change, message", [
    ({"supplier": " "}, "supplier"), ({"order": "PO-7810"}, "already here"),
    ({"order": "po 7810"}, "already here"), ({"billed": ["ten", ""]}, "ten"),
    ({"billed": ["-1", ""]}, "-1"), ({"item": ["", ""]}, "item name"),
    ({"date": "soon"}, ""), ({"channel": ["boss"]}, "came from"), ({"channel": [""]}, "came from"),
    ({"item": ["Candle", "candle"]}, "one line only"), ({"total": ""}, "total")])
def test_a_bad_invoice_saves_nothing_and_keeps_what_was_typed(visit, change, message):
    visit("/")
    status, _, text = visit("/check", OWN | change)
    assert status == 400 and message in text and "TW-1" in text
    conn = db.connect(site.DATABASE)
    assert not conn.execute("SELECT 1 FROM invoices WHERE number = 'TW-1'").fetchone()
    assert not conn.execute("SELECT 1 FROM vendors WHERE name LIKE 'Tallow%'").fetchone()
    conn.close()


def test_rows_of_uneven_length_are_refused(visit):
    assert visit("/check", OWN | {"price": ["4.50"]})[0] == 400


def test_another_suppliers_order_is_not_shown(visit):
    visit("/")
    conn = db.connect(site.DATABASE)
    bill = waiting("LS-0562")
    conn.execute("UPDATE invoices SET po_number = 'PO-7733', po_key = 'po7733' WHERE id = ?",
                 (bill,))
    conn.commit()
    conn.close()
    text = visit(f"/invoice/{bill}")[2]
    assert "belongs to another supplier" in text and "11.50" not in text
    assert "order allows" not in text
