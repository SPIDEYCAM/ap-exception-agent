"""Killing the program loses nothing, a backup restores, and the history can be taken out."""

import csv
import io
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from desk import backup, country, db, demo, people
from tests.test_web import decisions, look, visit, waiting  # noqa: F401
from web import app as site


def test_a_backup_restores_what_was_there(tmp_path):
    live = tmp_path / "web.db"
    conn = db.connect(live)
    db.insert(conn, "vendors", name="Acme")
    conn.commit()
    saved = backup.save(live, tmp_path / "backups")
    db.insert(conn, "vendors", name="Later")
    conn.commit()
    before = backup.restore(saved, live, tmp_path / "backups")  # while the site has it open
    assert [r["name"] for r in conn.execute("SELECT name FROM vendors")] == ["Acme"]
    kept = db.connect(before).execute("SELECT count(*) FROM vendors").fetchone()[0]
    assert kept == 2  # what the restore replaced is itself backed up


@pytest.mark.parametrize("content", [b"", b"not a database at all" * 99, None])
def test_a_bad_backup_is_refused_and_nothing_changes(tmp_path, content):
    live, bad = tmp_path / "web.db", tmp_path / "bad.db"
    conn = db.connect(live)
    db.insert(conn, "vendors", name="Acme")
    conn.commit()
    if content is not None:
        bad.write_bytes(content)
    with pytest.raises(ValueError):
        backup.restore(bad, live, tmp_path / "backups")
    assert conn.execute("SELECT count(*) FROM vendors").fetchone()[0] == 1
    with pytest.raises(ValueError, match="No database"):
        backup.save(tmp_path / "none.db", tmp_path / "backups")
    assert not (tmp_path / "none.db").exists()


KILLED = """
import os, sys
from pathlib import Path
from desk import agent, db
from web import app as site
site.DATABASE = Path(sys.argv[1])
if sys.argv[3] == "asking":
    site.model.ready = lambda: True
    def one_call(conn, bill):
        agent._logger(conn, bill)("sent", {"files": []})
        os._exit(9)
    site.agent.one_call = one_call
    site.take_turn(int(sys.argv[2]))
else:
    real = db.insert
    def insert(conn, table, **values):
        real(conn, table, **values)
        os._exit(9)
    site.db.insert = insert
    page = site.load_case(conn := site.open_database(), int(sys.argv[2]))
    site.decide(conn, int(sys.argv[2]), "reject", "bo", "x", page["result"], page["advised"])
"""


@pytest.mark.parametrize("moment", ["asking", "deciding"])
def test_killing_the_program_leaves_the_case_open_and_usable(visit, monkeypatch, moment):  # noqa: F811
    visit("/")
    bill = waiting("LS-0562")
    ended = subprocess.run([sys.executable, "-c", KILLED, str(site.DATABASE), str(bill), moment],
                           cwd=Path(__file__).parent.parent, timeout=60, check=False)
    assert ended.returncode == 9
    assert decisions(bill) == []
    page = visit(f"/invoice/{bill}")[2]
    assert "Your decision" in page and "Ask the investigator" in page
    assert visit(f"/invoice/{bill}", {"decision": "reject", "note": "x", "seen": look(visit, bill)})[0] == 303
    assert decisions(bill) == [("reject", "bo")]
    assert sqlite3.connect(site.DATABASE).execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_history_export_is_complete_and_safe_in_a_spreadsheet(visit):  # noqa: F811
    visit("/")
    bill = waiting("LS-0562")
    visit(f"/invoice/{bill}", {"decision": "reject", "note": "=HYPERLINK(\"http://x\")", "seen": look(visit, bill)})
    status, headers, text = visit("/history.csv")
    assert status == 200 and b"attachment" in headers[b"content-disposition"]
    row = list(csv.DictReader(io.StringIO(text.removeprefix("\ufeff"))))[-1]
    assert (row["invoice"], row["decision"], row["decided_by"]) == ("LS-0562", "reject", "bo")
    assert row["note"].startswith("'=")


@pytest.mark.parametrize("damage", [b"", b"garbage" * 999])
def test_a_damaged_live_database_is_set_aside_and_replaced(tmp_path, damage):
    live, folder = tmp_path / "web.db", tmp_path / "backups"
    conn = db.connect(live)
    db.insert(conn, "vendors", name="Acme")
    conn.commit()
    conn.close()
    saved = backup.save(live, folder)
    live.write_bytes(damage)
    Path(f"{live}-journal").write_bytes(b"left over")
    aside = backup.restore(saved, live, folder)
    assert aside.read_bytes() == damage and not Path(f"{live}-journal").exists()
    assert db.connect(live).execute("SELECT name FROM vendors").fetchone()[0] == "Acme"


def test_a_backup_works_right_after_a_kill_in_the_middle_of_a_write(tmp_path):
    live = tmp_path / "web.db"
    subprocess.run([sys.executable, "-c", """
import os, sys
from desk import db
conn = db.connect(sys.argv[1])
db.insert(conn, "vendors", name="Acme"); conn.commit()
conn.execute("PRAGMA cache_size = 1")
for n in range(3000): db.insert(conn, "vendors", name="half " + "x" * 200)
os._exit(9)""", str(live)], cwd=Path(__file__).parent.parent, timeout=60, check=False)
    assert Path(f"{live}-journal").exists()
    copy = db.connect(backup.save(live, tmp_path / "backups"))
    assert [r["name"] for r in copy.execute("SELECT name FROM vendors")] == ["Acme"]


@pytest.mark.parametrize("note", ["x;=1+1", "x\t@SUM(1)", "x\n +1", " -1", 'y;"=1+1;z'])
def test_no_part_of_an_exported_note_can_start_a_formula(visit, note):  # noqa: F811
    visit("/")
    bill = waiting("LS-0562")
    visit(f"/invoice/{bill}", {"decision": "reject", "note": "a " + note, "seen": look(visit, bill)})
    text = visit("/history.csv")[2]
    assert not re.search(r"[;\t\n][\s\"]*[=+@-]", text)


def test_a_busy_database_is_not_called_damaged_or_moved(tmp_path, monkeypatch):
    live, folder = tmp_path / "web.db", tmp_path / "backups"
    conn = db.connect(live)
    saved = backup.save(live, folder)
    monkeypatch.setattr(backup, "WAIT", 0.1)
    conn.execute("BEGIN EXCLUSIVE")
    db.insert(conn, "vendors", name="Acme")
    for act in (lambda: backup.save(live, folder), lambda: backup.restore(saved, live, folder)):
        with pytest.raises(ValueError, match="busy"):
            act()
    conn.commit()
    assert conn.execute("SELECT count(*) FROM vendors").fetchone()[0] == 1
    assert list(folder.iterdir()) == [saved]


def test_a_backup_goes_back_by_what_is_in_it_not_by_its_name(tmp_path):
    def make(name, code=None, bill=False, user=False):
        conn = db.connect(tmp_path / name)
        if code:
            country.choose(conn, code)
        if user:
            people.add(conn, "Ann", "a long password")
        if bill:
            demo.fill(conn)
        conn.commit()
        conn.close()
        return tmp_path / name
    home = tmp_path / "data"
    assert backup.belongs(make("web-IN-x (1).db", "IN", bill=True), home) == home / "web-IN.db"
    assert backup.belongs(make("copy.db", bill=True, user=True), home) == home / "web.db"
    assert backup.belongs(make("renamed.db", "IN", user=True), home) == home / "people.db"
    with pytest.raises(ValueError, match="empty"):
        backup.belongs(make("web-1.db"), home)
