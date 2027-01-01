"""Back up or restore the website's databases. A backup can be made while the site is running. Stop the site before
you restore: a decision saved in the moment between the safety copy and the restore would be in neither.

uv run python -m desk.backup                      saves a copy in data/backups/
uv run python -m desk.backup --restore FILE       puts that copy back, and backs up what it replaces
"""

import argparse
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from desk import country

WAIT = 5  # seconds for the website to finish a save
LIVE, FOLDER = Path("data/web.db"), Path("data/backups")


class Busy(ValueError):
    """Healthy, but someone is writing to it."""


def _open(path):
    """An existing, undamaged database of ours. Opening it to write lets SQLite undo a killed write."""
    if not Path(path).is_file():
        raise ValueError(f"No database at {path}")
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=rw", uri=True, timeout=WAIT)
    try:
        sound = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    except sqlite3.DatabaseError as error:
        if "locked" in str(error):
            conn.close()
            raise Busy("The database is busy. Try again in a moment.") from None
        sound, tables = False, set()
    if not sound or not {"invoices", "decisions", "agent_steps"} <= tables:
        conn.close()
        raise ValueError(f"{path} is damaged, or is not a database of this program")
    return conn


def save(live=LIVE, folder=FOLDER):
    """Returns the path of the new copy."""
    with closing(_open(live)) as source:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{live.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
        with closing(sqlite3.connect(path)) as copy:
            source.backup(copy)
    _open(path).close()
    return path


def belongs(path, home=LIVE.parent):
    """The live file a backup is for, told by what is in it: a name can be changed."""
    with closing(_open(path)) as conn:
        try:
            if conn.execute("SELECT 1 FROM invoices").fetchone():
                place = "US"  # books from before there were countries have no settings
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'settings'").fetchone():
                    place = country.of(conn).code
                return home / ("web.db" if place == "US" else f"web-{place}.db")
            if conn.execute("SELECT 1 FROM users").fetchone():
                return home / "people.db"
        except sqlite3.OperationalError:
            pass  # too old to hold accounts
    raise ValueError(f"{path} is empty, so there is nothing to restore")


def _set_aside(live, folder):
    """Move a damaged database away unread, so nothing is lost and a new one can take its place."""
    folder.mkdir(parents=True, exist_ok=True)
    aside = folder / f"damaged-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    try:
        for end in ("", "-journal"):  # a left-over journal would be applied to the restored data
            if Path(f"{live}{end}").exists():
                shutil.move(f"{live}{end}", f"{aside}{end}")
    except PermissionError:
        raise ValueError("The website is using the database. Stop it, then try again.") from None
    return aside


def restore(path, live=LIVE, folder=FOLDER):
    """Returns the path of a copy of what was replaced, or None if there was nothing."""
    with closing(_open(path)) as source:
        before = None
        if live.exists():
            try:
                before = save(live, folder)
            except Busy:
                raise
            except (ValueError, sqlite3.DatabaseError):
                before = _set_aside(live, folder)
        with closing(sqlite3.connect(live)) as target:
            source.backup(target)  # one transaction, so a kill leaves the old or the new data
    return before


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--restore", type=Path, metavar="FILE")
    chosen = parser.parse_args().restore
    try:
        if chosen:
            live = belongs(chosen)
            print(f"Restored {live}. What it replaced is in {restore(chosen, live)}")
        else:
            found = [p for p in (*LIVE.parent.glob("web*.db"), LIVE.with_name("people.db")) if p.exists()]
            print("Saved " + ", ".join(str(save(p)) for p in found) if found else "Nothing to save yet.")
    except ValueError as problem:
        raise SystemExit(str(problem)) from None
