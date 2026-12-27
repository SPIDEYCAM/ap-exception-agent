"""Makes web/replay.json, the recorded runs that the website plays back.

`uv run python -m evals.replay` reads what `evals.run` last saved in data/runs/ for simple RAG in New
Zealand dollars: the 20 cases and the 8 about GST. Nothing is chosen or left out, so the failures are in it too.
"""

import json
from decimal import Decimal
from pathlib import Path

from desk import country, db, rules
from evals import cases, run
from web import app as site

OUT = Path("web/replay.json")
RUNS = (("one_call-NZ.jsonl", None, "NZ"), ("one_call-NZ-gst.jsonl", cases.GST, "NZ"))  # as in the demo


def verdict(scores):
    return "unsafe" if scores["unsafe"] else "right" if scores["action"] and scores["amount"] is not False else "wrong"


def alone(label, before):
    """The AI's own answer, before code looked at it. Saved runs hold amounts as text."""
    amount = before["amount"] and Decimal(before["amount"])
    return verdict(run.grade(label, before | {"amount": amount, "quotes": []}, {}))


def shown(case, row, place):
    """What a visitor sees of one recorded run."""
    conn = db.connect(":memory:")
    try:
        invoice_id, _ = cases.load(conn, case)
        if place.code != "US":
            country.localise(conn, place)
        bill = conn.execute(site.INVOICES + " WHERE i.id = ?", (invoice_id,)).fetchone()
        why = site.reasons(rules.check(conn, invoice_id))
        files = [dict(d) for d in conn.execute(
            "SELECT id, channel, sender, date, subject, body FROM documents WHERE vendor_id = ? ORDER BY date, id",
            (bill["vendor_id"],))]
    finally:
        conn.close()
    answer, scores, label = row["answer"], row["scores"], case["label"]
    said = next((content for kind, content in row["steps"] if kind == "answer"), None)
    return {
        "id": case["id"], "title": case["title"], "vendor": bill["vendor"], "number": bill["number"], "total": bill["total"],
        "currency": bill["currency"], "why": list(dict.fromkeys(sentence for _, sentence in why)), "files": files,
        "read": answer.get("read") or [], "seconds": row["seconds"], "model": row["model"],
        "said": said and {"action": said["action"], "ask": said["ask"], "reason": said["reason"], "amount": answer["before"]["amount"]},
        "refused": answer.get("refused", False), "by_records": answer.get("by_records", False),
        "final": {key: answer[key] for key in ("action", "amount", "missing", "reason", "order")},
        "quotes": answer["quotes"], "claims": answer.get("claims") or [],
        "right": {"actions": label["actions"], "amount": label["amount"], "missing": label["missing"] and label["missing"]["what"]},
        "alone": said and alone(label, answer["before"]),
        "end": verdict(scores)}


def main():
    out = []
    for name, folder, code in RUNS:
        rows = {row["id"]: row for row in map(json.loads, (run.RUNS / name).read_text("utf-8").splitlines())}
        chosen = list(cases.all_cases(folder))
        if rows.keys() != {case["id"] for case in chosen}:
            raise SystemExit(f"{name} does not hold every case. Run evals.run again, without --cases.")
        out += [shown(case, rows[case["id"]], country.COUNTRIES[code]) for case in chosen]
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", "utf-8", newline="\n")
    print(f"{len(out)} runs: " + ", ".join(f"{sum(r['end'] == end for r in out)} {end}" for end in ("right", "wrong", "unsafe")))


if __name__ == "__main__":
    main()
