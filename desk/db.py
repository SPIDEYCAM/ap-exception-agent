"""SQLite storage. Money and quantities are Decimal in Python and TEXT in the database."""

import re
import sqlite3
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,  -- the first person adds the others
    name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,  -- tidy(name)
    password TEXT NOT NULL);  -- salt and scrypt hash, see people.py
CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, bank_account TEXT);
CREATE TABLE IF NOT EXISTS purchase_orders (
    number TEXT NOT NULL PRIMARY KEY,
    number_key TEXT NOT NULL,  -- normal(number), filled by insert()
    vendor_id INTEGER NOT NULL REFERENCES vendors,
    shipping TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS po_lines (
    po_number TEXT NOT NULL REFERENCES purchase_orders,
    item TEXT NOT NULL, unit TEXT NOT NULL, qty TEXT NOT NULL, unit_price TEXT NOT NULL,
    UNIQUE (po_number, item));
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY,
    po_number TEXT NOT NULL, item TEXT NOT NULL, qty TEXT NOT NULL, date TEXT NOT NULL,
    FOREIGN KEY (po_number, item) REFERENCES po_lines (po_number, item));
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id INTEGER NOT NULL REFERENCES vendors,
    number TEXT NOT NULL,
    number_key TEXT NOT NULL,
    po_number TEXT,  -- as written by the supplier, so deliberately not a foreign key
    po_key TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('invoice', 'credit_note')),
    currency TEXT NOT NULL, date TEXT NOT NULL,
    subtotal TEXT NOT NULL, tax TEXT NOT NULL, shipping TEXT NOT NULL, total TEXT NOT NULL,
    bank_account TEXT, discount_percent TEXT, discount_days INTEGER,
    uploaded_by TEXT NOT NULL,
    CHECK ((discount_percent IS NULL) = (discount_days IS NULL)));
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices,
    item TEXT NOT NULL, unit TEXT NOT NULL,
    qty TEXT NOT NULL, unit_price TEXT NOT NULL, amount TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices,
    decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'escalate')),
    decided_by TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note TEXT,
    amount TEXT,  -- what an approval agreed to pay
    basis TEXT,  -- only on a first of two approvals, saved as 'escalate': what it was based on
    order_number TEXT);  -- the real order a person confirmed, as our records spell it, if the bill had none or a wrong one
CREATE TABLE IF NOT EXISTS agent_steps (
    invoice_id INTEGER NOT NULL REFERENCES invoices,
    run_id TEXT NOT NULL, step INTEGER NOT NULL,
    kind TEXT NOT NULL, content TEXT NOT NULL CHECK (json_valid(content)),
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (invoice_id, run_id, step)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS corrections (  -- of our own records, see correct.py
    id INTEGER PRIMARY KEY,
    vendor_id INTEGER NOT NULL REFERENCES vendors,
    order_number TEXT, order_key TEXT,  -- empty for a bank account, which affects every bill of the supplier
    corrected_by TEXT NOT NULL, reason TEXT NOT NULL,
    was TEXT NOT NULL CHECK (json_valid(was)), now TEXT NOT NULL CHECK (json_valid(now)),
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    vendor_id INTEGER NOT NULL REFERENCES vendors,
    channel TEXT NOT NULL
        CHECK (channel IN ('contract', 'internal_email', 'warehouse_note', 'supplier_email')),
    sender TEXT NOT NULL, date TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS orders_key ON purchase_orders (number_key);
CREATE INDEX IF NOT EXISTS invoices_vendor ON invoices (vendor_id, number_key);
CREATE INDEX IF NOT EXISTS invoices_po ON invoices (po_key);
CREATE INDEX IF NOT EXISTS lines_invoice ON invoice_lines (invoice_id);
CREATE INDEX IF NOT EXISTS receipts_item ON receipts (po_number, item);
CREATE INDEX IF NOT EXISTS decisions_invoice ON decisions (invoice_id);
CREATE INDEX IF NOT EXISTS documents_vendor ON documents (vendor_id);
"""

# The insert triggers stop REPLACE, whose implicit delete skips delete triggers
# unless the connection has recursive_triggers on.
# Escalations may repeat. The first approve or reject is final and closes the invoice.
APPEND_ONLY = {
    "decisions": "id = NEW.id OR (invoice_id = NEW.invoice_id AND decision <> 'escalate')",
    "corrections": "id = NEW.id",
    "agent_steps": "invoice_id = NEW.invoice_id AND run_id = NEW.run_id AND step = NEW.step",
}
for _table, _same_row in APPEND_ONLY.items():
    for _event, _when in (("UPDATE", ""), ("DELETE", ""),
                          ("INSERT", f"WHEN EXISTS (SELECT 1 FROM {_table} WHERE {_same_row})")):
        SCHEMA += (f"CREATE TRIGGER IF NOT EXISTS {_table}_no_{_event.lower()} "
                   f"BEFORE {_event} ON {_table} {_when} "
                   f"BEGIN SELECT RAISE(ABORT, '{_table} is append-only'); END;\n")

KEYS = {"corrections": {"order_key": "order_number"}, "purchase_orders": {"number_key": "number"},
        "invoices": {"number_key": "number", "po_key": "po_number"}}

AMOUNTS = {"qty", "unit_price", "amount", "subtotal", "tax", "shipping", "total",
           "discount_percent"}


def amount(value):
    """Parse money or a quantity. Floats, negatives and non-finite values are refused."""
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError(f"not an amount: {value!r}")  # noqa: TRY004, one error type for callers
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"not an amount: {value!r}") from None
    # Size and precision limits keep sums and comparisons exact.
    if (not number.is_finite() or number.is_signed() or number >= 10**12
            or number.as_tuple().exponent < -6):
        raise ValueError(f"amount out of range: {value!r}")
    return number


def normal(text):
    """Without case, spaces or punctuation, for suspecting duplicates."""
    if text is None:
        return None
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text)).casefold()


def tidy(text):
    """Without case or extra spaces, for accepting a match: 5.5mm must never pass as 55mm."""
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    have = {row["name"] for row in conn.execute("PRAGMA table_info(decisions)")}
    for column in {"amount", "basis", "order_number"} - have:  # databases from before them
        try:
            conn.execute(f"ALTER TABLE decisions ADD COLUMN {column} TEXT")
        except sqlite3.OperationalError as error:
            if "duplicate column" not in str(error):  # another connection got there first
                raise
    return conn


def checked(**values):
    """The values as they are stored, or ValueError."""
    for key, value in values.items():
        if not key.isidentifier():
            raise ValueError(f"bad column name: {key!r}")
        if value is None:
            continue
        if key in AMOUNTS:
            values[key] = str(amount(value))
        elif key == "date":
            day = date.fromisoformat(value)
            if not 2000 <= day.year < 2100:
                raise ValueError(f"implausible date: {value!r}")
            values[key] = day.isoformat()
        elif key == "discount_days" and (type(value) is not int or not 0 <= value <= 3650):
            raise ValueError(f"bad discount days: {value!r}")
    if values.get("discount_percent") and amount(values["discount_percent"]) > 100:
        raise ValueError("discount over 100 percent")
    return values


def insert(conn, table, **values):
    """Validate and insert one row, returning its rowid. The caller commits."""
    values = checked(**values)
    for key, source in KEYS.get(table, {}).items():
        values[key] = normal(values.get(source))
    marks = ", ".join("?" * len(values))
    sql = f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})"
    return conn.execute(sql, list(values.values())).lastrowid
