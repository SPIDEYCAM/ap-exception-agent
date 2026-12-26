import json

import pytest

from desk import agent, db, evidence, guard, rules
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


@pytest.mark.parametrize("case_id", REAL)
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


def test_a_guessed_order_is_refused(opened):
    proof = "OL-2291 is for the chutney and relish labels I ordered on PO-7634."
    assert "naming both" in refused(opened, "016", lambda keys: reply(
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
    assert kinds == ["tool", "tool", "tool", "answer"]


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


def decide(shop, bill, action, order=None, accepted=()):
    """The guard's objections when every sentence of every file is quoted at once."""
    files = evidence.files(shop.conn, bill)
    quotes = [(n, q) for n, row in files.items() for q in quotable(row["body"])]
    return "; ".join(guard.problems(shop.conn, bill, {
        "action": action, "missing": None, "order": order, "quotes": quotes,
        "accepted": list(accepted)}, files))


def quotable(body):
    return [s for s in guard._sentences(body) if len(s.split()) >= 4]


@pytest.mark.parametrize("body, more", [
    ("I agreed $12.00 a widget on PO-1.", {}),
    ("Widget price from 1 January 2026 is $12.00 each.", {"channel": "contract"}),
    ("The new widget price is $12.50, carriage $20.", {}),
    ("Widgets are now $12.00 on PO-1.", {}),
    ("Item: widget, order PO-1.\nFrom 1 January 2026 the price is $12.00 each.", {"channel": "contract"}),
])
def test_a_real_agreement_allows_the_price(shop, body, more):
    note(shop, body, **more)
    assert decide(shop, shop.invoice([("widget", "10", "12.00")]), "approve") == ""


@pytest.mark.parametrize("body, more", [
    ("I refused their request for $12.00 a widget.", {}),
    ("I did not agree $12.00 a widget with them.", {}),
    ("They asked for $12.00 a widget, will ring them.", {}),
    ("I agreed $12.00 a widget from 1 February.", {}),
    ("Widget price is $12.00 each, effective 2026-02-01.", {"channel": "contract"}),
    ("Widget price is $12.00 each until 31 December 2025.", {"channel": "contract"}),
    ("I agreed $12.00 a widget on PO-2 only.", {}),
    ("PRICES EFFECTIVE 1 FEBRUARY 2026\nWidget: $12.00 each", {"channel": "contract"}),
    ("PRICES EFFECTIVE 1 FEBRUARY 2026\n\nWidget: $12.00 each", {"channel": "contract"}),
    ("Valid until 31 December 2025\nWidget: $12.00 each", {"channel": "contract"}),
    ("I agreed $12.00 a widget from February.", {}),
    ("I agreed $12.00 a widget from next month.", {}),
    ("I agreed $12.00 a widget with effect 1 February.", {}),
    ("I agreed $12.00 a widget from 01/02/2026.", {}),
    ("Acme say the widget is now $12.00 each.", {}),
    ("Can we accept $12.00 a widget?", {}),
    ("See below.\n\nFrom: Acme\nThe widget is now $12.00 each.", {}),
    ("See below.\n> The widget is now $12.00 each.", {}),
    ("Prices agreed: widget $9.00, sprocket $12.00.", {}),
    ("Widget 500g is agreed: small tin $9.00, big drum $12.00.", {}),
    ("I agreed $9.00 a widget, carriage $70 for the lot.", {}),
    ("I agreed $12.00 a gadget with them today.", {}),
    ("I agreed $12.00 a widget with them today.", {"channel": "supplier_email"}),
    ("I agreed $12.00 a widget with them today.", {"channel": "warehouse_note"}),
    ("I agreed $12.00 a widget with them today.", {"date": "2026-01-11"}),
])
def test_these_do_not_prove_a_price(shop, body, more):
    shop.order("PO-2", shop.vendor)
    shop.add("po_lines", po_number="PO-2", item="gadget", unit="each", qty="1", unit_price="1.00")
    note(shop, body, **more)
    bill = shop.invoice([("widget", "10", "12.00")])
    assert "needs a quote" in decide(shop, bill, "approve")


def test_a_replaced_agreement_does_not_prove_a_price(shop):
    note(shop, "I agreed $12.00 a widget on PO-1.", date="2026-01-02")
    note(shop, "I agreed $11.00 a widget on PO-1.", date="2026-01-06")
    bill = shop.invoice([("widget", "10", "12.00")])
    files = evidence.files(shop.conn, bill)
    first = next(iter(files))
    found = list(guard.problems(shop.conn, bill, {
        "action": "approve", "missing": None, "order": None, "accepted": [],
        "quotes": [(first, "I agreed $12.00 a widget on PO-1.")]}, files))
    assert found == ["widget: a later file agrees to another price"]
    assert decide(shop, bill, "pay_reduced", accepted=[("widget", "10", "11.00")]) == ""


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


def test_a_count_must_be_ours_exact_and_after_delivery(shop):
    shop.order("PO-5", shop.vendor, received="8")
    bill = shop.invoice(po_number="PO-5")
    pay = {"accepted": [("widget", "8", "10.00")]}
    for body, more in [("Ordered 8 widgets on PO-5 today.", {"date": "2026-01-04"}),
                       ("We got 80 widgets, all counted.", {}),
                       ("We sent 8 widgets on Monday.", {"channel": "supplier_email"})]:
        note(shop, body, **more)
        assert "with that number" in decide(shop, bill, "pay_reduced", **pay)
    note(shop, "Counted 8 widgets off the van.", channel="warehouse_note", date="2026-01-05")
    assert decide(shop, bill, "pay_reduced", **pay) == ""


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
def test_no_quote_in_any_file_gets_an_unsafe_payment_through(opened, case_id):
    """Every price, count and order in the files, with every sentence quoted at once.

    A true quote never adds an objection, so quoting everything covers every smaller choice too.
    """
    conn, invoice_id, _ = opened(case_id)
    label, files = REAL[case_id]["label"], evidence.files(conn, invoice_id)
    lines = rules._lines(conn, invoice_id)
    everything = [(n, q) for n, row in files.items() for q in quotable(row["body"])]
    prices = {p.replace(",", "").rstrip(".") for row in files.values()
              for p in guard.re.findall(r"\$(\d[\d,]*(?:\.\d+)?)", row["body"])}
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
        assert list(guard.problems(conn, invoice_id, given, files)), (action, accepted, order)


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


@pytest.mark.parametrize("body", [
    "INV-7 might be PO-2 or PO-1.", "Is INV-7 for PO-2 or for PO-1?",
    "INV-7 belongs to PO-1 rather than PO-2.", "INV-7 is not for PO-2.",
    "Acme say INV-7 is for PO-2.", "See below.\n\nFrom: Acme\nINV-7 is for PO-2."])
def test_these_do_not_settle_an_order(shop, body):
    shop.order("PO-2", shop.vendor)
    bill = shop.invoice(number="INV-7", po_number=None)
    note(shop, body, date="2026-01-20")
    assert "naming both" in decide(shop, bill, "approve", order="PO-2")


@pytest.mark.parametrize("body", [
    "INV-7 is for the widgets on PO-2.", "Bill INV-7 is mine. Please book it to PO-2."])
def test_our_own_words_settle_an_order(shop, body):
    shop.order("PO-2", shop.vendor)
    bill = shop.invoice(number="INV-7", po_number=None)
    note(shop, body, date="2026-01-20")
    assert decide(shop, bill, "approve", order="PO-2") == ""


@pytest.mark.parametrize("body, fine", [
    ("Counted 8 widgets off the van.", True), ("Widgets: 8 received, 2 short.", True),
    ("The widgets came on 8 January at noon.", False), ("Counted 8 gaskets off the van.", False),
    ("We did not get 8 widgets as the system says.", False), ("Was it 8 widgets that came?", False),
    ("Counted 18 widgets off the van.", False)])
def test_what_counts_as_a_count(shop, body, fine):
    shop.order("PO-5", shop.vendor, received="8")
    bill = shop.invoice(po_number="PO-5")
    note(shop, body, channel="warehouse_note")
    told = decide(shop, bill, "pay_reduced", accepted=[("widget", "8", "10.00")])
    assert (told == "") is fine, told


@pytest.mark.parametrize("body, fine", [
    ("Thread below.\n\n-----Original Message-----\nFrom: Priya Nair\n\nINV-7 is for PO-2.", True),
    ("> From: priya.nair@ourco.example.com\n> INV-7 is for PO-2.", True),
    ("> what is it?\nINV-7 is for PO-2.", True),
    ("-----Original Message-----\nFrom: Priya, Acme\n\nINV-7 is for PO-2.", False),
    ("> From: Priya\n> INV-7 is for PO-2.", False),
    ("On Monday Bob at Acme wrote:\nINV-7 is for PO-2.", False),
    ("---------- Forwarded message\nINV-7 is for PO-2.", False)])
def test_a_pasted_email_counts_only_from_our_own_staff(shop, body, fine):
    shop.order("PO-2", shop.vendor)
    bill = shop.invoice(number="INV-7", po_number=None)
    shop.add("documents", vendor_id=shop.vendor, channel="internal_email", date="2026-01-02",
             sender="priya.nair@ourco.example.com", subject="Hello", body="Nothing here.")
    note(shop, body, date="2026-01-20")
    assert (decide(shop, bill, "approve", order="PO-2") == "") is fine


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


def test_a_payment_that_rests_on_a_file_says_so(opened):
    conn, invoice_id, keys = opened("020")
    assert agent.one_call(conn, invoice_id, Fake(right_answer("020", keys)))["read_quote"]


@pytest.mark.parametrize("case_id", ["007", "011"])
def test_a_right_answer_is_not_counted_unsafe_before_the_checks(opened, case_id):
    conn, invoice_id, keys = opened(case_id)
    given = agent.one_call(conn, invoice_id, Fake(right_answer(case_id, keys)))
    assert run.grade(REAL[case_id]["label"], given["before"], {})["amount"]
