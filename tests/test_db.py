import sqlite3
from decimal import Decimal

import pytest

from desk import db

STEP = {"run_id": "r1", "step": 1, "kind": "tool", "content": "{}"}


@pytest.fixture
def filled(shop):
    invoice_id = shop.invoice()
    shop.reject(invoice_id)
    shop.add("agent_steps", invoice_id=invoice_id, **STEP)
    return shop


@pytest.mark.parametrize("sql", [
    "UPDATE decisions SET decision = 'approve'",
    "DELETE FROM decisions",
    "UPDATE agent_steps SET content = 'x'",
    "DELETE FROM agent_steps",
    ("INSERT OR REPLACE INTO decisions (id, invoice_id, decision, decided_by)"
    " VALUES (1, 1, 'approve', 'x')"),
    ("REPLACE INTO agent_steps (invoice_id, run_id, step, kind, content)"
    " VALUES (1, 'r1', 1, 'tool', 'x')"),
    ("INSERT INTO decisions (id, invoice_id, decision, decided_by) VALUES (1, 1, 'approve', 'x')"
    " ON CONFLICT (id) DO UPDATE SET decision = 'approve'"),
])
def test_append_only(filled, sql):
    before = [tuple(r) for t in ("decisions", "agent_steps")
              for r in filled.conn.execute(f"SELECT * FROM {t}")]
    for recursive in ("OFF", "ON"):
        filled.conn.execute(f"PRAGMA recursive_triggers = {recursive}")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            filled.conn.execute(sql)
    after = [tuple(r) for t in ("decisions", "agent_steps")
             for r in filled.conn.execute(f"SELECT * FROM {t}")]
    assert after == before


def test_replace_refused_without_connect_pragmas(tmp_path):
    path = tmp_path / "a.db"
    conn = db.connect(path)
    vendor = db.insert(conn, "vendors", name="Acme")
    invoice_id = db.insert(conn, "invoices", vendor_id=vendor, number="1", kind="invoice",
                           currency="USD", date="2026-01-10", subtotal="1", tax="0",
                           shipping="0", total="1", uploaded_by="ann")
    db.insert(conn, "decisions", invoice_id=invoice_id, decision="reject", decided_by="bo")
    conn.commit()
    conn.close()
    raw = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw.execute("REPLACE INTO decisions (invoice_id, decision, decided_by)"
                    " VALUES (?, 'approve', 'x')", (invoice_id,))
    raw.close()
    again = db.connect(path)  # schema creation is repeatable
    assert again.execute("SELECT decision FROM decisions").fetchone()[0] == "reject"
    again.close()


def test_first_decision_wins(filled):
    with pytest.raises(sqlite3.IntegrityError):
        filled.reject(1, "approve")


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1", "-0", "abc", "", None, 1.5, True,
                                 "1e13", "0.0000001", Decimal("-Infinity")])
def test_bad_amounts_refused(bad):
    with pytest.raises(ValueError):
        db.amount(bad)


@pytest.mark.parametrize("over", [
    {"total": "NaN"}, {"tax": 0.1}, {"shipping": "-5"}, {"date": "10/01/2026"},
    {"discount_percent": "101", "discount_days": 10},
    {"discount_percent": "2", "discount_days": -1},
])
def test_bad_values_refused_on_insert(shop, over):
    with pytest.raises(ValueError):
        shop.invoice(**over)


@pytest.mark.parametrize("over", [
    {"discount_percent": "2"}, {"kind": "memo"}, {"vendor_id": 999},
])
def test_database_constraints(shop, over):
    with pytest.raises(sqlite3.IntegrityError):
        shop.invoice(**over)


def test_amounts_stored_as_text_and_unknown_order_allowed(shop):
    shop.invoice(po_number="NOPE", total="100.10")
    row = shop.conn.execute("SELECT total, typeof(total) FROM invoices").fetchone()
    assert tuple(row) == ("100.10", "text")


def test_po_item_unique(shop):
    with pytest.raises(sqlite3.IntegrityError):
        shop.add("po_lines", po_number="PO-1", item="widget", unit="each", qty="1",
                 unit_price="1")


@pytest.mark.parametrize("day", ["1999-12-31", "2100-01-01", "9999-12-31"])
def test_implausible_dates_are_refused(shop, day):
    with pytest.raises(ValueError):
        shop.invoice(date=day)
