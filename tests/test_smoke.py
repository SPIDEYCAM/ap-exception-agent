import pytest

from evals.smoke import CASES, problem


def reply(name, **args):
    return {"tool_calls": [{"function": {"name": name, "arguments": args}}]}


def test_there_are_ten_cases():
    assert len(CASES) == 10


def test_valid_call():
    assert problem(reply("get_invoice", invoice_id=7), "get_invoice", {"invoice_id": 7}) is None


@pytest.mark.parametrize("message", [
    {"content": "I would read invoice 7."},
    {"tool_calls": reply("get_invoice", invoice_id=7)["tool_calls"] * 2},
    reply("get_receipts", po_number="7"),
    reply("get_invoice", invoice_id="7"),
    reply("get_invoice", invoice_id=8),
    reply("get_invoice"),
    reply("get_invoice", invoice_id=7, extra=1),
])
def test_invalid_calls(message):
    assert problem(message, "get_invoice", {"invoice_id": 7})
