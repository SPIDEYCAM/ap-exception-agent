"""Killing the program loses nothing, a backup restores, and the history can be taken out."""

import csv
import io
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from desk import backup, db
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
