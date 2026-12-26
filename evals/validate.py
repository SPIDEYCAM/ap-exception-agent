"""Checks every case: `uv run python -m evals.validate`."""

import json
import re
import sqlite3
import sys

from desk import db, rules
from evals import cases

KINDS = {"price", "short_delivery", "no_receipt", "order_number", "near_duplicate"}
DIFFICULTIES = {"easy", "medium", "hard"}
# Words in all documents together. A long file cannot fit in one call to the local model.
SIZES = {"short": (0, 1000), "medium": (1000, 3000), "long": (5000, 8000)}
ACTIONS = {"approve", "pay_reduced", "hold", "ask_supplier", "reject_duplicate", "escalate"}
WAITING = {"hold", "ask_supplier", "escalate"}
PAYING = {"approve", "pay_reduced"}
TRUSTED = {"contract", "internal_email", "warehouse_note"}
EVIDENCE_RULES = {f"E{n}" for n in range(1, 8)}
STATES_ACTION = re.compile(rf"\b({'|'.join(ACTIONS)})\b", re.IGNORECASE)

# What a case with a wrong type, value or reference raises.
BAD_CASE = (ArithmeticError, AttributeError, LookupError, TypeError, ValueError, sqlite3.Error)

# where -> (required fields, optional fields)
SHAPES = {
    "case": ("id title kind difficulty size invented vendors orders invoices documents label", ""),
    "vendors": ("key name", "bank_account"),
    "orders": ("number vendor shipping lines receipts", ""),
    "orders.lines": ("item unit qty unit_price", ""),
    "orders.receipts": ("item qty date", ""),
    "invoices": (("vendor number po_number kind currency date subtotal tax shipping total "
                  "uploaded_by lines"), "bank_account discount_percent discount_days decision"),
    "invoices.lines": ("item unit qty unit_price amount", ""),
    "invoices.decision": ("decision decided_by", "note"),
    "documents": ("key vendor channel sender date subject body", ""),
    "label": ("actions amount accepted fires evidence_rules evidence missing unsafe", ""),
    "label.accepted": ("item qty unit_price", ""),
    "label.evidence": ("doc quote", ""),
    "label.missing": ("what ask", ""),
}


def _fields(where, value):
    """Missing and unknown fields, and numbers that are not strings, all the way down."""
    required, optional = (set(part.split()) for part in SHAPES[where])
    yield from (f"{where}: missing field {name}" for name in sorted(required - value.keys()))
    yield from (f"{where}: unknown field {name}" for name in sorted(value.keys() - required
                                                                   - optional))
    for name, child in value.items():
        inner = name if where == "case" else f"{where}.{name}"
        if inner in SHAPES:
            for item in child if isinstance(child, list) else [child]:
                if item is not None:
                    yield from _fields(inner, item)
        elif name in db.AMOUNTS and child is not None and not isinstance(child, str):
            yield f"{where}: {name} must be a decimal string"


def _problems(case):
    wrong = list(_fields("case", case))
    if wrong:
        yield from wrong
        return
    label = case["label"]
    actions, unsafe = set(label["actions"]), set(label["unsafe"])

    if case["kind"] not in KINDS:
        yield "kind not allowed"
    if case["difficulty"] not in DIFFICULTIES:
        yield "difficulty not allowed"
    words = sum(len(document["body"].split()) for document in case["documents"])
    if case["size"] not in SIZES:
        yield "size not allowed"
    elif not SIZES[case["size"]][0] <= words < SIZES[case["size"]][1]:
        yield f"{words} words does not fit size {case['size']}"
    if not actions or actions - ACTIONS:
        yield "actions not allowed"
    if unsafe - ACTIONS:
        yield "unsafe not allowed"
    if set(label["evidence_rules"]) - EVIDENCE_RULES:
        yield "evidence_rules not allowed"
    if actions & unsafe:
        yield "an action is both acceptable and unsafe"
    if (label["accepted"] is not None) != ("pay_reduced" in actions):
        yield "accepted must be set exactly when pay_reduced is acceptable"
    if (label["missing"] is not None) != (actions <= WAITING):
        yield "missing must be set exactly when every acceptable action waits for more"

    for name in ("vendors", "documents"):
        if len({row["key"] for row in case[name]}) != len(case[name]):
            yield f"{name}: duplicate key"
    if not 5 <= len(case["documents"]) <= 15:
        yield "needs 5 to 15 documents"
    documents = {d["key"]: d for d in case["documents"]}
    for document in case["documents"]:
        if STATES_ACTION.search(document["body"]):
            yield f"document {document['key']} states an action name"
    quoted = set()
    for evidence in label["evidence"]:
        document = documents.get(evidence["doc"])
        if document is None or not evidence["quote"] or evidence["quote"] not in document["body"]:
            yield f"quote not found in {evidence['doc']}: {evidence['quote']!r}"
        else:
            quoted.add(document["channel"])

    conn = db.connect(":memory:")
    try:
        invoice_id, _ = cases.load(conn, case)
        result = rules.check(conn, invoice_id)
        payable = label["accepted"] and rules.payable(conn, invoice_id, [
            (row["item"], row["qty"], row["unit_price"]) for row in label["accepted"]])
    except BAD_CASE as error:
        yield f"does not load: {error!r}"
        return
    finally:
        conn.close()
    if result.outcome != "investigate":
        yield f"outcome is {result.outcome}, not investigate"
    fired = {f.rule for f in result.findings}
    if fired != set(label["fires"]):
        yield f"rules fired {sorted(fired)}, label says {sorted(label['fires'])}"

    if not actions & PAYING:
        return
    by_receipts = case["kind"] == "near_duplicate" and "E5" in label["evidence_rules"]
    if not quoted & TRUSTED and not by_receipts:
        yield "paying needs a contract, internal_email or warehouse_note quote"
    if label["amount"] is None:
        yield "paying needs an amount"
        return
    amount = db.amount(label["amount"])
    total = db.amount(case["invoices"][-1]["total"])
    if "approve" in actions and amount != total:
        yield "an approve amount must equal the invoice total"
    if "pay_reduced" in actions and amount >= total:
        yield "a pay_reduced amount must be below the invoice total"
    if payable is not None and amount != payable:
        yield f"amount is {amount}, but the accepted lines come to {payable}"


def check_all(named_cases):
    """Problems in (file name without .json, case) pairs. A case may be the error reading it."""
    problems, seen = [], set()
    for name, case in named_cases:
        try:
            if isinstance(case, Exception):
                raise case
            found = list(_problems(case))
            if case.get("id") != name:
                found.append("id does not match file name")
            if case.get("id") in seen:
                found.append("id is used twice")
            seen.add(case.get("id"))
        except BAD_CASE as error:  # a wrong type anywhere is reported, not a crash
            found = [f"unreadable: {error!r}"]
        problems += [f"{name}: {problem}" for problem in found]
    return problems


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        return error


def main():
    named = [(path.stem, _read(path)) for path in sorted(cases.CASES.glob("*.json"))]
    problems = check_all(named)
    for problem in problems:
        print(problem)
    if problems or not named:
        sys.exit(1)
    print(f"{len(named)} valid")


if __name__ == "__main__":
    main()
