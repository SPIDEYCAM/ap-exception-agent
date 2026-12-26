from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from desk import db, demo, rules
from desk.decide import decide

APP = str(Path(__file__).parent.parent / "app.py")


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


def test_large_total_needs_a_second_approver(conn):
    conn.execute("UPDATE invoices SET total = '5000' WHERE id = 1")
    conn.commit()
    with pytest.raises(ValueError, match="P17"):
        act(conn, 1, "approve")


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


def test_click_does_not_carry_over_to_another_invoice(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    page = AppTest.from_file(APP, default_timeout=20).run()
    page.text_input(key="who").input("bo").run()
    page.sidebar.radio[1].set_value(2)
    page.button(key="approve1").click().run()
    assert not page.error  # the click is dropped, not tried on invoice 2
    assert db.connect("data/desk.db").execute("SELECT count(*) FROM decisions").fetchone()[0] == 0


def test_order_is_shown_when_only_its_capitals_differ(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    AppTest.from_file(APP, default_timeout=20).run()
    conn = db.connect("data/desk.db")
    conn.execute("UPDATE invoices SET po_number = 'po-102' WHERE id = 1")
    conn.commit()
    page = AppTest.from_file(APP, default_timeout=20).run()
    assert list(page.dataframe[1].value["received"]) == ["40"]


def test_page_approves_an_invoice(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    page = AppTest.from_file(APP, default_timeout=20).run()
    assert not page.exception
    page.button(key="approve1").click().run()
    assert "name" in page.error[0].value
    page.text_input(key="who").input("bo").run()
    page.button(key="approve1").click().run()
    assert not page.exception
    saved = db.connect(tmp_path / "data/desk.db").execute("SELECT * FROM decisions").fetchall()
    assert [(r["invoice_id"], r["decision"], r["decided_by"]) for r in saved] == [
        (1, "approve", "bo")]
