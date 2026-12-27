import sqlite3

import pytest

from desk import advice, db, demo, evidence, rules
from desk.decide import decide


@pytest.fixture
def conn():
    conn = db.connect(":memory:")
    demo.fill(conn)
    conn.commit()
    return conn


def act(conn, invoice_id, decision, who="bo", note="checked", seen=None):
    decide(conn, invoice_id, decision, who, note, seen or rules.check(conn, invoice_id))


def test_demo_shows_each_outcome(conn):
    assert [rules.check(conn, i).outcome for i in range(1, 7)] == [
        "matched", "investigate", "reject_duplicate", "escalate", "investigate", "investigate"]


@pytest.mark.parametrize("args, message", [
    ((1, "approve", " "), "name"),
    ((1, "approve", "Ann "), "P16"),
    ((2, "approve", "bo", " "), "reason"),
    ((1, "reject", "bo", ""), "reason"),
    ((1, "reject", "bo", "x" * 1001), "1,000"),
])
def test_refused_decisions_save_nothing(conn, args, message):
    with pytest.raises(ValueError, match=message):
        act(conn, *args)
    assert conn.execute("SELECT count(*) FROM decisions").fetchone()[0] == 0


@pytest.fixture
def large(conn):
    """Invoice 1 at the P17 limit, and what the decisions table then says about it."""
    conn.execute("UPDATE invoices SET total = '5000', subtotal = '5000' WHERE id = 1")
    conn.execute("UPDATE invoice_lines SET unit_price = '125', amount = '5000' WHERE invoice_id = 1")
    conn.execute("UPDATE po_lines SET unit_price = '125' WHERE po_number = 'PO-102'")
    conn.commit()
    assert rules.check(conn, 1).outcome == "matched"
    return lambda: [tuple(r) for r in conn.execute(
        "SELECT decision, decided_by, amount FROM decisions ORDER BY id")]


def test_large_total_needs_two_different_people(conn, large):
    act(conn, 1, "approve", "bo")
    first = ("escalate", "bo", "5000")  # still open, so every rule still sees a waiting invoice
    assert large() == [first]
    for who in ("Bo ", "BO"):
        with pytest.raises(ValueError, match="P17"):
            act(conn, 1, "approve", who)
    with pytest.raises(ValueError, match="P16"):
        act(conn, 1, "approve", "ann")
    act(conn, 1, "approve", "cy")
    assert large() == [first, ("approve", "cy", "5000")]


@pytest.mark.parametrize("change", ["file", "receipt", "doubt"])
def test_a_first_approval_lapses_when_anything_changes(conn, large, change):
    act(conn, 1, "approve", "bo")
    if change == "file":
        db.insert(conn, "documents", vendor_id=1, channel="internal_email", sender="x",
                  date="2026-03-09", subject="Stop", body="Do not pay NF-5001.")
    elif change == "receipt":
        db.insert(conn, "receipts", po_number="PO-102", item="Steel washer", qty="1", date="2026-03-09")
    else:
        act(conn, 1, "escalate", "bo", "I am no longer sure")
    conn.commit()
    act(conn, 1, "approve", "cy")
    assert large()[-1] == ("escalate", "cy", "5000")  # counts as a new first approval
    act(conn, 1, "approve", "bo")
    assert large()[-1] == ("approve", "bo", "5000")


def test_a_first_approval_of_another_amount_does_not_count(conn, large):
    act(conn, 1, "approve", "bo")
    conn.execute("DROP TRIGGER decisions_no_update")
    conn.execute("UPDATE decisions SET amount = '4000'")
    conn.commit()
    act(conn, 1, "approve", "bo")
    assert large()[-1] == ("escalate", "bo", "5000")


def test_a_database_from_before_second_approvals_still_opens(tmp_path):
    old = sqlite3.connect(tmp_path / "old.db")
    old.executescript("""CREATE TABLE decisions (id INTEGER PRIMARY KEY, invoice_id INTEGER NOT NULL,
        decision TEXT NOT NULL, decided_by TEXT NOT NULL, at TEXT, note TEXT);
        INSERT INTO decisions VALUES (1, 1, 'escalate', 'bo', '2026-01-01', 'x');""")
    old.close()
    row = db.connect(tmp_path / "old.db").execute("SELECT * FROM decisions").fetchone()
    assert row["amount"] is row["basis"] is None


def test_first_decision_wins_and_changes_are_noticed(conn):
    act(conn, 1, "approve", note="")
    with pytest.raises(ValueError, match="already"):
        act(conn, 1, "reject")
    before = rules.check(conn, 6)
    act(conn, 5, "reject")  # invoice 6 was only flagged because of invoice 5
    with pytest.raises(ValueError, match="changed"):
        act(conn, 6, "approve", seen=before)
    act(conn, 6, "approve")


def test_a_result_for_one_invoice_cannot_approve_another(conn):
    conn.execute("UPDATE invoices SET discount_percent = NULL, discount_days = NULL")
    conn.commit()
    act(conn, 5, "reject")  # leaves 1 and 6 both clean, with nothing else to tell them apart
    seen = rules.check(conn, 1)
    assert (seen.outcome, seen.findings, seen.notes) == ("matched", [], [])
    assert rules.check(conn, 6).outcome == "matched"
    with pytest.raises(ValueError, match="changed"):
        act(conn, 6, "approve", seen=seen)


def settle(shop, bill, order="PO-1", amount="100.00", who="bo", confirm=True):
    """Approve a bill on a saved recommendation that names its real order."""
    advice.save(shop.conn, bill, {"action": "approve", "amount": amount, "missing": None, "reason": "r", "order": order,
                                  "quotes": [], "claims": [{"file": 1, "quote": "q", "says": "s"}]})
    shop.conn.commit()
    advised = advice.latest(shop.conn, bill)
    decide(shop.conn, bill, "approve", who, "ok", shop.check(bill), advised, advised["ticks"] if confirm else ())


def test_a_bill_settled_on_its_real_order_counts_there(shop):
    first = shop.invoice(po_number=None)
    assert shop.fired(shop.invoice(number="B-1", date="2026-03-01")) == {"P19"}
    settle(shop, first)
    assert shop.conn.execute("SELECT order_number FROM decisions").fetchone()[0] == "PO-1"
    assert shop.fired(first) == {"P6"}  # the record itself is not changed
    assert shop.check(shop.invoice(number="C-1", date="2026-05-01")).outcome == "matched"  # room for 80 more
    assert shop.fired(shop.invoice(number="D-1", date="2026-07-01", lines=[("widget", "85", "10.00")])) == {"P11", "P12"}


def test_the_same_goods_again_are_caught_after_the_first_bill_is_settled(shop):
    first = shop.invoice(po_number="WRONG", lines=[("widget", "100", "10.00")], shipping="20")
    settle(shop, first, amount="1020.00")
    again = shop.invoice(number="Z-9", date="2026-01-20", lines=[("widget", "100", "10.00")], shipping="20")
    assert shop.fired(again) == {"P3", "P11", "P12", "P13"}


def test_an_order_is_saved_only_when_it_was_missing_and_confirmed(shop):
    plain = shop.invoice()
    settle(shop, plain, order="PO-9")
    missing = shop.invoice(number="M-1", po_number=None)
    with pytest.raises(ValueError, match="tick"):
        settle(shop, missing, confirm=False)
    decide(shop.conn, missing, "approve", "bo", "I know this one", shop.check(missing), advice.latest(shop.conn, missing),
           advice.latest(shop.conn, missing)["ticks"])
    assert [row[0] for row in shop.conn.execute("SELECT order_number FROM decisions ORDER BY id")] == [None, "PO-1"]


def test_a_settled_bill_leaves_a_rivals_order_alone(shop):
    rival = shop.add("vendors", name="Rival", bank_account="ACC-2")
    shop.order("PO-2", rival)
    bill = shop.invoice(po_number="PO-2", lines=[("widget", "100", "10.00")])  # names the rival's order by mistake
    theirs = shop.invoice(vendor_id=rival, po_number="PO-2", lines=[("widget", "100", "10.00")])
    assert {"P11", "P12"} <= shop.fired(theirs)
    settle(shop, bill, amount="1000.00")
    assert shop.check(theirs).outcome == "matched"
    assert {"P11", "P12"} <= shop.fired(shop.invoice(date="2026-06-01"))  # it counts on PO-1 now


@pytest.mark.parametrize("received", ["25", "15"])
def test_records_do_not_settle_similar_bills_when_a_settled_one_is_on_the_order_too(shop, received):
    shop.order("PO-3", shop.vendor, received=received)
    first = shop.invoice(po_number=None, lines=[("widget", "5", "10.00")])
    settle(shop, first, order="po-3", amount="50.00")
    assert shop.conn.execute("SELECT order_number FROM decisions").fetchone()[0] == "PO-3"  # as our records spell it
    shop.invoice(number="B-1", po_number="PO-3")
    twin = shop.invoice(number="C-1", po_number="PO-3")
    assert rules.twin(shop.conn, twin, shop.check(twin)) is None
    facts = evidence.facts(shop.conn, twin)
    assert "confirmed as order PO-3" in facts and "No other invoices" not in facts


def test_both_approvers_of_a_large_bill_confirm_the_same_order(shop):
    shop.order("PO-3", shop.vendor, qty="1000", received="1000")
    bill = shop.invoice(po_number=None, lines=[("widget", "600", "10.00")])

    def saved():
        return [tuple(row) for row in shop.conn.execute("SELECT decision, order_number FROM decisions ORDER BY id")]

    settle(shop, bill, order="PO-1", amount="6000.00")
    settle(shop, bill, order="PO-3", amount="6000.00", who="cy")
    assert saved() == [("escalate", "PO-1"), ("escalate", "PO-3")]
    settle(shop, bill, order="PO-3", amount="6000.00", who="di")
    assert saved()[-1] == ("approve", "PO-3")
