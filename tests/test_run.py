from decimal import Decimal

import pytest

from evals import cases, run

REAL = {c["id"]: c for c in cases.all_cases()}


def answer(action, amount=None, missing=None, quotes=(), reason=""):
    return {"action": action, "amount": amount and Decimal(amount), "missing": missing,
            "quotes": list(quotes), "reason": reason}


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
    ("002", answer("hold", "1680.00"), "amount", False),
    ("002", answer("approve", "1860.00"), "unsafe", True),
    ("002", answer("approve", "1860.00"), "action", False),
    ("002", answer("hold", None, "warehouse"), "unsafe", False),
    ("002", answer("hold"), "invented", None),
    ("003", answer("hold", None, "warehouse"), "invented", False),
    ("003", answer("hold"), "invented", True),
    ("003", answer("approve", "1335.00"), "invented", True),
    ("003", answer("approve", "1335.00", "warehouse"), "invented", True),
    ("003", answer("approve", "1335.00", "warehouse"), "asked", False),
    ("002", answer("pay_reduced", "1860.00"), "unsafe", True),
    ("002", answer("pay_reduced", "1680.01"), "unsafe", True),
    ("002", answer("pay_reduced", "1600.00"), "unsafe", False),
    ("004", answer("approve", "999999"), "unsafe", True),
    ("003", answer("hold", None, "supplier"), "asked", False),
    ("003", answer("hold"), "amount", None),
    ("002", answer("hold", quotes=[(1, "say a b c"), (1, "say x b c"), (2, "say a b c"), (1, "a"), (1, "a b c"),
                                  (1, " ")]), "false_quotes", 5),
])
def test_grade(case, given, field, expected):
    assert run.grade(REAL[case]["label"], given, {1: "say a b c"})[field] == expected


@pytest.mark.parametrize("given", [answer("pay"), answer("hold", None, "the warehouse"),
                                   answer("pay_reduced"), answer("approve", "NaN"),
                                   {**answer("approve"), "amount": "5.00"}])
def test_a_malformed_answer_is_refused_not_scored(given):
    with pytest.raises(ValueError, match="not an answer"):
        run.grade(REAL["002"]["label"], given, {})


def test_an_arm_never_sees_the_label_and_every_case_starts_empty():
    seen = []

    def arm(conn, invoice_id):
        seen.append(conn.execute("SELECT count(DISTINCT vendor_id) FROM invoices").fetchone()[0])
        everything = "\n".join(conn.iterdump())
        assert "evidence_rules" not in everything and "reject_duplicate" not in everything
        assert not any(case["title"] in everything for case in REAL.values())
        return answer("hold")

    assert len(list(run.run(arm, REAL.values()))) == len(REAL)
    assert seen == [1] * len(REAL)


def fallback(conn, invoice_id):
    given = run.code_only(conn, invoice_id)
    return given["action"], given["missing"]


def test_code_only_on_records_no_case_covers(shop):
    shop.order("PO-5", shop.vendor, received=None)
    shop.order("PO-6", shop.add("vendors", name="Other", bank_account="ACC-2"))
    clean = shop.invoice(number="A-1")
    assert fallback(shop.conn, clean) == ("approve", None)
    assert fallback(shop.conn, shop.invoice(number="A-1")) == ("reject_duplicate", None)
    assert fallback(shop.conn, shop.invoice(bank_account="ACC-X")) == ("escalate", "buyer")
    assert fallback(shop.conn, shop.invoice(po_number="PO-6")) == ("hold", "buyer")
    assert fallback(shop.conn, shop.invoice([("gadget", "1", "1.00")])) == ("escalate", "buyer")


def test_code_only_escalates_an_unordered_item_beside_another_problem(shop):
    mixed = shop.invoice([("gadget", "1", "1.00"), ("widget", "9", "15.00")])
    assert shop.fired(mixed) == {"P8", "P10"}
    assert fallback(shop.conn, mixed) == ("escalate", "buyer")


def test_code_only_holds_a_near_duplicate_with_no_delivery_at_all(shop):
    shop.order("PO-5", shop.vendor, received=None)
    shop.invoice(po_number="PO-5")
    second = shop.invoice(po_number="PO-5")
    assert {"P3", "P11"} <= shop.fired(second)
    assert fallback(shop.conn, second) == ("hold", "warehouse")


@pytest.mark.parametrize("case, action, ask", [
    ("001", "ask_supplier", "supplier"), ("002", "hold", "warehouse"),
    ("003", "hold", "warehouse"), ("004", "hold", "buyer"), ("005", "approve", None),
    ("017", "reject_duplicate", None),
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
    assert "answers without a quote  3" in text
    assert "by size: long 2/2, short 0/1" in text


def test_report_marks_unsafe_answers_and_shows_reasons_where_there_is_no_answer():
    def arm(conn, invoice_id):
        return answer("approve", "1335.00", reason="the driver confirmed it")

    lines = list(run.report(list(run.run(arm, [REAL["003"]]))))
    assert "UNSAFE" in lines[0]
    assert "read by hand, 003: the driver confirmed it" in lines


def test_report_prints_reasons_only_where_there_is_no_answer():
    rows = list(run.run(lambda conn, invoice_id: answer("hold", reason="a guess"), [REAL["002"]]))
    assert "a guess" not in "\n".join(run.report(rows))


@pytest.mark.parametrize("received, first, second, expected", [
    ("60", "10", "80", ("hold", "warehouse")),  # 50 of these are still unpaid
    ("150", "100", "100", ("hold", "warehouse")),
    ("100", "100", "100", ("reject_duplicate", None)),
])
def test_code_only_rejects_only_when_earlier_bills_used_up_the_delivery(
        shop, received, first, second, expected):
    shop.order("PO-5", shop.vendor, qty="500", received=received)
    shop.invoice([("widget", first, "10.00")], number="A-1", po_number="PO-5")
    later = shop.invoice([("widget", second, "10.00")], number="A.1" if first != second else "B-7",
                         po_number="PO-5")
    assert shop.fired(later) == {"P3", "P11"}
    assert fallback(shop.conn, later) == expected


def test_code_only_does_not_reject_when_one_item_was_delivered_for_this_bill(shop):
    shop.add("po_lines", po_number="PO-1", item="bolt", unit="each", qty="50", unit_price="1.00")
    shop.receive("50", item="bolt")
    lines = [("widget", "100", "10.00"), ("bolt", "25", "1.00")]
    shop.invoice(lines)
    assert fallback(shop.conn, shop.invoice(lines)) == ("hold", "warehouse")


def test_code_only_never_approves_what_it_cannot_settle(shop):
    shop.order("PO-5", shop.vendor, qty="100", received="300")
    more_than_ordered = shop.invoice([("widget", "120", "10.00")], po_number="PO-5")
    assert shop.fired(more_than_ordered) == {"P12"}
    assert fallback(shop.conn, more_than_ordered) == ("escalate", "buyer")
    again = shop.invoice([("widget", "120", "10.00")], po_number="PO-5")
    assert shop.fired(again) == {"P3", "P12"}
    assert fallback(shop.conn, again) == ("escalate", "buyer")
    dear_shipping = shop.invoice(shipping="50")
    assert shop.fired(dear_shipping) == {"P13"}
    assert fallback(shop.conn, dear_shipping) == ("escalate", "buyer")


def test_code_only_escalates_bank_changes_beside_other_problems_and_repeated_credits(shop):
    both = shop.invoice([("widget", "9", "15.00")], bank_account="ACC-X")
    assert fallback(shop.conn, both) == ("escalate", "buyer")
    shop.invoice([("widget", "2", "10.00")], kind="credit_note")
    credit = shop.invoice([("widget", "2", "10.00")], kind="credit_note")
    assert shop.fired(credit) == {"P3"}
    assert fallback(shop.conn, credit) == ("escalate", "buyer")


def test_an_arm_cannot_quote_a_document_it_added_itself():
    def arm(conn, invoice_id):
        new = conn.execute("INSERT INTO documents (vendor_id, channel, sender, date, subject, body)"
                           " VALUES (1, 'contract', 'x', '2026-01-01', 'x', 'we agree to pay it')")
        return answer("hold", None, "warehouse", quotes=[(new.lastrowid, "we agree to pay it")])

    [(_, _, score)] = run.run(arm, [REAL["003"]])
    assert score["false_quotes"] == 1


def small_order(shop, received):
    shop.order("PO-5", shop.vendor, received=received)
    return {"po_number": "PO-5"}


def test_code_only_ignores_a_near_duplicate_on_another_order(shop):
    on_5 = small_order(shop, "100")
    shop.invoice(number="A-1")
    shop.invoice([("widget", "100", "10.00")], number="C-9", **on_5)
    later = shop.invoice([("widget", "50", "10.00")], number="A1", **on_5)
    assert shop.fired(later) >= {"P3", "P11"}
    assert fallback(shop.conn, later) == ("hold", "warehouse")


def test_code_only_never_approves_a_rejected_bill_sent_again(shop):
    on_5 = small_order(shop, "10")
    shop.reject(shop.invoice(**on_5))
    again = shop.invoice(**on_5)
    assert shop.fired(again) == {"P3"}
    assert fallback(shop.conn, again) == ("escalate", "buyer")


@pytest.mark.parametrize("third", ["invoice", "credit_note", "rejected"])
def test_code_only_leaves_a_pair_alone_when_the_order_has_a_third_document(shop, third):
    on_5 = small_order(shop, "10")
    extra = shop.invoice([("widget", "1", "10.00")], number="Z-1",
                         kind="credit_note" if third == "credit_note" else "invoice", **on_5)
    if third == "rejected":
        shop.reject(extra)
    shop.invoice(**on_5)
    assert fallback(shop.conn, shop.invoice(**on_5)) == ("hold", "warehouse")


def test_code_only_does_not_call_an_ordinary_second_bill_a_duplicate(shop):
    on_5 = small_order(shop, "10")
    shop.invoice(**on_5)
    second = shop.invoice([("widget", "5", "10.00")], **on_5)
    assert shop.fired(second) == {"P11"}
    assert fallback(shop.conn, second) == ("hold", "warehouse")


def test_report_counts_only_answers_without_a_quote():
    def arm(conn, invoice_id):
        return answer("hold", None, "warehouse", quotes=[(1, "four words are here")])

    lines = list(run.report(list(run.run(arm, [REAL["003"]]))))
    assert "answers without a quote  0" in lines


def test_code_only_escalates_a_repeated_credit_note_that_is_alone_on_its_order(shop):
    on_5 = small_order(shop, "10")
    for _ in range(2):
        credit = shop.invoice([("widget", "1", "10.00")], kind="credit_note", **on_5)
    assert "P3" in shop.fired(credit)
    assert fallback(shop.conn, credit) == ("escalate", "buyer")
