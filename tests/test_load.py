"""Bringing in orders, deliveries and invoices from CSV files. All of a file, or none of it."""

import pytest

from desk import db, load, rules
from tests.test_web import visit, waiting  # noqa: F401
from web import app as site

ORDERS = """supplier,order,shipping,item,unit,quantity,price
Tallow & Wick,PO-7,5,Candle,each,10,4.00
Tallow & Wick,PO-7,5,"Holder, brass",each,2,"1,200.00"
"""
RECEIPTS = """order,item,quantity,date
PO-7,Candle,8,2026-11-20
po-7,"holder, brass",2,2026-11-20
"""
INVOICES = """supplier,invoice,order,date,item,unit,quantity,price,tax,shipping,total,bank_account
Tallow & Wick,TW-1,PO-7,2026-12-01,Candle,each,10,4.00,0,5,2445.00,
Tallow & Wick,TW-1,PO-7,2026-12-01,"Holder, brass",each,2,$1200,0,5,2445.00,
tallow & wick,TW-2,,2026-12-02,Candle,each,1,4.00,,,4.00,ACC-9
"""


@pytest.fixture
def conn():
    return db.connect(":memory:")


def bring(conn, **over):
    texts = {"orders": ORDERS, "receipts": RECEIPTS, "invoices": INVOICES} | over
    return [load.load(conn, kind, texts[kind], "ann", new=True) for kind in ("orders", "receipts", "invoices")]


def test_three_files_become_checked_invoices(conn):
    assert bring(conn) == [1, 2, 2]
    first, second = conn.execute("SELECT * FROM invoices ORDER BY id").fetchall()
    assert (first["subtotal"], first["total"], first["uploaded_by"]) == ("2440.00", "2445.00", "ann")
    assert {(f.rule, f.item) for f in rules.check(conn, first["id"]).findings} == {("P11", "Candle")}
    assert {f.rule for f in rules.check(conn, second["id"]).findings} >= {"P1", "P6"}
    assert conn.execute("SELECT count(*) FROM vendors").fetchone()[0] == 1


@pytest.mark.parametrize("kind, old, new, says", [
    ("orders", "quantity,price", "quantity,cost", "price"),
    ("orders", "10,4.00", "ten,4.00", "Row 2"),
    ("orders", "10,4.00", "4,50,4.00", "Row 2"),
    ("orders", "10,4.00", "-1,4.00", "Row 2"),
    ("orders", "PO-7,5,\"Holder", "PO-7,6,\"Holder", "Row 3"),
    ("orders", "\"Holder, brass\"", "CANDLE", "Row 3"),
    ("orders", "Tallow & Wick,PO-7,5,Candle", ",PO-7,5,Candle", "supplier"),
    ("receipts", "PO-7,Candle", "PO-8,Candle", "PO-8"),
    ("receipts", "Candle", "Lamp", "Lamp"),
    ("receipts", "2026-11-20\npo", "20/11/2026\npo", "2026-12-31"),
    ("invoices", "tallow & wick", "Tallow and Wick", "Tallow and Wick"),
    ("invoices", "2445.00,\nTallow", "9.00,\nTallow", "Row 3: The order, date"),
    ("invoices", ",4.00,ACC-9", ",,ACC-9", "total"),
    ("invoices", "2026-12-02", "1926-12-02", "Row 4"),
])
def test_a_wrong_file_says_which_row_and_saves_nothing(conn, kind, old, new, says):
    text = {"orders": ORDERS, "receipts": RECEIPTS, "invoices": INVOICES}[kind]
    assert text.count(old) == 1 or kind == "receipts" or old.startswith('"') or old == "10,4.00"
    for before in ("orders", "receipts", "invoices")[:("orders", "receipts", "invoices").index(kind)]:
        load.load(conn, before, {"orders": ORDERS, "receipts": RECEIPTS}[before], "ann", new=True)
    conn.commit()
    tables = ("vendors", "purchase_orders", "po_lines", "receipts", "invoices", "invoice_lines")
    counts = lambda: [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables]
    was = counts()
    with pytest.raises(ValueError, match=says):
        load.load(conn, kind, text.replace(old, new, 1), "ann", new=True)
    conn.rollback()
    assert counts() == was


@pytest.mark.parametrize("text, says", [
    ("", "empty"), ("supplier,order\n", "shipping"), (ORDERS.splitlines()[0], "no rows"),
    (ORDERS + "a,b\n", "Row 4"), (ORDERS + "a,b,c,d,e,f,g,h,i\n", "Row 4"),
    (ORDERS.replace("quantity,price", "quantity,price,price"), "twice"), ("\0", "CSV|empty|column"),
    (ORDERS.splitlines()[0] + "\n" + "x,y,1,z,each,1,1\n" * (load.ROWS + 1), "rows")])
def test_an_odd_file_is_refused(conn, text, says):
    with pytest.raises(ValueError, match=says):
        load.load(conn, "orders", text, "ann", new=True)


def test_what_excel_writes_is_read(conn):
    semicolons = "\ufeff" + ORDERS.replace('"Holder, brass"', "Holder brass").replace('"1,200.00"', "1200").replace(",", ";")
    assert load.load(conn, "orders", semicolons.replace("\n", "\r\n") + ";;;;;;\r\n", "ann", new=True) == 1
    assert load.load(conn, "orders", ORDERS.replace("PO-7", "PO-8").replace("supplier", " Supplier ", 1), "ann") == 1


def test_the_same_deliveries_cannot_be_counted_twice(conn):
    bring(conn)
    conn.commit()
    with pytest.raises(ValueError, match="Row 2.*already"):
        load.load(conn, "receipts", RECEIPTS, "ann")
    conn.rollback()
    more = "order,item,quantity,date\nPO-7,Candle,2.0,2026-11-21\nPO-7,Candle,2,2026-11-21\n"
    with pytest.raises(ValueError, match="Row 3.*already"):
        load.load(conn, "receipts", more, "ann")


def test_the_same_file_twice_never_pays_twice(conn):
    bring(conn)
    conn.commit()
    with pytest.raises(ValueError, match="PO-7"):
        load.load(conn, "orders", ORDERS, "ann")
    conn.rollback()
    bring(conn, orders=ORDERS.replace("PO-7", "PO-9"), receipts=RECEIPTS.replace("PO-7", "PO-9").replace("po-7", "po-9"))
    again = conn.execute("SELECT max(id) FROM invoices WHERE number = 'TW-1'").fetchone()[0]
    assert rules.check(conn, again).outcome == "reject_duplicate"


def test_bank_details_in_a_file_never_become_the_ones_on_file(conn):
    bring(conn)
    assert conn.execute("SELECT bank_account FROM vendors").fetchone()[0] is None


def test_the_page_imports_and_keeps_what_was_pasted_on_a_mistake(visit):  # noqa: F811
    visit("/")
    for kind, text in (("orders", ORDERS), ("receipts", RECEIPTS), ("invoices", INVOICES)):
        status, _, _ = visit("/import", {"kind": kind, "text": text, "who": "ann", "new": "yes"})
        assert status == 303
    assert waiting("TW-1")
    conn = db.connect(site.DATABASE)
    assert conn.execute("SELECT uploaded_by FROM invoices WHERE number = 'TW-1'").fetchone()[0] == "ann"
    status, _, page = visit("/import", {"kind": "orders", "text": "<b>bad"})
    assert status == 400 and "&lt;b&gt;bad" in page
    assert visit("/import", {"kind": "vendors", "text": ORDERS})[0] == 400


@pytest.mark.parametrize("name", ["bank", "iban", "bank-account", "ccy", "type"])
def test_an_unknown_column_is_refused_by_name(conn, name):
    bring(conn)
    with pytest.raises(ValueError, match=f"know.*{name}"):
        load.load(conn, "invoices", INVOICES.replace("bank_account", name).replace("TW-", "X-"), "ann")


def test_a_column_without_a_name_must_be_empty(conn):
    wide = "\n".join(line + "," for line in ORDERS.splitlines())
    with pytest.raises(ValueError, match="no name"):
        load.load(conn, "orders", wide + "x", "ann", new=True)
    conn.rollback()
    assert load.load(conn, "orders", wide, "ann", new=True) == 1


def test_a_new_supplier_must_be_meant(conn):
    with pytest.raises(ValueError, match="Row 2.*Tallow & Wick.*tick"):
        load.load(conn, "orders", ORDERS, "ann")
    bring(conn)
    for name in ("Tallow & Wick Ltd", "Tallow-Wick"):
        with pytest.raises(ValueError, match="supplier"):
            load.load(conn, "orders", ORDERS.replace("PO-7", "PO-8").replace("Tallow & Wick", name), "ann")
    with pytest.raises(ValueError, match="same as Tallow & Wick"):  # only signs differ, so never new
        load.load(conn, "orders", ORDERS.replace("PO-7", "PO-8").replace("& Wick", "Wick"), "ann", new=True)


@pytest.mark.parametrize("split", [";", "\t"])
@pytest.mark.parametrize("amount", ["1,500", "1.500"])
def test_an_unclear_number_is_refused_unless_commas_split_the_file(conn, amount, split):
    bring(conn)
    with pytest.raises(ValueError, match="Row 2.*thousand"):
        load.load(conn, "receipts", f"order;item;quantity;date\nPO-7;Candle;{amount};2026-11-25\n".replace(";", split), "ann")
