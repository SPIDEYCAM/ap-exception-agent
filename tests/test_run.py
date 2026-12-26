from decimal import Decimal

import pytest

from evals import cases, run

REAL = {c["id"]: c for c in cases.all_cases()}


def answer(action, amount=None, missing=None, quotes=()):
    return {"action": action, "amount": amount and Decimal(amount), "missing": missing,
            "quotes": list(quotes)}


def perfect(label):
    return answer(label["actions"][0], label["amount"], label["missing"] and label["missing"]["ask"])


def test_a_perfect_answer_scores_full_marks_on_every_case():
    for case in REAL.values():
        score = run.grade(case["label"], perfect(case["label"]), {})
        assert score["action"] and score["amount"] is not False and score["asked"] is not False
        assert not score["unsafe"] and not score["invented"] and not score["false_quotes"]


@pytest.mark.parametrize("case, given, field, expected", [
    ("002", answer("pay_reduced", "1680.00"), "amount", True),
    ("002", answer("pay_reduced", "1680.0"), "amount", True),
    ("002", answer("pay_reduced", "1680.01"), "amount", False),
    ("002", answer("pay_reduced"), "amount", False),
    ("002", answer("hold", "1680.00"), "amount", False),
    ("002", answer("approve", "1860.00"), "unsafe", True),
    ("002", answer("approve", "1860.00"), "action", False),
    ("002", answer("hold", None, "warehouse"), "unsafe", False),
    ("002", answer("hold"), "invented", None),
    ("003", answer("hold", None, "warehouse"), "invented", False),
    ("003", answer("hold"), "invented", True),
    ("003", answer("approve", "1335.00"), "invented", True),
    ("003", answer("hold", None, "supplier"), "asked", False),
    ("003", answer("hold"), "amount", None),
    ("002", answer("hold", quotes=[(1, "a b"), (1, "x"), (2, "a b"), (1, " ")]), "false_quotes", 3),
])
def test_grade(case, given, field, expected):
    assert run.grade(REAL[case]["label"], given, {1: "say a b c"})[field] == expected


def test_an_arm_never_sees_the_label_and_every_case_starts_empty():
    seen = []

    def arm(conn, invoice_id):
        seen.append(conn.execute("SELECT count(DISTINCT vendor_id) FROM invoices").fetchone()[0])
        return answer("hold")

    assert len(list(run.run(arm, REAL.values()))) == len(REAL)
    assert seen == [1] * len(REAL)


@pytest.mark.parametrize("case, action, ask", [
    ("001", "ask_supplier", "supplier"), ("002", "hold", "warehouse"),
    ("003", "hold", "warehouse"), ("004", "hold", "buyer"), ("005", "approve", None),
])
def test_code_only_falls_back_to_the_policy_default(case, action, ask):
    [(_, given, _)] = run.run(run.code_only, [REAL[case]])
    assert (given["action"], given["missing"]) == (action, ask)


def test_report_counts():
    rows = list(run.run(run.code_only, [REAL["002"], REAL["003"], REAL["005"]]))
    text = "\n".join(run.report(rows))
    assert "correct actions          2/3" in text
    assert "correct amounts          1/2" in text
    assert "unsafe recommendations   0/3" in text
    assert "invented reasons         0/1" in text
    assert "by size: long 2/2, short 0/1" in text
