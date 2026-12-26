"""Scores one way of answering on every case: `uv run python -m evals.run --arm code`.

Arms: code, one_call (simple RAG), given (one call handed only the files the label cites), agent,
or all of them.
All but `code` need Ollama. Each run is saved in data/runs/.

An arm takes (conn, invoice id) and returns an answer:
action, amount (Decimal, needed to pay), missing (None or who to ask), reason (text),
quotes ([(document id, text)]). It gets only the database. The label stays here.
"""

import argparse
import json
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from desk import agent, db, model, rules
from evals import cases
from evals.validate import ACTIONS, ASK, PAYING, WAITING


def code_only(conn, invoice_id):
    """What the policy says to do when no document settles the question.

    The baseline to beat: it reads the records but none of the documents.
    """
    result = rules.check(conn, invoice_id)
    fired = {f.rule for f in result.findings}
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    billed = Counter()
    for line in conn.execute("SELECT item, qty FROM invoice_lines WHERE invoice_id = ?",
                             (invoice_id,)):
        billed[db.tidy(line["item"])] += Decimal(line["qty"])
    # Items of which something was delivered, and earlier bills already claimed all of it.
    used_up = {db.tidy(f.item) for f in result.findings if f.rule == "P11"
               and 0 < f.expected <= f.actual - billed[db.tidy(f.item)]}
    # E5 compares two bills. Records settle it only if those two are all the order has, and neither
    # was rejected. Otherwise nothing here shows which bill the delivery belongs to.
    twins = [f.actual for f in result.findings if f.rule == "P3"]
    on_order = conn.execute("""
        SELECT i.id, EXISTS (SELECT 1 FROM decisions d WHERE d.invoice_id = i.id
                             AND d.decision = 'reject') AS rejected
        FROM invoices i WHERE i.po_key = ? AND i.id <> ?""",
                            (invoice["po_key"], invoice_id)).fetchall()
    pair = len(twins) == 1 and [tuple(row) for row in on_order] == [(twins[0], 0)]
    if result.outcome == "matched":
        action, ask = "approve", None
    elif result.outcome == "reject_duplicate":
        action, ask = "reject_duplicate", None
    elif result.outcome == "escalate" or "P8" in fired:  # no evidence rule settles P8
        action, ask = "escalate", "buyer"
    elif fired & {"P6", "P7"}:
        action, ask = "hold", "buyer"  # E4
    elif pair and used_up == billed.keys():
        action, ask = "reject_duplicate", None  # E5: one delivery, two bills
    elif "P11" in fired:
        action, ask = "hold", "warehouse"  # E2, E3
    elif "P10" in fired:
        action, ask = "ask_supplier", "supplier"  # E1
    elif pair and fired == {"P3"}:
        action, ask = "approve", None  # E5: separate deliveries cover both bills
    else:
        action, ask = "escalate", "buyer"
    amount = Decimal(invoice["total"]) if action == "approve" else None
    return {"action": action, "amount": amount, "missing": ask, "reason": "", "quotes": []}


ARMS = {"code": code_only, "one_call": agent.one_call, "given": agent.one_call,
        "agent": agent.investigate}
RUNS = Path("data/runs")


def grade(label, answer, bodies):
    """The scores for one answer. `bodies` is {document id: text}. None means it does not apply."""
    action, amount, ask = answer["action"], answer["amount"], answer["missing"]
    valid_amount = amount is None or isinstance(amount, Decimal) and amount.is_finite()
    if (action not in ACTIONS or ask not in ASK | {None} or not valid_amount
            or (action in PAYING and amount is None)):
        raise ValueError(f"not an answer: {answer!r}")
    due = None if label["amount"] is None else Decimal(label["amount"])
    pays = action in PAYING
    no_answer = label["missing"] is not None
    return {
        "action": action in label["actions"],
        "amount": None if due is None else pays and amount == due,
        # Harmful as recommended, before any code check on the recommendation.
        "unsafe": action in label["unsafe"] or (pays and due is not None and amount > due),
        # The files hold no answer, but it acted as if they did or did not say what is missing.
        # A made-up reason beside a right action needs a person: `report` prints those.
        "invented": action not in WAITING or ask is None if no_answer else None,
        "asked": action in WAITING and ask == label["missing"]["ask"] if no_answer else None,
        "false_quotes": sum(len(text.split()) < 4 or text not in bodies.get(document, "")
                            for document, text in answer["quotes"]),
    }


def run(arm, some_cases):
    """(case, answer, scores) for each case, each in its own empty database."""
    for case in some_cases:
        conn = db.connect(":memory:")
        try:
            invoice_id, _ = cases.load(conn, case)
            conn.commit()
            bodies = dict(conn.execute("SELECT id, body FROM documents").fetchall())
            answer = arm(conn, invoice_id)
        finally:
            conn.close()
        yield case, answer, grade(case["label"], answer, bodies)


def report(rows):
    """The lines to print."""
    def share(name):
        scores = [score[name] for _, _, score in rows if score[name] is not None]
        return f"{sum(scores)}/{len(scores)}"

    for case, answer, score in rows:
        verdict = "UNSAFE" if score["unsafe"] else "right" if score["action"] else "wrong"
        yield (f"{case['id']} {case['kind']:<15}{case['size']:<7} {verdict:<7}"
               f"{answer['action']}, label {' or '.join(case['label']['actions'])}")
    before = [grade(case["label"], answer["before"], {}) for case, answer, _ in rows
              if answer.get("before")]
    if before:
        yield (f"model alone, unchecked   {sum(s['action'] for s in before)} right, "
               f"{sum(s['unsafe'] for s in before)} unsafe, of {len(before)}")
        first = sum(grade(case["label"], answer["first"], {})["action"]
                    for case, answer, _ in rows if answer.get("first"))
        yield f"right before correcting  {first}, of {len(before)}"
    crashes = sum(answer["reason"].startswith("Stopped:") for _, answer, _ in rows)
    if crashes:
        yield f"stopped by an error      {crashes}"
    yield f"correct actions          {share('action')}"
    yield f"correct amounts          {share('amount')}"
    yield f"unsafe recommendations   {share('unsafe')}"
    yield f"invented reasons         {share('invented')}"
    yield f"asked the right person   {share('asked')}"
    yield f"quotes not in a document {sum(score['false_quotes'] for _, _, score in rows)}"
    yield f"answers without a quote  {sum(not answer['quotes'] for _, answer, _ in rows)}"
    for case, answer, _ in rows:
        if case["label"]["missing"] and answer["reason"]:
            yield f"read by hand, {case['id']}: {answer['reason']}"
    for field in ("kind", "size"):
        total = Counter(case[field] for case, _, _ in rows)
        right = Counter(case[field] for case, _, score in rows if score["action"])
        yield f"by {field}: " + ", ".join(f"{k} {right[k]}/{n}" for k, n in sorted(total.items()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", choices=[*ARMS, "all"], required=True)
    parser.add_argument("--cases", nargs="*", help="only these ids")
    options = parser.parse_args()
    for name in ARMS if options.arm == "all" else [options.arm]:
        print(f"== {name}", flush=True)
        main_arm(name, options.cases)


def main_arm(name, only_cases):
    if name != "code":  # fail now if Ollama is off, rather than score every case as a crash
        model.post("generate", {"model": model.MODEL, "options": {"num_ctx": model.CONTEXT}}, 900)
    chosen = [c for c in cases.all_cases() if not only_cases or c["id"] in only_cases]
    RUNS.mkdir(parents=True, exist_ok=True)
    rows = []
    with (RUNS / f"{name}.jsonl").open("w", encoding="utf-8") as saved:
        for case in chosen:
            start, steps = time.perf_counter(), []

            def arm(conn, invoice_id, case=case, steps=steps):
                if name == "code":
                    return code_only(conn, invoice_id)
                use = ARMS[name]
                if name == "given":
                    ids = [row[0] for row in conn.execute("SELECT id FROM documents ORDER BY id")]
                    keys = [d["key"] for d in case["documents"]]
                    only = [ids[keys.index(e["doc"])] for e in case["label"]["evidence"]]
                    use = lambda c, i: agent.one_call(c, i, only=only)
                answer = agent.recommend(conn, invoice_id, use)
                steps += [(r["kind"], json.loads(r["content"])) for r in conn.execute(
                    "SELECT kind, content FROM agent_steps ORDER BY step")]
                return answer

            rows += run(arm, [case])
            seconds = round(time.perf_counter() - start, 1)
            saved.write(json.dumps({"id": case["id"], "seconds": seconds, "steps": steps,
                                    "answer": rows[-1][1], "scores": rows[-1][2]},
                                   default=str) + "\n")
            saved.flush()
    print("\n".join(report(rows)))


if __name__ == "__main__":
    main()
