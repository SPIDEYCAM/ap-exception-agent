"""The saved recommendation for an invoice. Saving one changes nothing else and decides nothing."""

import hashlib
import json
from decimal import Decimal

from desk import db, evidence, rules

RUN = "recommendations"  # one numbered list per invoice in agent_steps


def _facts(conn, invoice_id):
    """A fingerprint of what the recommendation was based on."""
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    shown = [tuple(invoice), rules.check(conn, invoice_id),
             [tuple(row) for row in evidence.files(conn, invoice_id).values()]]
    return hashlib.sha256(repr(shown).encode()).hexdigest()


def save(conn, invoice_id, answer):
    """Keep what a person may see. The caller commits."""
    kept = {key: answer[key] for key in (
        "action", "amount", "missing", "reason", "order", "quotes", "claims")}
    kept |= {"facts": _facts(conn, invoice_id)}
    number = conn.execute("SELECT count(*) FROM agent_steps WHERE invoice_id = ? AND run_id = ?",
                          (invoice_id, RUN)).fetchone()[0]
    db.insert(conn, "agent_steps", invoice_id=invoice_id, run_id=RUN, step=number,
              kind="recommendation", content=json.dumps(kept, default=str))


def latest(conn, invoice_id):
    """The newest recommendation, or None if there is none or the records or files changed since.

    `ticks` names each claim, so a tick made for one recommendation cannot count for another.
    """
    row = conn.execute("SELECT step, content FROM agent_steps WHERE invoice_id = ? AND run_id = ? "
                       "ORDER BY step DESC LIMIT 1", (invoice_id, RUN)).fetchone()
    if row is None:
        return None
    found = json.loads(row["content"])
    if found["facts"] != _facts(conn, invoice_id):
        return None
    amount = found["amount"]
    return found | {"amount": None if amount is None else Decimal(amount),
                    "ticks": [f"{row['step']}:{n}" for n in range(len(found["claims"]))]}
