from desk import db, rules
from evals import sap

STAMP = {"recordstamp": "2022-01-01"}


def tables():
    order = {"ebeln": "45", "lifnr": "9", "waers": "USD", "loekz": "", **STAMP}
    line = {"ebeln": "45", "ebelp": "00010", "txz01": "sugar", "meins": "KG", "loekz": "",
            "menge": "50.000000000", "netpr": "2.000000000", **STAMP}
    bill = {"belnr": "51", "gjahr": "2019", "bldat": "2019-02-01", "lifnr": "9", "waers": "USD",
            "stblg": "", "zbd1p": "2.000000000", "zbd1t": "14.000000000", "wmwst1": "",
            "rmwwr": "100.000000000"}
    return {
        "lfa1": [{"lifnr": "9", "name1": "Acme", **STAMP}],
        "ekko": [order, {**order, "ebeln": "46"},
                 {**order, "ebeln": "46", "loekz": "C", "recordstamp": "2022-02-01"},
                 {**order, "ebeln": "47", "waers": "EUR"}],
        "ekpo": [{**line, "netpr": "2.500000000", "recordstamp": "2022-03-01"}, line,
                 {**line, "ebeln": "46"}, {**line, "ebeln": "47"}],
        "ekbe": [{"ebeln": "45", "ebelp": "00010", "vgabe": "1", "bwart": move,
                  "menge": "50.000000000", "budat": f"2019-01-{day}"}
                 for move, day in (("101", 20), ("102", 21), ("101", 22), ("543", 23))] + [
                 {"ebeln": "45", "ebelp": "00010", "vgabe": "2", "bwart": "",
                  "menge": "50.000000000", "budat": "2019-02-01"}],
        "rbkp": [bill, {**bill, "belnr": "52", "stblg": "51"}],
        "rseg": [{"belnr": b, "gjahr": "2019", "ebeln": "45", "ebelp": "00010", "shkzg": "S",
                  "meins": "KG", "menge": "50.000000000", "wrbtr": "125.000000000"}
                 for b in ("51", "52")]}


def test_load_keeps_the_newest_version_and_drops_deleted_foreign_and_reversed():
    conn = db.connect(":memory:")
    counts = sap.load(conn, tables())
    assert (counts["order lines"], counts["receipts"], counts["invoices"]) == (1, 1, 1)
    assert conn.execute("SELECT date FROM receipts").fetchone()[0] == "2019-01-22"
    assert conn.execute("SELECT unit_price FROM po_lines").fetchone()[0] == "2.5"
    assert {f.rule for f in rules.check(conn, 1).findings} == {"P4"}  # 125 of lines, 100 total


def test_plain_numbers():
    assert [sap.plain(v) for v in ("75000.000000000", "1.060000000", "")] == ["75000", "1.06", "0"]
