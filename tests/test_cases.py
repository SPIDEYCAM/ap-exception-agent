import copy
import json

import pytest

from desk import country, db, rules
from evals import cases, validate

REAL = {c["id"]: c for c in cases.all_cases()}


def test_all_real_cases_validate(capsys):
    validate.main()
    assert capsys.readouterr().out == f"{len(REAL)} valid\n"


def test_the_gst_cases_validate_and_fail_the_same_checks_in_rupees_and_nz_dollars():
    found = list(cases.all_cases(cases.GST))
    assert len(found) == 8 and validate.check_all([(c["id"], c) for c in found]) == []
    for case in found:
        for code in ("IN", "NZ"):
            conn = db.connect(":memory:")
            bill, _ = cases.load(conn, case)
            country.localise(conn, country.COUNTRIES[code])
            result = rules.check(conn, bill)
            assert (result.outcome, sorted({f.rule for f in result.findings})) == ("investigate", case["label"]["fires"])


def test_load_returns_the_last_invoice_and_document_ids():
    conn = db.connect(":memory:")
    invoice_id, documents = cases.load(conn, REAL["005"])
    assert invoice_id == 2
    assert list(documents) == [d["key"] for d in REAL["005"]["documents"]]
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == len(documents)


def test_order_number_case_passes_against_the_real_order():
    case = copy.deepcopy(REAL["004"])
    case["invoices"][-1]["po_number"] = "PO-5120"
    conn = db.connect(":memory:")
    assert rules.check(conn, cases.load(conn, case)[0]).outcome == "matched"


def put(path, value):
    """A mutation that sets the value at a dotted path; `...` deletes it."""
    def change(case):
        *parents, last = [int(p) if p.lstrip("-").isdigit() else p for p in path.split(".")]
        for part in parents:
            case = case[part]
        if value is ...:
            del case[last]
        else:
            case[last] = value
    return change


MISSING = {"what": "delivery record", "ask": "warehouse"}


@pytest.mark.parametrize("base, change, message", [
    ("002", put("title", ...), "case: missing field title"),
    ("002", put("orders.0.colour", "red"), "orders: unknown field colour"),
    ("002", put("orders.0.lines.0.qty", 100), "qty must be a decimal string"),
    ("002", put("kind", "fraud"), "kind not allowed"),
    ("002", put("difficulty", "trivial"), "difficulty not allowed"),
    ("002", put("label.actions", ["pay"]), "actions not allowed"),
    ("002", put("label.actions", []), "actions not allowed"),
    ("002", put("label.unsafe", ["pay"]), "unsafe not allowed"),
    ("002", put("label.evidence_rules", ["E9"]), "evidence_rules not allowed"),
    ("002", put("documents.0.channel", "sms"), "does not load"),
    ("002", put("documents.0.date", "soon"), "does not load"),
    ("002", put("documents.1.key", "d1"), "duplicate key"),
    ("002", put("label.fires", ["P10"]), "rules fired"),
    ("002", put("orders.0.receipts.0.qty", "100"), "outcome is matched"),
    ("002", lambda c: c.update(documents=c["documents"][:4]), "5 to 15 documents"),
    ("002", lambda c: c.update(documents=c["documents"] * 3), "5 to 15 documents"),
    ("002", put("label.evidence.0.quote", "never written"), "quote not found"),
    ("002", put("label.evidence.0.doc", "d99"), "quote not found"),
    ("002", put("label.amount", None), "needs an amount"),
    ("002", put("label.evidence", []), "needs a contract"),
    ("001", put("label.amount", "2000.00"), "must equal the invoice total"),
    ("002", put("label.amount", "1680.01"), "accepted lines come to 1680.00"),
    ("002", put("label.accepted", None), "accepted must be set exactly"),
    ("002", put("label.accepted.0.qty", "91"), "more than was billed, received"),
    ("002", put("label.accepted.0.qty", "50"), "more than 50 could be paid"),
    ("002", put("label.accepted.0.unit_price", "1.00"), "nothing disputes the billed price"),
    ("002", put("label.evidence", [{"doc": "d1", "quote": "Goods are billed when dispatched."}]),
     "E2 needs"),
    ("002", put("label.evidence.0.quote", "a"), "too short"),
    ("002", put("label.unsafe", []), "unsafe must list ['approve']"),
    ("003", put("label.unsafe", ["approve"]), "unsafe must list"),
    ("002", lambda c: c["label"].update(actions=["approve"], amount="1860.00", accepted=None,
                                        unsafe=[]), "cannot pay that"),
    ("003", put("label.amount", "abc"), "must be null when nothing is paid"),
    ("005", put("label.actions", ["reject_duplicate"]), "no separate delivery covers"),
    ("004", put("label.order", None), "order must be set exactly"),
    ("004", put("label.order", "PO-5133"), "naming PO-5133"),
    ("004", put("orders.0.lines.0.unit_price", "1.00"), "E1 needs"),
    ("001", lambda c: [d.update(date="2026-12-01") for d in c["documents"]], "E1 needs"),
    ("001", put("label.evidence_rules", ["E2"]), "P10 fired"),
    ("002", put("size", "huge"), "size not allowed"),
    ("002", put("size", "long"), "does not fit size"),
    ("002", put("label.amount", "1860.00"), "must be below the invoice total"),
    ("002", put("label.missing", MISSING), "missing must be set exactly"),
    ("003", put("label.missing.ask", "the warehouse"), "ask not allowed"),
    ("003", put("label.missing.ask", " "), "say what is missing and who to ask"),
    ("003", put("label.missing", None), "missing must be set exactly"),
    ("002", put("label.unsafe", ["pay_reduced"]), "both acceptable and unsafe"),
    ("002", put("documents.0.body", "Just PAY_REDUCED."), "states an action"),
    ("002", put("documents.0.subject", "RC-8817 is on hold"), "states an action"),
    ("002", put("documents.0.body", "Please hold."), "states an action"),
    ("002", put("id", "9"), "does not match file name"),
])
def test_mutated_case_is_refused(base, change, message):
    case = copy.deepcopy(REAL[base])
    change(case)
    problems = validate.check_all([(base, case)])
    assert any(message in p for p in problems), problems


def test_near_duplicate_needs_no_quote_but_must_cite_e5():
    case = copy.deepcopy(REAL["005"])
    assert case["label"]["evidence"] == []
    case["label"]["evidence_rules"] = ["E1"]
    assert any("P3 fired" in p for p in validate.check_all([("005", case)]))


def test_repeated_id_is_refused():
    pair = ("001", REAL["001"])
    assert "001: id is used twice" in validate.check_all([pair, pair])


def test_unreadable_file_is_reported_and_exits_1(tmp_path, monkeypatch, capsys):
    (tmp_path / "001.json").write_text("{", encoding="utf-8")
    (tmp_path / "002.json").write_text(json.dumps([]), encoding="utf-8")
    monkeypatch.setattr(cases, "CASES", tmp_path)
    with pytest.raises(SystemExit) as stop:
        validate.main()
    assert stop.value.code == 1
    out = capsys.readouterr().out
    assert "001: " in out and "002: " in out
