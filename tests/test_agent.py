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
    assert "billed price" in refused(opened, "020", lambda keys: reply(
        "approve", [(keys["d3"], "The smoked stays at $7.40. Carriage stays at $14.")]))


def test_a_higher_agreed_price_for_the_item_allows_the_bill():
    item, billed = "Flaky sea salt, 1kg tub", db.amount("9.85")
    assert guard._allows(item, billed, ["Flaky salt is now $10.20 a tub."])
    assert not guard._allows(item, billed, ["Flaky salt is now $9.20 a tub."])
    assert not guard._allows(item, billed, ["Flaky salt is short. Carriage is $14.00 now."])


def test_an_invented_quote_is_refused(opened):
    assert "does not contain" in refused(opened, "020", lambda keys: reply(
        "approve", [(keys["d3"], "I've agreed $12.00 a tub for everything.")]))


def test_a_guessed_order_is_refused(opened):
    proof = "OL-2291 is for the chutney and relish labels I ordered on PO-7634."
    assert "names it" in refused(opened, "016", lambda keys: reply(
        "approve", [(keys["d12"], proof)], order="PO-7621"))
    assert "real order" in refused(opened, "016", lambda keys: reply(
        "approve", [(keys["d12"], proof)], order="PO-1"))


def test_an_order_that_does_not_fit_the_bill_is_refused(opened):
    quote = "Labels for the plum and damson jam are ordered: PO-7621, 12 rolls"
    assert "does not match that order" in refused(opened, "016", lambda keys: reply(
        "approve", [(keys["d3"], quote)], order="PO-7621"))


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
