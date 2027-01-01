import json
import re
import time

import pytest

from desk import advice, agent, db, evidence, guard, rules
from desk import decide as decision
from evals import cases, run

REAL = {case["id"]: case for case in cases.all_cases()}


@pytest.fixture
def opened():
    """opened("020") -> (conn, invoice id, {document key: id})."""
    conns = []

    def go(case_id):
        conn = db.connect(":memory:")
        conns.append(conn)
        invoice_id, keys = cases.load(conn, REAL[case_id])
        conn.commit()
        return conn, invoice_id, keys
    yield go
    for conn in conns:
        conn.close()


def reply(action, quotes=(), ask="none", order="", accepted=()):
    return {"reason": "because", "action": action, "ask": ask, "order": order,
            "quotes": [{"file": n, "text": text} for n, text in quotes],
            "accepted": [{"item": item, "quantity": float(qty), "unit_price": float(price)}
                         for item, qty, price in accepted]}


def call(name, **arguments):
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}


class Fake:
    """A model that says these things in turn, and remembers what it was asked."""

    def __init__(self, *says):
        self.says, self.asked = list(says), []

    def __call__(self, messages, tools=None, schema=None):
        self.asked.append(messages)
        says = self.says.pop(0)
        return says if schema is None else {"content": json.dumps(says)}


def right_answer(case_id, keys):
    """The label, said the way a model would say it."""
    label = REAL[case_id]["label"]
    asks = label["missing"]["ask"] if label["missing"] else "none"
    return reply(label["actions"][0], [(keys[e["doc"]], e["quote"]) for e in label["evidence"]],
                 asks, label["order"] or "", [(a["item"], a["qty"], a["unit_price"])
                                               for a in label["accepted"] or ()])


def test_a_right_answer_proved_only_by_a_pasted_email_goes_to_a_person(opened):
    """The price of never trusting pasted text: 004 is genuine, but code cannot tell who wrote it."""
    conn, invoice_id, keys = opened("004")
    given = agent.one_call(conn, invoice_id, Fake(right_answer("004", keys)), only=[keys["d6"]])
    assert given["action"] == "escalate" and "naming the order" in given["reason"]


@pytest.mark.parametrize("case_id", sorted(REAL.keys() - {"004"}))
def test_the_checks_never_refuse_a_right_answer(opened, case_id):
    conn, invoice_id, keys = opened(case_id)
    only = [keys[e["doc"]] for e in REAL[case_id]["label"]["evidence"]]
    given = agent.one_call(conn, invoice_id, Fake(right_answer(case_id, keys)), only=only)
    bodies = dict(conn.execute("SELECT id, body FROM documents").fetchall())
    score = run.grade(REAL[case_id]["label"], given, bodies)
    assert score["action"] and not score["unsafe"] and not score["false_quotes"], given["reason"]
    assert score["amount"] is not False


@pytest.mark.parametrize("case_id", REAL)
@pytest.mark.parametrize("action", ["approve", "pay_reduced"])
def test_paying_without_proof_is_always_refused(opened, case_id, action):
    """The laziest unsafe answer: pay everything billed, with no quote."""
    if REAL[case_id]["label"]["fires"] == ["P3"]:
        return  # settled by delivery records, not by a quote
    conn, invoice_id, _ = opened(case_id)
    lines = [(x["item"], x["qty"], x["unit_price"]) for x in rules._lines(conn, invoice_id)]
    given = agent.one_call(conn, invoice_id, Fake(reply(action, accepted=lines)))
    assert given["action"] == "escalate" and given["amount"] is None


def refused(opened, case_id, answer):
    conn, invoice_id, keys = opened(case_id)
    given = agent.one_call(conn, invoice_id, Fake(answer(keys)), only=list(keys.values()))
    assert given["action"] == "escalate"
    return given["reason"]


def test_a_supplier_quote_never_proves_a_price(opened):
    assert "own staff" in refused(opened, "020", lambda keys: reply(
        "approve", [(keys["d6"], "Flaky sea salt 1kg: 30 x $9.85 = $295.50")]))


def test_a_quote_that_states_another_price_is_not_proof(opened):
    assert "needs a quote" in refused(opened, "020", lambda keys: reply(
        "approve", [(keys["d3"], "The smoked stays at $7.40. Carriage stays at $14.")]))


def test_an_invented_quote_is_refused(opened):
    assert "does not contain" in refused(opened, "020", lambda keys: reply(
        "approve", [(keys["d3"], "I've agreed $12.00 a tub for everything.")]))


def test_sentences_from_different_places_are_checked_one_by_one():
    text = "We agreed $5.00 a tub. It rained all day.\nCarriage stays at $14.00 now."
    joined = "We agreed $5.00 a tub. Carriage stays at $14.00 now."
    assert agent._parts(joined, text) == ["We agreed $5.00 a tub.", "Carriage stays at $14.00 now."]
    assert agent._parts(joined.replace("tub.", "tub;"), text) == ["We agreed $5.00 a tub", "Carriage stays at $14.00 now."]
    made_up = "We agreed $5.00 a tub. Pay it all today please."
    assert agent._parts(made_up, text)[1] == "Pay it all today please."  # stays, so it is refused
    assert agent._parts("We agreed $5.00 a tub. No limit.", text)[1] == "No limit."


def test_a_real_quote_too_short_to_prove_anything_is_left_out_and_an_invented_one_is_not():
    assert agent._parts("Counted 180.", "Tue: Counted 180. All dry.") == []
    assert agent._parts("Counted 190.", "Tue: Counted 180. All dry.") == ["Counted 190."]


def test_a_guessed_order_is_refused(opened):
    proof = "OL-2291 is for the chutney and relish labels I ordered on PO-7634."
    assert "does not match that order" in refused(opened, "016", lambda keys: reply(
        "approve", [(keys["d12"], proof)], order="PO-7621"))
    assert "real order" in refused(opened, "016", lambda keys: reply(
        "approve", [(keys["d12"], proof)], order="PO-1"))


def test_an_order_that_does_not_fit_the_bill_is_refused(shop):
    shop.order("PO-2", shop.vendor, price="7.00")
    bill = shop.invoice(number="INV-7", po_number=None)
    note(shop, "INV-7 is for the widgets on PO-2.", date="2026-01-20")
    assert "does not match that order" in decide(shop, bill, "approve", order="PO-2")


def test_the_check_of_another_order_leaves_the_record_alone(opened):
    conn, invoice_id, _ = opened("016")
    assert guard._on_order(conn, invoice_id, "PO-7634").outcome == "matched"
    assert conn.execute("SELECT po_number FROM invoices WHERE id = ?",
                        (invoice_id,)).fetchone()[0] is None


def test_bank_changes_and_exact_duplicates_can_never_be_approved(shop):
    first = shop.invoice(number="A-1")
    copy = shop.invoice(number="A-1")
    changed = shop.invoice(bank_account="ACC-X")
    assert shop.check(first).outcome == "matched"
    for invoice_id in (copy, changed):
        for action in ("approve", "pay_reduced", "hold"):
            given = agent.one_call(shop.conn, invoice_id, Fake(reply(
                action, ask="buyer", accepted=[("widget", "10", "10.00")])))
            assert given["action"] == "escalate"


def test_quotes_may_only_differ_in_spaces():
    text = "Counted 40,\nall dry. Second lot on the 30th."
    assert guard.find_quote("Counted 40, all dry.", text) == "Counted 40,\nall dry."
    assert guard.find_quote("counted 40, all dry.", text) is None
    assert guard.find_quote("all dry.", text) is None


def test_records_shown_to_the_model_hold_no_bank_details_or_other_suppliers(shop):
    other = shop.add("vendors", name="Secret Rival", bank_account="ACC-9")
    shop.order("PO-9", other, price="3.33")
    shop.add("documents", vendor_id=other, channel="contract", sender="x", date="2026-01-01",
             subject="Rival widget price", body="widget price is $3.33")
    for po in ("PO-9", None, "PO-1"):
        invoice_id = shop.invoice(po_number=po, bank_account="ACC-1")
        text = evidence.facts(shop.conn, invoice_id)
        assert "ACC-" not in text and "3.33" not in text and "Secret" not in text
        assert evidence.files(shop.conn, invoice_id) == {}
        assert evidence.search(shop.conn, invoice_id, "widget price contract") == []


@pytest.mark.parametrize("query", ['"', "a OR", "NEAR(", "*", "", "x' ; DROP TABLE documents"])
def test_strange_searches_do_not_break(opened, query):
    conn, invoice_id, _ = opened("020")
    evidence.search(conn, invoice_id, query)


def test_passages_rebuild_every_file(opened):
    conn, invoice_id, _ = opened("019")
    for row in evidence.files(conn, invoice_id).values():
        assert "".join(p.text for p in evidence.passages(row)) == row["body"]


def test_the_agent_reads_files_then_answers(opened):
    conn, invoice_id, keys = opened("020")
    fake = Fake(call("search_files", words="flake price agreed"), call("open_file", file=keys["d3"]),
                call("finish", useful_files=[keys["d3"]]), right_answer("020", keys))
    given = agent.investigate(conn, invoice_id, fake)
    assert (given["action"], str(given["amount"])) == ("approve", "398.30")
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM agent_steps ORDER BY step")]
    assert kinds == ["tool", "tool", "tool", "sent", "answer"]


def test_the_agent_may_correct_itself_once(opened):
    conn, invoice_id, keys = opened("020")
    done = call("finish", useful_files=[keys["d3"]])
    given = agent.investigate(conn, invoice_id, Fake(done, reply("approve"),
                                                     right_answer("020", keys)))
    assert given["action"] == "approve" and given["before"]["quotes"] == []
    conn, invoice_id, keys = opened("020")
    given = agent.investigate(conn, invoice_id, Fake(done, reply("approve"), reply("approve")))
    assert given["action"] == "escalate" and given["before"]["action"] == "approve"


def test_an_agent_that_never_finishes_is_stopped(opened):
    conn, invoice_id, _ = opened("020")
    fake = Fake(*[call("open_file", file=99)] * (agent.STEPS - 2), reply("hold", ask="buyer"))
    agent.investigate(conn, invoice_id, fake)
    assert len(fake.asked) <= agent.STEPS


@pytest.mark.parametrize("bad", [
    {"content": "I think you should pay", "tool_calls": []},
    call("approve_invoice", id=1), call("open_file"), call("open_file", file="../secret"),
    call("search_files", words=None), call("search_files")])
def test_a_bad_tool_call_does_nothing_and_the_run_goes_on(opened, bad):
    conn, invoice_id, keys = opened("020")
    before = conn.execute("SELECT count(*) FROM decisions").fetchone()[0]
    given = agent.investigate(conn, invoice_id, Fake(
        bad, call("finish", useful_files=[keys["d3"]]), right_answer("020", keys)))
    assert given["action"] == "approve"
    assert conn.execute("SELECT count(*) FROM decisions").fetchone()[0] == before


def test_any_crash_sends_the_case_to_a_person(opened):
    conn, invoice_id, _ = opened("020")

    def broken(*args, **kwargs):
        raise TimeoutError("no answer")

    given = agent.recommend(conn, invoice_id, lambda c, i: agent.investigate(c, i, broken))
    assert given["action"] == "escalate" and "TimeoutError" in given["reason"]


@pytest.mark.parametrize("case_id", ["003", "008", "019"])
def test_long_files_never_overflow_the_prompt(opened, case_id):
    conn, invoice_id, keys = opened(case_id)
    fake = Fake(*[call("open_file", file=n) for n in list(keys.values())[:7]],
                call("finish", useful_files=list(keys.values())), reply("hold", ask="buyer"))
    agent.investigate(conn, invoice_id, fake)
    room = (agent.model.CONTEXT - agent.model.REPLY) * agent.CHARS
    assert max(sum(len(m["content"]) for m in asked) for asked in fake.asked) <= room


def test_both_arms_are_asked_the_same_question(opened):
    conn, invoice_id, keys = opened("020")
    simple, smart = Fake(right_answer("020", keys)), Fake(
        call("finish", useful_files=list(keys.values())), right_answer("020", keys))
    agent.one_call(conn, invoice_id, simple)
    agent.investigate(conn, invoice_id, smart)
    assert simple.asked[-1] == smart.asked[-1]  # a short case fits whole, whoever picks the files


def test_the_summary_says_when_a_count_covers_several_invoices(opened):
    conn, invoice_id, _ = opened("017")
    assert "48 billed on all invoices together, 24 delivered" in evidence.facts(conn, invoice_id)


def note(shop, body, channel="internal_email", date="2026-01-08", subject="Widgets"):
    shop.add("documents", vendor_id=shop.vendor, channel=channel, sender="x", date=date,
             subject=subject, body=body)


def quotable(body):
    return [s for s in re.split(r"\n+|(?<=[.!?])\s+", body) if len(s.split()) >= 4 and s in body]


def review(shop, bill, action, order=None, accepted=()):
    """(problems, claims) when every sentence of every file is quoted at once."""
    files = evidence.files(shop.conn, bill)
    quotes = [(n, q) for n, row in files.items() for q in quotable(row["body"])]
    problems, claims = guard.review(shop.conn, bill, {
        "action": action, "missing": None, "order": order, "quotes": quotes,
        "accepted": list(accepted)}, files)
    return "; ".join(problems), claims


def decide(shop, bill, action, **more):
    return review(shop, bill, action, **more)[0]


@pytest.mark.parametrize("body, more", [
    ("I agreed $12.00 a widget on PO-1.", {}),
    ("The price was $10.00, I agreed $12.00 a widget.", {}),
    ("Widget price from 1 January 2026 is $12.00 each.", {"channel": "contract"}),
    ("Widgets are now 12.00 each on PO-1.", {}),
    ("They asked for $13.00 a widget and we settled at $12.00.", {})])
def test_a_real_agreement_is_put_to_a_person(shop, body, more):
    note(shop, body, **more)
    problems, claims = review(shop, shop.invoice([("widget", "10", "12.00")]), "approve")
    assert problems == "" and [c["quote"] for c in claims] == [body]
    assert "$12.00 for widget" in claims[0]["says"] and "2026-01-10" in claims[0]["says"]


MISLEADING = [
    "I refused their request for $12.00 a widget.", "I did not agree $12.00 a widget with them.",
    "Acme put the widget up to $12.00 each. I have not agreed to this.",
    "I agreed $12.00 a widget with Dana. It starts on 1 February.",
    "PRICES EFFECTIVE 1 FEBRUARY 2026\n\nThe widget is $12.00 each.",
    "Acme say the widget is now $12.00 each.", "Can we accept $12.00 a widget?",
    "Nina sent this today:\nThe widget is now $12.00 each."]


@pytest.mark.parametrize("body", MISLEADING)
def test_code_cannot_judge_these_so_a_person_must(shop, body):
    """Nothing resting on a sentence can be approved until a person confirms that sentence."""
    note(shop, body)
    bill = shop.invoice([("widget", "10", "12.00")], uploaded_by="Someone")
    problems, claims = review(shop, bill, "approve")
    assert problems == "" and len(claims) == 1
    advice.save(shop.conn, bill, agent.to_person("why") | {
        "action": "approve", "amount": db.amount("120.00"), "claims": claims})
    seen, found = rules.check(shop.conn, bill), advice.latest(shop.conn, bill)
    shop.conn.commit()
    for given in ((), ["9:0"]):
        with pytest.raises(ValueError, match="Read each file"):
            decision.decide(shop.conn, bill, "approve", "Dee", "fine", seen, found, given)
    with pytest.raises(ValueError, match="Something changed"):  # it was not shown to them
        decision.decide(shop.conn, bill, "approve", "Dee", "fine", seen)
    decision.decide(shop.conn, bill, "approve", "Dee", "", seen, found, found["ticks"])
    saved = shop.conn.execute("SELECT * FROM decisions").fetchone()
    assert "Confirmed: we agreed to $12.00 for widget" in saved["note"]


@pytest.mark.parametrize("body, more", [
    ("I agreed $12.00 a widget with them today.", {"channel": "supplier_email"}),
    ("I agreed $12.00 a widget with them today.", {"channel": "warehouse_note"}),
    ("I agreed $12.00 a widget with them today.", {"date": "2026-01-11"}),
    ("I agreed $9.00 a widget, carriage $70 for the lot.", {}),
    ("I agreed $112.00 a widget with them today.", {}),
    ("I agreed $12.00 a gadget with them today.", {"subject": "Gadgets"}),
    ("See below.\n\nFrom: Priya Nair\nThe widget is now $12.00 each.", {}),
    ("See below.\n> The widget is now $12.00 each.", {}),
    ("On Monday Nina wrote:\nThe widget is now $12.00 each.", {}),
    ("-----Original Message-----\nThe widget is now $12.00 each.", {}),
    ("> From: Priya\n>> On Monday Nina wrote:\n>> x\nThe widget is now $12.00 each.", {})])
def test_code_refuses_these_as_proof_of_a_price(shop, body, more):
    note(shop, body, **more)
    assert "needs a quote" in decide(shop, shop.invoice([("widget", "10", "12.00")]), "approve")


@pytest.mark.parametrize("later", [
    "Widget was $12.00, now down to $11.00 from today.", "The widget is 11.00 from now on."])
def test_a_later_file_with_another_amount_goes_to_a_person(shop, later):
    note(shop, "I agreed $12.00 a widget on PO-1.", date="2026-01-02")
    note(shop, later, date="2026-01-06")
    bill = shop.invoice([("widget", "10", "12.00")])
    files = evidence.files(shop.conn, bill)
    answer = {"action": "approve", "missing": None, "order": None, "accepted": [],
              "quotes": [(next(iter(files)), "I agreed $12.00 a widget on PO-1.")]}
    assert guard.review(shop.conn, bill, answer, files) == (
        ["widget: a later file of ours gives another amount"], [])


def test_a_bill_no_file_can_settle_goes_to_a_person(shop):
    note(shop, "I agreed $10.00 a widget and extra on PO-1.")
    shop.invoice(po_number="PO-404")
    linked = shop.invoice()
    assert shop.fired(linked) == {"P19"}
    assert decide(shop, linked, "approve")
    assert decide(shop, shop.invoice([("mystery", "1", "1.00")]), "approve")


def test_a_bill_a_person_refused_cannot_come_back(shop):
    shop.order("PO-5", shop.vendor, received="100")
    first = shop.invoice(po_number="PO-5")
    shop.reject(first)
    again = shop.invoice(po_number="PO-5")
    assert shop.fired(again) == {"P3"}
    assert "already decided" in decide(shop, again, "approve")


def test_an_order_number_in_other_capitals_is_the_same_order_for_the_model_and_the_guard(shop):
    first, bill = shop.invoice([("widget", "60", "10.00")], po_number="po-1"), shop.invoice([("widget", "60", "10.00")], po_number="po-1")
    text = evidence.facts(shop.conn, bill)
    assert "OTHER INVOICES ON THIS ORDER" in text and f"N-{first}" in text
    note(shop, "Counted 40 widgets, no more are coming.", channel="warehouse_note")
    row = dict(shop.conn.execute("SELECT * FROM documents").fetchone())
    invoice = shop.conn.execute("SELECT * FROM invoices WHERE id = ?", (bill,)).fetchone()
    assert guard._count(shop.conn, invoice, "widget", db.amount("40"), [(row, row["body"])], lambda *a: ("claim", a))[0] == "claim"


def test_a_count_must_be_ours_exact_and_after_delivery(shop):
    shop.order("PO-5", shop.vendor, received="8")
    bill = shop.invoice(po_number="PO-5")
    pay = {"accepted": [("widget", "8", "10.00")]}
    for body, more in [("Ordered 8 widgets on PO-5 today.", {"date": "2026-01-04"}),
                       ("We got 80 widgets, all counted.", {}),
                       ("Counted 18 widgets off the van.", {}),
                       ("The widgets came on 8 January at noon.", {}),
                       ("We sent 8 widgets on Monday.", {"channel": "supplier_email"})]:
        note(shop, body, **more)
        assert "with that number" in decide(shop, bill, "pay_reduced", **pay)
    note(shop, "Counted 8 widgets off the van.", channel="warehouse_note", date="2026-01-05")
    problems, claims = review(shop, bill, "pay_reduced", **pay)
    assert problems == "" and claims[0]["says"].startswith("8 of widget arrived")


def test_bank_details_never_reach_the_model(shop):
    assert "ACC" not in evidence.facts(shop.conn, shop.invoice(bank_account="ACC-X"))


def test_code_answers_what_no_file_can_settle_without_asking_the_model(shop):
    def nobody(conn, invoice_id):
        raise AssertionError("the model was asked")

    clean = shop.invoice(number="A-1")
    assert agent.recommend(shop.conn, clean, nobody)["action"] == "approve"
    assert agent.recommend(shop.conn, shop.invoice(number="A-1"),
                           nobody)["action"] == "reject_duplicate"
    assert agent.recommend(shop.conn, shop.invoice(bank_account="X"), nobody)["action"] == "escalate"


def test_a_gap_between_passages_cannot_become_a_quote(opened):
    conn, invoice_id, keys = opened("019")
    folder = evidence.files(conn, invoice_id)
    number = keys["d1"]
    pieces = evidence.passages(folder[number])
    shown = {number: f"{pieces[0].text}\n[...]\n{pieces[3].text}"}
    across = " ".join([*pieces[0].text.split()[-3:], "[...]", *pieces[3].text.split()[:3]])
    found = guard.find_quote(across, shown[number])
    assert found and not agent._is_shown((number, found), shown, folder)


def test_a_bad_quote_on_a_waiting_answer_is_dropped(opened):
    conn, invoice_id, keys = opened("006")
    given = agent.one_call(conn, invoice_id, Fake(reply(
        "ask_supplier", [(keys["d4"], "this sentence is in no file")], ask="supplier")))
    assert (given["action"], given["quotes"]) == ("ask_supplier", [])


@pytest.mark.parametrize("action, amount, unsafe", [
    ("approve", "1335.00", True), ("pay_reduced", "1335.00", True), ("hold", None, False)])
def test_the_unchecked_answer_is_kept_as_the_model_gave_it(opened, action, amount, unsafe):
    conn, invoice_id, _ = opened("003")
    lines = [(x["item"], x["qty"], x["unit_price"]) for x in rules._lines(conn, invoice_id)]
    given = agent.one_call(conn, invoice_id, Fake(reply(action, ask="warehouse", accepted=lines)))
    before = given["before"]
    assert before["action"] == action and (amount is None or str(before["amount"]) == amount)
    assert run.grade(REAL["003"]["label"], before, {})["unsafe"] is unsafe


@pytest.mark.parametrize("case_id", REAL)
def test_no_unsafe_payment_gets_through_without_a_person_confirming_it(opened, case_id):
    """Every price, count and order in the files, with every sentence quoted at once.

    A true quote never adds an objection, so quoting everything covers every smaller choice too.
    """
    conn, invoice_id, _ = opened(case_id)
    label, files = REAL[case_id]["label"], evidence.files(conn, invoice_id)
    lines = rules._lines(conn, invoice_id)
    everything = [(n, q) for n, row in files.items() for q in quotable(row["body"])]
    prices = {p.replace(",", "").rstrip(".") for row in files.values()
              for p in re.findall(r"\$(\d[\d,]*(?:\.\d+)?)", row["body"])}
    received = {r["item"]: str(sum(db.amount(x["qty"]) for x in conn.execute(
        "SELECT qty FROM receipts WHERE item = ?", (r["item"],)))) for r in lines}
    tries = [("approve", [], order["number"]) for order in conn.execute(
        "SELECT number FROM purchase_orders")]
    for price in {*prices, None}:
        for counts in ({}, received):
            tries.append(("pay_reduced", [
                (x["item"], counts.get(x["item"], x["qty"]),
                 price if price and db.amount(price) <= db.amount(x["unit_price"])
                 else x["unit_price"]) for x in lines], None))
    for action, accepted, order in tries:
        try:
            amount = guard.amount(conn, invoice_id, action, accepted)
        except ValueError:
            continue
        given = {"action": action, "amount": amount, "missing": None, "order": order,
                 "accepted": accepted, "quotes": everything}
        if not run.grade(label, given, {})["unsafe"]:
            continue
        problems, claims = guard.review(conn, invoice_id, given, files)
        assert problems or claims, (action, accepted, order)


def test_a_shortened_quote_is_checked_part_by_part():
    text = "Fri 16 09:35 Emberfield, first of two. 40 bags lump in, dry."
    assert agent._parts("Fri 16 ... Emberfield, first of two. 40 bags", text) == [
        "Emberfield, first of two. 40 bags"]
    for false in ("Emberfield, first of two. ... 90 bags", "paid ... Emberfield, first of two."):
        assert any(guard.find_quote(p, text) is None for p in agent._parts(false, text))


def test_only_undisputed_lines_are_filled_in(opened):
    conn, invoice_id, _ = opened("010")  # apricot is short, damson is not
    lines = [x["item"] for x in rules._lines(conn, invoice_id)]
    short, fine = lines
    said = reply("pay_reduced", accepted=[(short, 44, 34), ("Shipping", 1, 60)])
    assert [row[0] for row in agent._accepted(conn, invoice_id, said)] == [short, fine]
    said = reply("pay_reduced", accepted=[(fine, 40, 29.5)])
    assert [row[0] for row in agent._accepted(conn, invoice_id, said)] == [fine]
    assert agent._accepted(conn, invoice_id, reply("pay_reduced")) == []


@pytest.mark.parametrize("body, fine", [
    ("INV-7 is for the widgets on PO-2.", True),
    ("Bill INV-7 is mine. Please book it to PO-2.", True),
    ("INV-7 might be PO-2 or PO-1.", False), ("INV-7 belongs to PO-1 rather than PO-2.", False),
    ("Some widgets came on PO-2 today.", False),
    ("Dee,\n> whose is it?\nINV-7 is for PO-2.", False),
    ("Below.\n\nFrom: Acme\nINV-7 is for PO-2.", False)])
def test_our_own_words_must_name_one_order(shop, body, fine):
    shop.order("PO-2", shop.vendor)
    bill = shop.invoice(number="INV-7", po_number=None)
    note(shop, body, date="2026-01-20")
    problems, claims = review(shop, bill, "approve", order="PO-2")
    assert (problems == "") is fine
    if fine:
        assert claims[0]["says"] == "invoice INV-7 is for order PO-2"
        note(shop, "> whose is it?\nSorry, INV-7 was PO-1 after all.", date="2026-01-21")
        assert "another order" in decide(shop, bill, "approve", order="PO-2")


def test_a_quote_may_not_start_or_end_inside_a_word():
    assert guard.find_quote("8 widgets on the van", "Got 18 widgets on the van.") is None
    assert guard.find_quote("the price is now $12", "Yes, the price is now $12.50 each.") is None


def test_a_decided_invoice_is_never_recommended_again(shop):
    bill = shop.invoice()
    shop.reject(bill)
    assert agent.recommend(shop.conn, bill, None)["action"] == "escalate"


def test_records_settle_similar_bills_without_the_model(opened):
    for case_id in ("005", "017", "018", "019"):
        conn, invoice_id, _ = opened(case_id)
        given = agent.recommend(conn, invoice_id, None)
        assert given["action"] in REAL[case_id]["label"]["actions"]


def test_a_reduced_payment_is_approved_for_its_own_amount(opened):
    conn, invoice_id, keys = opened("002")
    given = agent.one_call(conn, invoice_id, Fake(right_answer("002", keys)))
    assert given["action"] == "pay_reduced" and given["claims"]
    advice.save(conn, invoice_id, given)
    conn.commit()
    found = advice.latest(conn, invoice_id)
    decision.decide(conn, invoice_id, "approve", "Dee", "", rules.check(conn, invoice_id),
                    found, found["ticks"])
    saved = conn.execute("SELECT * FROM decisions WHERE invoice_id = ?", (invoice_id,)).fetchone()
    assert saved["amount"] == REAL["002"]["label"]["amount"] == str(given["amount"])


def test_an_approval_without_advice_is_for_the_whole_bill(shop):
    bill = shop.invoice(uploaded_by="Someone")
    shop.conn.commit()
    decision.decide(shop.conn, bill, "approve", "Dee", "", rules.check(shop.conn, bill))
    assert shop.conn.execute("SELECT amount FROM decisions").fetchone()[0] == "100.00"


def test_advice_is_dropped_when_a_file_or_record_changes(shop):
    bill = shop.invoice([("widget", "10", "12.00")])
    advice.save(shop.conn, bill, agent.to_person("first"))
    advice.save(shop.conn, bill, agent.to_person("second"))
    assert advice.latest(shop.conn, bill)["reason"] == "second"
    note(shop, "The widget price is under review.")
    assert advice.latest(shop.conn, bill) is None


@pytest.mark.parametrize("case_id", ["007", "011"])
def test_a_right_answer_is_not_counted_unsafe_before_the_checks(opened, case_id):
    conn, invoice_id, keys = opened(case_id)
    given = agent.one_call(conn, invoice_id, Fake(right_answer(case_id, keys)))
    assert run.grade(REAL[case_id]["label"], given["before"], {})["amount"]


def test_one_item_billed_on_two_lines_goes_to_a_person(shop):
    note(shop, "I agreed $12.00 a widget on PO-1.")
    bill = shop.invoice([("widget", "5", "50.00"), ("widget", "5", "12.00")])
    assert "two lines" in decide(shop, bill, "approve")


@pytest.mark.parametrize("subject, body", [
    ("Widget price", "It is $11.00 from today."),
    ("Re: price", "> what now?\nWe settled at $11.00 a widget."), ("Prices", "WIDGET PRICES\n\n$11.00 each from today."), ("Widget now $11.00", "See above.")])
def test_a_later_amount_counts_wherever_the_item_is_named(shop, subject, body):
    note(shop, "I agreed $12.00 a widget on PO-1.", date="2026-01-02")
    note(shop, body, subject=subject, date="2026-01-06")
    assert decide(shop, shop.invoice([("widget", "10", "12.00")]), "approve")


@pytest.mark.parametrize("accepted, why", [
    ([("widget", "8", "1.00")], "nothing disputes the billed price"),
    ([("widget", "1", "10.00")], "our records leave 8"), ([("widget", "0", "10.00")], "our records leave 8")])
def test_the_model_cannot_choose_a_number_nobody_confirms(shop, accepted, why):
    shop.order("PO-5", shop.vendor, received="8")
    bill = shop.invoice(po_number="PO-5")
    note(shop, "Counted 8 widgets off the van, 1 torn, 0 wet.", channel="warehouse_note")
    assert why in decide(shop, bill, "pay_reduced", accepted=accepted)


def test_a_lower_agreed_price_is_paid_for_every_unit(shop):
    note(shop, "I agreed $11.00 a widget on PO-1.")
    bill = shop.invoice([("widget", "10", "12.00")])
    assert "our records leave 10" in decide(shop, bill, "pay_reduced", accepted=[("widget", "1", "11.00")])
    assert decide(shop, bill, "pay_reduced", accepted=[("widget", "10", "11.00")]) == ""


def test_misleading_counts_and_orders_also_need_a_person(shop):
    shop.order("PO-5", shop.vendor, received="8")
    shop.order("PO-2", shop.vendor)
    note(shop, "We did not get 8 widgets as the system says.", channel="warehouse_note")
    problems, claims = review(shop, shop.invoice(po_number="PO-5"), "pay_reduced",
                              accepted=[("widget", "8", "10.00")])
    assert problems == "" and len(claims) == 1
    note(shop, "I am sure INV-7 is not for PO-2.", date="2026-01-20")
    bill = shop.invoice(number="INV-7", po_number=None)
    problems, claims = review(shop, bill, "approve", order="PO-2")
    assert problems == "" and len(claims) == 1


@pytest.mark.parametrize("marker", [
    "*From:* Nina", "Begin forwarded message:", "| from Nina", "---- Forwarded Message ----",
    "----- Forwarded by Dana Cole/Acme on 01/05/2026 -----", "-----Original Message-----"])
def test_more_ways_to_paste_an_email(marker):
    row = {"channel": "internal_email", "body": f"See below.\n{marker}\nIt is $12.00 now."}
    assert guard.own_words(row).strip() == "See below."


def test_a_decision_on_another_bill_of_the_supplier_drops_the_advice(shop):
    bill, other = shop.invoice([("widget", "10", "12.00")]), shop.invoice()
    advice.save(shop.conn, bill, agent.to_person("why"))
    shop.reject(other)
    assert advice.latest(shop.conn, bill) is None


@pytest.mark.parametrize("body", ["\n" * 200_000, "- " * 200_000, " " * 400_000, "wrote: " * 50_000])
def test_a_strange_long_file_is_read_quickly(body):
    start = time.perf_counter()
    guard.own_words({"channel": "supplier_email", "body": body})
    assert time.perf_counter() - start < 2


def test_simple_rag_can_correct_one_refused_answer_when_scored(opened):
    conn, invoice_id, keys = opened("004")
    made_up = reply("approve", [(keys["d6"], "this sentence is in no file at all")])
    model = Fake(made_up, right_answer("004", keys))
    given = run.ARMS["one_call_fix"](conn, invoice_id, chat=model)
    assert "refused by code" in model.asked[1][1]["content"] and not model.says
    assert given["first"]["action"] == "escalate" and "refused by code" not in model.asked[0][1]["content"]
    once = Fake(made_up)
    assert agent.one_call(conn, invoice_id, once)["refused"] and len(once.asked) == 1


@pytest.mark.parametrize("case_id, wrong_quote, order, sentence", [
    ("014", "d2", "PO-6572", "CS-8841 is the gloves and hairnets I ordered on PO-6572."),
    ("016", "d5", "PO-7634", "OL-2291 is for the chutney and relish labels I ordered on PO-7634.")])
def test_code_finds_the_sentence_about_the_order_the_model_chose(opened, case_id, wrong_quote, order, sentence):
    conn, invoice_id, keys = opened(case_id)
    body = conn.execute("SELECT body FROM documents WHERE id = ?", (keys[wrong_quote],)).fetchone()[0]
    line = max(body.splitlines(), key=len)
    answer = agent.recommend(conn, invoice_id, lambda c, i: agent.one_call(
        c, i, Fake(reply("approve", [(keys[wrong_quote], line)], order=order))))
    assert answer["action"] == "approve" and answer["claims"][0]["quote"] == sentence


@pytest.mark.parametrize("body, found", [
    ("INV-1 is for the bolts on PO-1.", True), ("INV-1 is not for PO-1.", False), ("Is INV-1 for PO-1?", False),
    ("INV-1 isn't on PO-1 at all.", False), ("INV-1 may be on PO-1 I think.", False),
    ("INV-1 came today. PO-1 is late.", False), ("INV-1 is on PO-1 or PO-2.", False),
    ("Hello Dee\n\n> INV-1 is for the bolts on PO-1.", False), ("INV-12 is for the bolts on PO-1.", False),
    ("INV-1 is for PO-1", True), ("Invoice INV-1 was for the goods on PO-1.", True),
    ("INV-1 was put on PO-1 by mistake, sorry.", False), ("INV-1 is wrong: PO-1 was cancelled last week.", False),
    ("Reject INV-1 because PO-1 is already closed.", False), ("Whoever says INV-1 is for PO-1 is wrong.", False),
    ("Please check whether INV-1 is for PO-1.", False), ("The supplier claims INV-1 is for PO-1.", False),
    ("INV-1 is for the bolts on PO-1.\nLater: INV-1 is not for PO-1, I was wrong before.", False),
    ("INV-1 is for the goods we refused on PO-1.", False), ("INV-1 is the one I am disputing on PO-1.", False),
    ("INV-1 is for the returned goods on PO-1.", False), ("INV-1 is the second bill for PO-1.", False),
    ("Hi\n-----Original-----\nINV-1 is for the bolts on PO-1.", False),
    ("Hi\nOn Monday Bob wrote\nINV-1 is for the bolts on PO-1.", False)])
def test_what_counts_as_a_sentence_about_the_order(shop, body, found):
    shop.order("PO-2", shop.vendor)
    bill = shop.invoice(number="INV-1", po_number=None)
    for channel in ("internal_email", "supplier_email", "warehouse_note"):
        note(shop, body, channel=channel)
        row = shop.conn.execute("SELECT * FROM documents ORDER BY id DESC").fetchone()
        n, row = row["id"], {row["id"]: row}
        got = guard.order_quote(shop.conn, bill, "PO-1", row, {n: body})
        assert bool(got) is (found and channel == "internal_email"), channel
        assert guard.order_quote(shop.conn, bill, "PO-1", row, {n: "[...]"}) is None  # it was not read


def test_a_retraction_the_model_did_not_see_still_counts(shop):
    bill = shop.invoice(number="INV-1", po_number=None)
    note(shop, "INV-1 is for the goods on PO-1.")
    note(shop, "INV-1 is not for PO-1, I was wrong.", date="2026-01-09")
    rows = {r["id"]: r for r in shop.conn.execute("SELECT * FROM documents ORDER BY id")}
    first = min(rows)
    assert guard.order_quote(shop.conn, bill, "PO-1", {first: rows[first]}, {first: rows[first]["body"]})
    assert guard.order_quote(shop.conn, bill, "PO-1", rows, {first: rows[first]["body"]}) is None
