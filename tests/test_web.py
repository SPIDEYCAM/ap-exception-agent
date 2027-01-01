import asyncio
import json
import re
import time
from contextlib import closing
from urllib.parse import urlencode

import pytest

from desk import agent, country, db
from evals import cases
from web import app as site


@pytest.fixture
def visit(tmp_path, monkeypatch):
    monkeypatch.setattr(site, "DATABASE", tmp_path / "web.db")
    monkeypatch.setattr(site, "PEOPLE", {})

    def visit(path, form=None, origin="http://localhost", host="localhost",
              kind="application/x-www-form-urlencoded", cookie=None, person="bo"):
        """One request straight to the app, signed in as `who` in the form, else `person`.

        Returns (status, headers, text)."""
        form = None if form is None else {"books": "US"} | form  # what every page here sends
        body = urlencode(form, doseq=True).encode() if form is not None else b""
        headers = [(b"host", host.encode()), (b"content-length", str(len(body)).encode()),
                   (b"content-type", kind.encode())]
        if origin:
            headers.append((b"origin", origin.encode()))
        if person:
            person = (form or {}).get("who") or person
            site.PEOPLE[person] = [person, time.monotonic()]
            cookie = f"{site.PERSON}={person}" + (f"; {cookie}" if cookie else "")
        if cookie:
            headers.append((b"cookie", cookie.encode()))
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
       "channel": ["supplier_email"], "file_date": ["2026-12-01"], "body": ["<script>alert(1)</script>"]}


def test_every_page_opens_and_no_answer_is_shown(visit):
    status, headers, front = visit("/")
    assert status == 200 and b"default-src 'none'" in headers[b"content-security-policy"]
    links = re.findall(r'href="/invoice/(\d+)"', front.partition('class="lead"')[2])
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
    assert visit(f"/invoice/{bill}", form)[0] == 400  # the same form sent again
    assert decisions(bill) == [("approve", "bo")]
    assert "Approved" in visit(f"/invoice/{bill}")[2]


@pytest.mark.parametrize("change, message", [
    ({"note": ""}, "reason"), ({"seen": "old"}, "changed"),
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
    assert visit("/invoice/99999999999999999999")[0] == 404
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
    ({"supplier": " "}, "supplier"), ({"order": "PO-7810"}, "another supplier"),
    ({"order": "po 7810"}, "We have an order PO-7810"), ({"billed": ["ten", ""]}, "ten"),
    ({"billed": ["-1", ""]}, "-1"), ({"item": ["", ""]}, "item name"),
    ({"billed": ["", ""]}, "billed"), ({"price": ["", ""]}, "billed price"),
    ({"arrived": ["x", ""]}, "arrived"), ({"price": ["4,50", ""]}, "4,50"),
    ({"total": "1.234,56"}, "1.234,56"), ({"total": "45,00"}, "45,00"),
    ({"price": ["0,125", ""]}, "0,125"), ({"billed": ["1e3", ""]}, "1e3"),
    ({"billed": ["1_0", ""]}, "1_0"), ({"billed": ["12,34,567", ""]}, "12,34,567"),
    ({"file_date": [""]}, "date of each file"), ({"date": "soon"}, ""), ({"channel": ["boss"]}, "came from"), ({"channel": [""]}, "came from"),
    ({"item": ["Candle", "candle"]}, "one line only"), ({"total": ""}, "total")])
def test_a_bad_invoice_saves_nothing_and_keeps_what_was_typed(visit, change, message):
    visit("/")
    status, _, text = visit("/check", OWN | change)
    assert status == 400 and message in text and "TW-1" in text
    conn = db.connect(site.DATABASE)
    assert not conn.execute("SELECT 1 FROM invoices WHERE number = 'TW-1'").fetchone()
    assert not conn.execute("SELECT 1 FROM vendors WHERE name LIKE 'Tallow%'").fetchone()
    conn.close()


NOT_OURS = {"ordered": ["", ""], "order_price": ["", ""], "arrived": ["", ""], "order_shipping": ""}


def test_a_second_bill_on_a_known_order_is_checked_against_it(visit):
    right = {"arrived": ["10", ""], "price": ["4.00", ""], "total": "45.00"}
    visit("/check", OWN | right | {"billed": ["4", ""], "shipping": "0", "tax": "0", "total": "16.00"})
    more = OWN | NOT_OURS | {"number": "TW-2", "price": ["4.00", ""], "shipping": "0", "tax": "0"}
    status, headers, _ = visit("/check", more | {"billed": ["6", ""], "total": "24.00"})
    assert status == 303
    text = visit(headers[b"location"].decode())[2]
    assert "We have no order" not in text and "bills for more than" not in text and "Ordered" in text
    status, headers, _ = visit("/check", more | {"number": "TW-3", "billed": ["11", ""], "total": "44.00"})
    assert "It bills for more than" in visit(headers[b"location"].decode())[2]
    for typed in ({"ordered": ["10", ""]}, {"arrived": ["2", ""]}, {"order_shipping": "5"}):
        status, _, text = visit("/check", more | typed | {"number": "TW-4", "billed": ["1", ""], "total": "4.00"})
        assert status == 400 and "leave ordered" in text and "import the delivery" in text and "Use another order number" not in text


def test_the_same_bill_again_is_saved_flagged_and_linked(visit):
    first = visit("/check", OWN | {"bank": "ACC-1", "bank_on_file": "ACC-1"})[1][b"location"].decode()
    # A copy may carry a changed bank account, so it is never turned away.
    status, headers, _ = visit("/check", OWN | NOT_OURS | {"bank": "ACC-9", "body": ["we changed our bank"]})
    assert status == 303 and headers[b"location"].decode() != first
    text = visit(headers[b"location"].decode())[2]
    assert "This exact invoice is already here." in text and f'href="{first}"' in text
    assert "bank" in re.search(r"<h1>(.*?)</h1>", text)[1] and "we changed our bank" in text
    assert "Open the other copy" not in visit(first)[2]


def test_a_bill_on_a_known_order_takes_the_unit_of_the_order(visit):
    visit("/")
    conn = db.connect(site.DATABASE)
    line = conn.execute("""SELECT v.name, l.* FROM po_lines l JOIN purchase_orders p ON p.number = l.po_number
        JOIN vendors v ON v.id = p.vendor_id WHERE l.unit <> 'each' AND l.po_number = 'PO-7810'""").fetchone()
    conn.close()
    headers = visit("/check", OWN | NOT_OURS | {
        "supplier": line["name"], "number": "NEW-1", "order": line["po_number"], "item": [line["item"], ""], "billed": ["1", ""],
        "price": [line["unit_price"], ""], "shipping": "0", "tax": "0", "total": line["unit_price"]})[1]
    text = visit(headers[b"location"].decode())[2]
    assert "different unit" not in text and "No matching order line" not in text
    assert f"Ordered by the {line['unit']}" in text
    assert "count in the same unit" in visit("/check")[2]


def test_a_clean_typed_bill_says_to_compare_the_unit_and_never_that_everything_matches(visit):
    # The form never asks for the unit, so no check can have compared it.
    clean = OWN | {"arrived": ["10", ""], "billed": ["4", ""], "price": ["4.00", ""], "shipping": "0", "tax": "0",
                   "total": "16.00", "bank": "ACC-1", "bank_on_file": "ACC-1"}
    visit("/check", clean)
    headers = visit("/check", clean | NOT_OURS | {"number": "TW-2", "billed": ["6", ""], "total": "24.00", "bank_on_file": ""})[1]
    text = visit(headers[b"location"].decode())[2]
    assert re.search(r"<h1>(.*?)</h1>", text)[1] == "No check found a difference that matters."
    assert "We count these as single items. Check that the order and the bill do too." in text
    assert "verything matches" not in text and "verything matches" not in visit("/")[2]


def test_goods_can_have_arrived_before_the_date_of_the_bill(visit):
    def arrived(number, **more):
        status, _, page = visit("/check", OWN | {"number": number, "order": f"PO-{number}"} | more)
        with closing(db.connect(site.DATABASE)) as conn:
            return status, page, [row[0] for row in conn.execute("SELECT date FROM receipts WHERE po_number = ?", (f"PO-{number}",))]
    assert arrived("D-1", arrived_on="2026-11-20")[2] == ["2026-11-20"]
    assert arrived("D-2")[2] == ["2026-12-01"]  # unknown: the date of the bill, which trusts fewer notes
    assert "but not how many" in arrived("D-4", arrived_on="2026-11-20", arrived=["", ""])[1]
    status, page, saved = arrived("D-3", arrived_on="soon")
    assert status == 400 and saved == [] and 'name="arrived_on"' in page


def test_another_suppliers_order_is_named_as_such(visit):
    visit("/")
    text = visit("/check", OWN | {"order": "PO-7810"})[2]
    assert "another supplier" in text and "Import" not in re.search(r'role="alert">(.*?)</p>', text)[1]
    conn = db.connect(site.DATABASE)
    line = conn.execute("SELECT item, unit FROM po_lines WHERE po_number = 'PO-7810' AND unit <> 'each'").fetchone()
    status, headers, _ = visit("/check", OWN | NOT_OURS | {"order": "PO-7810", "item": [line["item"], ""]})
    # Not even the unit of their order may reach this supplier's bill, which the model reads.
    assert conn.execute("SELECT DISTINCT unit FROM invoice_lines WHERE invoice_id = ?",
                        (headers[b"location"].decode().split("/")[-1],)).fetchone()[0] == "each"
    conn.close()
    assert status == 303 and "belongs to another supplier" in visit(headers[b"location"].decode())[2]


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


def test_thousands_separators_are_understood(visit):
    form = OWN | {"price": ["1,234.50", ""], "tax": "0", "total": "$12,345.00"}
    status, headers, _ = visit("/check", form)
    assert status == 303
    text = visit(headers[b"location"].decode())[2]
    assert "$12,345.00" in text and "$1,234.50" in text


def test_only_plain_forms_are_accepted(visit):
    assert visit("/check", OWN, kind="multipart/form-data; boundary=x")[0] == 415


@pytest.mark.parametrize("change", ["file", "escalation", "delivery note"])
def test_an_old_page_cannot_decide_after_anything_on_it_changed(visit, change):
    visit("/")
    bill = waiting("LS-0562")
    form = {"seen": look(visit, bill), "who": "bo", "note": "fine", "decision": "approve"}
    conn = db.connect(site.DATABASE)
    if change == "file":
        vendor = conn.execute("SELECT vendor_id FROM invoices WHERE id = ?", (bill,)).fetchone()[0]
        db.insert(conn, "documents", vendor_id=vendor, channel="internal_email", sender="x",
                  date="2026-12-01", subject="Stop", body="Do not pay this")
    elif change == "escalation":
        db.insert(conn, "decisions", invoice_id=bill, decision="escalate", decided_by="cy",
                  note="do not approve")
    else:
        db.insert(conn, "receipts", po_number="PO-7810", item="Smoked sea salt, 500g tub",
                  qty="1", date="2026-12-01")
    conn.commit()
    conn.close()
    status, _, text = visit(f"/invoice/{bill}", form)
    assert status == 400 and "changed" in text
    assert ("approve", "bo") not in decisions(bill)


def compared(shop, invoice_id):
    invoice = shop.conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    return site.comparison(shop.conn, invoice, shop.check(invoice_id))[1]


def agrees_with_the_rules(shop, invoice_id):
    """Every bar shows the numbers P11 used, and is red only if a quantity rule fired."""
    found = {f.item: f for f in shop.check(invoice_id).findings if f.rule == "P11"}
    over = {f.item for f in shop.check(invoice_id).findings if f.rule in ("P11", "P12")}
    rows = [row for row in compared(shop, invoice_id) if row.get("bars")]
    assert {row["item"] for row in rows if row["over"]} == over
    for row in rows:
        if row["item"] in found:
            assert row["before"] + row["billed"] == found[row["item"]].actual
            assert row["arrived"] == found[row["item"]].expected
    return rows


def test_two_lines_for_one_item_share_one_bar(shop):
    shop.order("PO-5", shop.vendor, received="10")
    bill = shop.invoice([("widget", "6", "10.00"), ("Widget", "6", "10.00")], po_number="PO-5")
    [row] = agrees_with_the_rules(shop, bill)
    assert (row["billed"], row["over"]) == (12, True)


def test_a_credit_note_is_not_drawn_as_another_bill(shop):
    shop.invoice([("widget", "10", "10.00")])
    credit = shop.invoice([("widget", "4", "10.00")], kind="credit_note")
    assert shop.fired(credit) == set()
    [row] = compared(shop, credit)
    assert not row["bars"] and not row["over"]


def test_items_that_differ_only_in_capitals_stay_apart(shop):
    for name in ("Bolt", "BOLT"):
        shop.add("po_lines", po_number="PO-1", item=name, unit="each", qty="10", unit_price="1.00")
        shop.receive("10", item=name)
    shop.invoice([("Bolt", "10", "1.00")])
    second = shop.invoice([("BOLT", "10", "1.00")])
    [row] = agrees_with_the_rules(shop, second)
    assert (row["before"], row["over"]) == (0, False)


@pytest.mark.parametrize("ending", ["waiting", "rejected"])
def test_earlier_bills_count_as_the_rules_count_them(shop, ending):
    shop.order("PO-5", shop.vendor, received="10")
    first = shop.invoice([("widget", "10", "10.00")], po_number="PO-5")
    if ending == "rejected":
        shop.reject(first)
    [row] = agrees_with_the_rules(shop, shop.invoice([("widget", "5", "10.00")], po_number="PO-5"))
    assert row["before"] == (10 if ending == "waiting" else 0)


def test_a_small_price_difference_is_shown_but_not_red(shop):
    [row] = agrees_with_the_rules(shop, shop.invoice([("widget", "10", "10.01")]))
    assert row["price_differs"] and not row["price_failed"]


def test_different_units_are_never_drawn_on_one_scale(shop):
    [row] = compared(shop, shop.invoice([("widget", "10", "10.00", "case")]))
    assert not row["bars"] and row["unit"] == "case" and row["order_unit"] == "each"


def test_every_example_agrees_with_the_rules(visit, shop):
    visit("/")
    shop.conn = db.connect(site.DATABASE)
    ids = [row[0] for row in shop.conn.execute("SELECT id FROM invoices")]
    assert sum(len(agrees_with_the_rules(shop, i)) for i in ids) > 30
    shop.conn.close()


def test_other_currencies_do_not_get_a_dollar_sign(visit):
    visit("/")
    bill = waiting("LS-0562")
    conn = db.connect(site.DATABASE)
    conn.execute("UPDATE invoices SET currency = 'EUR' WHERE id = ?", (bill,))
    conn.commit()
    conn.close()
    assert "€398.30" in visit("/")[2] and "CHF 1.00" == site.cash("1", "CHF")
    assert site.cash("1", "NZD") == "NZ$1.00"
    text = visit(f"/invoice/{bill}")[2]
    assert "€398.30" in text and "billed at €9.85" in text and "$398.30</dd>" not in text


def test_more_than_ordered_is_red_even_when_it_all_arrived(shop):
    shop.order("PO-5", shop.vendor, qty="100", received="300")
    bill = shop.invoice([("widget", "120", "10.00")], po_number="PO-5")
    assert shop.fired(bill) == {"P12"}
    [row] = agrees_with_the_rules(shop, bill)
    assert row["over"]


def credit_shown(shop, credit):
    """What the page says is left after this credit, which must be what P14 worked out."""
    [row] = compared(shop, credit)
    return row["before"] - row["credited"] - row["billed"]


def test_a_credit_note_ignores_another_suppliers_bill(shop):
    other = shop.add("vendors", name="Other", bank_account="ACC-2")
    shop.invoice([("widget", "10", "10.00")], vendor_id=other)
    credit = shop.invoice([("widget", "5", "10.00")], kind="credit_note")
    [finding] = [f for f in shop.check(credit).findings if f.item]
    assert (finding.rule, finding.actual) == ("P14", credit_shown(shop, credit)) == ("P14", -5)


@pytest.mark.parametrize("approved", [True, False])
def test_a_credit_note_shows_earlier_credits(shop, approved):
    shop.invoice([("widget", "10", "10.00")])
    first = shop.invoice([("widget", "8", "10.00")], kind="credit_note")
    if approved:
        shop.reject(first, "approve")
    credit = shop.invoice([("widget", "6", "10.00")], kind="credit_note")
    [finding] = [f for f in shop.check(credit).findings if f.item]
    assert (finding.rule, finding.actual) == ("P14", credit_shown(shop, credit)) == ("P14", -4)


def test_an_approved_credit_is_shown_on_a_later_bill(shop):
    shop.order("PO-5", shop.vendor, qty="10", received="15")
    on_5 = {"po_number": "PO-5"}
    shop.invoice([("widget", "10", "10.00")], **on_5)
    shop.reject(shop.invoice([("widget", "5", "10.00")], kind="credit_note", **on_5), "approve")
    [row] = agrees_with_the_rules(shop, shop.invoice([("widget", "5", "10.00")], **on_5))
    assert (row["before"], row["billed"], row["credited"], row["over"]) == (10, 5, 5, False)


@pytest.fixture
def thinks(monkeypatch):
    """thinks(case id) makes the model give that case's right answer."""
    def go(case_id):
        label = next(c for c in cases.all_cases() if c["id"] == case_id)["label"]

        def one_call(conn, invoice_id):
            files = agent.files(conn, invoice_id)
            quotes = [{"file": n, "text": e["quote"]} for e in label["evidence"]
                      for n, row in files.items() if e["quote"] in row["body"]][:4]
            said = {"reason": "Because <b>it</b> says so.", "action": label["actions"][0],
                    "ask": (label["missing"] or {"ask": "none"})["ask"], "order": label["order"] or "",
                    "quotes": quotes,
                    "accepted": [{"item": a["item"], "quantity": float(a["qty"]),
                                  "unit_price": float(a["unit_price"])} for a in label["accepted"] or ()]}
            return real(conn, invoice_id, lambda *a, **k: {"content": json.dumps(said)})

        monkeypatch.setattr(site.agent, "one_call", one_call)
        monkeypatch.setattr(site.model, "ready", lambda: True)
    real = agent.one_call
    return go


def ticks(page):
    return re.findall(r'name="confirmed" value="([\d:]+)"', page)


def test_a_payment_needs_the_email_read_and_ticked(visit, thinks):
    visit("/")
    bill, path = waiting("RC-8817"), f"/invoice/{waiting('RC-8817')}"  # case 002, 90 of 100 arrived
    thinks("002")
    assert "Ask the AI" in visit(path)[2]
    status, headers, _ = visit(path + "/ask", {})
    assert (status, headers[b"location"]) == (303, f"{path}#advice".encode())
    page = visit(path)[2]
    assert "Pay $1,680.00, not the full $1,860.00" in page and ">Approve $1,680.00<" in page
    assert "Because &lt;b&gt;it&lt;/b&gt;" in page and "<mark>90 cases received" in page
    assert "Our side has files from that day or later" in page
    form = {"decision": "approve", "who": "Dee", "note": "ok", "seen": look(visit, bill)}
    status, _, page = visit(path, form)
    assert status == 400 and "tick that it says so" in page and decisions(bill) == []
    status, *_ = visit(path, form | {"confirmed": ticks(page)})
    assert status == 303 and decisions(bill) == [("approve", "Dee")]
    assert "Approved for $1,680.00" in visit(path)[2].replace("</b>", "").replace("<b>", "")


UNKNOWN = {"ordered": ["", ""], "order_price": ["", ""], "arrived": ["", ""], "order_shipping": ""}


def rules_fired(number):
    with closing(db.connect(site.DATABASE)) as conn:
        return {f.rule for f in site.rules.check(conn, waiting(number)).findings}


def test_an_order_we_do_not_know_is_not_an_order_for_nothing(visit):
    assert visit("/check", OWN | UNKNOWN)[0] == 303
    assert rules_fired("TW-1") == {"P6"}
    page = visit(f"/invoice/{waiting('TW-1')}")[2]
    assert "We have no order with this number." in page and "more than we ordered" not in page
    with closing(db.connect(site.DATABASE)) as conn:
        assert not conn.execute("SELECT 1 FROM purchase_orders WHERE number = 'PO-1'").fetchone()


def test_no_delivery_on_record_is_not_a_short_delivery(visit):
    visit("/check", OWN | {"arrived": ["", ""], "price": ["4.00", ""], "total": "45.00"})
    assert rules_fired("TW-1") == {"P11"}
    page = visit(f"/invoice/{waiting('TW-1')}")[2]
    assert "No delivery is recorded for some of these goods." in page and "It bills for more than arrived." not in page
    assert "Not recorded" in page
    assert "No delivery recorded" in visit("/")[2]


ORDER, DELIVERY = "for every item, with 0 if you did not order it", "are kept with the order"


@pytest.mark.parametrize("change, message", [
    ({"ordered": ["", ""]}, ORDER), ({"order_price": ["", ""]}, ORDER),  # half of an order line
    ({"item": ["Candle", "Wick"], "ordered": ["10", ""], "order_price": ["4.00", ""], "arrived": ["8", ""],
      "billed": ["10", "1"], "price": ["4.50", "0"]}, ORDER),  # one line known and one not
    (UNKNOWN | {"arrived": ["8", ""]}, DELIVERY), (UNKNOWN | {"order_shipping": "5"}, DELIVERY),
    ({"order_shipping": ""}, "Fill in Shipping agreed"),
    ({"order_shipping": "", "shipping": "", "total": "45.00"}, "Fill in Shipping agreed"),  # a later bill may have shipping
    ({"shipping": ""}, "or shipping billed is blank"), ({"total": "54.00"}, "or shipping billed is blank"),  # the tax is blank
    ({"billed": ["0", ""], "arrived": ["", ""], "total": "5.00"}, "bills 0")])  # nothing billed would match anything
def test_a_half_known_order_is_asked_about_and_never_read_as_zero(visit, change, message):
    status, _, page = visit("/check", OWN | change)
    assert status == 400 and message in page
    with closing(db.connect(site.DATABASE)) as conn:
        assert not conn.execute("SELECT 1 FROM invoices WHERE number = 'TW-1'").fetchone()


def test_a_typed_zero_is_a_count_of_nothing_and_not_a_missing_record(visit):
    visit("/check", OWN | {"arrived": ["0", ""], "price": ["4.00", ""], "total": "45.00"})
    page = visit(f"/invoice/{waiting('TW-1')}")[2]
    assert "It bills for more than arrived." in page and "Not recorded" not in page and "No delivery is recorded" not in page


def test_an_unknown_bank_account_is_not_a_changed_one_but_still_goes_to_a_person(visit):
    def why(number):
        with closing(db.connect(site.DATABASE)) as conn:
            assert site.rules.check(conn, waiting(number)).outcome == "escalate"
        return visit(f"/invoice/{waiting(number)}")[2]

    unknown, changed = "We have no bank account on file for this supplier", "The bank details are not the ones we have on file."
    visit("/check", OWN | {"bank": "ACC-1"})
    page = why("TW-1")
    assert unknown in page and changed not in page and "Bank details not on file" in visit("/")[2]
    # Adding one later would quietly clear the warning on the first bill, so it is refused.
    status, _, page = visit("/check", OWN | {"number": "TW-2", "order": "PO-2", "bank": "ACC-1", "bank_on_file": "ACC-1"})
    assert status == 400 and "cannot be changed here" in page and unknown in why("TW-1")


def test_the_form_says_what_a_pdf_never_fills_in(visit):
    page = visit("/check")[2]
    assert "It never fills in what you ordered or what arrived" in page
    assert page.count("From your own records, not from this bill") == 1


def test_when_a_bill_adds_gst_the_tick_asks_about_it_and_is_saved(visit, monkeypatch):
    with closing(site.open_people()) as conn, conn:
        country.choose(conn, "IN")
    said = "The candle is now ₹4.50 each"
    visit("/check", OWN | {"books": "IN", "arrived": ["10", ""], "tax": "9", "total": "59.00", "bank": "A1",
                           "bank_on_file": "A1", "channel": ["contract"], "body": [said]})
    with closing(site.open_database()) as conn:
        bill, file = conn.execute("SELECT i.id, d.id FROM invoices i JOIN documents d ON d.vendor_id = i.vendor_id "
                                  "WHERE i.number = 'TW-1'").fetchone()
    answer = {"reason": "Agreed.", "action": "approve", "ask": "none", "order": "", "accepted": [],
              "quotes": [{"file": file, "text": said}]}
    real = agent.one_call
    monkeypatch.setattr(site.agent, "one_call",
                        lambda conn, n: real(conn, n, lambda *a, **k: {"content": json.dumps(answer)}))
    monkeypatch.setattr(site.model, "ready", lambda: True)
    path, asks = f"/invoice/{bill}", "before GST, which this bill adds on top"
    visit(path + "/ask", {"books": "IN"})
    page = visit(path)[2]
    assert asks in page
    form = {"decision": "approve", "who": "Dee", "note": "ok", "seen": look(visit, bill)}
    assert visit(path, form)[0] == 400 and decisions_in(bill) == []
    assert visit(path, form | {"confirmed": ticks(page)})[0] == 303
    [(decision, note)] = decisions_in(bill)
    assert decision == "approve" and asks in note


def decisions_in(bill):
    with closing(site.open_database()) as conn:
        return [tuple(r) for r in conn.execute("SELECT decision, note FROM decisions WHERE invoice_id = ?", (bill,))]


def test_advice_that_arrives_after_the_page_was_opened_blocks_the_decision(visit, thinks):
    visit("/")
    bill = waiting("RC-8817")
    old = look(visit, bill)
    thinks("002")
    visit(f"/invoice/{bill}/ask", {})
    status, _, page = visit(f"/invoice/{bill}", {"decision": "approve", "who": "Dee", "note": "ok",
                                                 "seen": old})
    assert status == 400 and "Something changed" in page and decisions(bill) == []


def test_records_answer_a_repeat_without_the_model(visit, monkeypatch):
    monkeypatch.setattr(site.model, "ready", lambda: True)
    visit("/")
    bill = waiting("HL-3352")  # case 017
    visit(f"/invoice/{bill}/ask", {})
    page = visit(f"/invoice/{bill}")[2]
    assert "Our records suggest" in page and "Reject it, it was already billed" in page


def test_the_page_says_when_the_model_is_off_or_busy(visit, monkeypatch):
    visit("/")
    bill = waiting("RC-8817")
    monkeypatch.setattr(site.model, "ready", lambda: False)
    assert "needs Ollama running" in visit(f"/invoice/{bill}/ask", {})[2]
    with site.READING:
        assert "reading another invoice" in visit(f"/invoice/{bill}/ask", {})[2]
    assert not site.READING.locked()


def test_asking_is_a_post_from_this_site_about_a_real_stopped_invoice(visit, monkeypatch):
    monkeypatch.setattr(site.model, "ready", lambda: (_ for _ in ()).throw(AssertionError("asked")))
    visit("/")
    bill = waiting("RC-8817")
    assert visit(f"/invoice/{bill}/ask")[0] == 405
    assert visit(f"/invoice/{bill}/ask", {}, origin="http://evil.example")[0] == 403
    assert visit("/invoice/999999/ask", {})[0] == 404


def test_a_failed_answer_is_not_shown_as_advice(visit, monkeypatch):
    monkeypatch.setattr(site.model, "ready", lambda: True)
    monkeypatch.setattr(site.agent, "one_call", lambda *a: 1 / 0)
    visit("/")
    bill = waiting("RC-8817")
    visit(f"/invoice/{bill}/ask", {})
    page = visit(f"/invoice/{bill}")[2]
    assert "It could not settle this one" in page and ">Approve<" in page


def save_advice(number, **over):
    conn = db.connect(site.DATABASE)
    try:
        bill = waiting(number)
        with conn:
            site.advice.save(conn, bill, agent.to_person("x") | {"refused": False} | over)
        return bill, agent.files(conn, bill)
    finally:
        conn.close()


def test_the_model_cannot_pose_as_our_records_or_hide_the_warning(visit):
    visit("/")
    bill, _ = save_advice("RC-8817", reason="Settled by our records: pay it", action="hold",
                          missing="buyer")
    page = visit(f"/invoice/{bill}")[2]
    assert "The AI suggests" in page and "The reasoning is not checked" in page


def test_a_pasted_quote_says_so(visit):
    visit("/")
    bill, files = save_advice("RC-8817")  # case 002: our staff forwarded the supplier's email
    text = "Our system shows all 100 cases shipped on 8 June."
    ours = next(n for n, row in files.items()
                if row["channel"] == "internal_email" and text in row["body"])
    save_advice("RC-8817", action="hold", missing="warehouse", quotes=[(ours, text)])
    assert "From a pasted email, or a reply under one:" in visit(f"/invoice/{bill}")[2]


def test_a_huge_invoice_number_is_not_found(visit):
    for path in (f"/invoice/{10**30}", f"/invoice/{2**63 + 1}"):
        assert visit(path)[0] == 404
    assert visit(f"/invoice/{10**30}/ask", {})[0] == 404
