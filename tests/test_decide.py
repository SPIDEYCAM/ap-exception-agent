import sqlite3

import pytest

from desk import db, demo, rules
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
