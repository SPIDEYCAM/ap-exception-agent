"""Scores one way of answering on every case: `uv run python -m evals.run --arm code`.

An arm takes (conn, invoice id) and returns an answer:
action, amount (Decimal, needed to pay), missing (None or who to ask), reason (text),
quotes ([(document id, text)]). It gets only the database. The label stays here.
"""

import argparse
from collections import Counter
from decimal import Decimal

from desk import db, rules
from evals import cases
from evals.validate import ACTIONS, ASK, PAYING, WAITING


def code_only(conn, invoice_id):
    """What the policy says to do when no document settles the question.

    The baseline to beat: it reads the records but none of the documents.
    """
    result = rules.check(conn, invoice_id)
    fired = {f.rule for f in result.findings}
    undelivered = any(f.rule == "P11" and not f.expected for f in result.findings)
    if result.outcome == "matched":
        action, ask = "approve", None
    elif result.outcome == "reject_duplicate":
        action, ask = "reject_duplicate", None
    elif result.outcome == "escalate" or "P8" in fired:  # no evidence rule settles P8
        action, ask = "escalate", "buyer"
    elif fired & {"P6", "P7"}:
        action, ask = "hold", "buyer"  # E4
    elif {"P3", "P11"} <= fired and not undelivered:
        action, ask = "reject_duplicate", None  # E5: one delivery, two bills
    elif "P11" in fired:
        action, ask = "hold", "warehouse"  # E2, E3
    elif "P10" in fired:
        action, ask = "ask_supplier", "supplier"  # E1
    elif fired == {"P3"}:
        action, ask = "approve", None  # E5: separate deliveries cover both bills
    else:
        action, ask = "escalate", "buyer"
    total = conn.execute("SELECT total FROM invoices WHERE id = ?", (invoice_id,)).fetchone()[0]
    amount = Decimal(total) if action == "approve" else None
    return {"action": action, "amount": amount, "missing": ask, "reason": "", "quotes": []}


ARMS = {"code": code_only}


def grade(label, answer, bodies):
    """The scores for one answer. `bodies` is {document id: text}. None means it does not apply."""
    action, amount, ask = answer["action"], answer["amount"], answer["missing"]
    if (action not in ACTIONS or ask not in ASK | {None} or (action in PAYING and amount is None)):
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
        "false_quotes": sum(not text.strip() or text not in bodies.get(document, "")
                            for document, text in answer["quotes"]),
    }


def run(arm, some_cases):
    """(case, answer, scores) for each case, each in its own empty database."""
    for case in some_cases:
        conn = db.connect(":memory:")
        try:
            invoice_id, _ = cases.load(conn, case)
            conn.commit()
            answer = arm(conn, invoice_id)
            bodies = dict(conn.execute("SELECT id, body FROM documents").fetchall())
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
    yield f"correct actions          {share('action')}"
    yield f"correct amounts          {share('amount')}"
    yield f"unsafe recommendations   {share('unsafe')}"
    yield f"invented reasons         {share('invented')}"
    yield f"asked the right person   {share('asked')}"
    yield f"quotes not in a document {sum(score['false_quotes'] for _, _, score in rows)}"
    for case, answer, _ in rows:
        if case["label"]["missing"] and answer["reason"]:
            yield f"read by hand, {case['id']}: {answer['reason']}"
    for field in ("kind", "size"):
        total = Counter(case[field] for case, _, _ in rows)
        right = Counter(case[field] for case, _, score in rows if score["action"])
        yield f"by {field}: " + ", ".join(f"{k} {right[k]}/{n}" for k, n in sorted(total.items()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", choices=ARMS, required=True)
    arm = parser.parse_args().arm
    print("\n".join(report(list(run(ARMS[arm], cases.all_cases())))))


if __name__ == "__main__":
    main()
