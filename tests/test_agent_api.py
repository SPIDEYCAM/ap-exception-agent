from fastapi.testclient import TestClient

from agent import run
from api import app

POS = {"PO1": {"vendor": "Acme", "lines": {"A": {"unit_price": "10.00"}}}}
INV = {"vendor": "Acme", "number": "INV-1", "po": "PO1",
       "lines": [{"sku": "A", "qty": 5, "unit_price": "10.00"}], "total": "50.00"}


def boom(_):
    raise RuntimeError("model down")


def test_matched_invoice_never_calls_model():
    assert run(INV, POS, {"PO1": {"A": 5}}, llm=boom)["status"] == "matched"


def test_findings_survive_model_failure():
    out = run(INV, POS, {}, llm=boom)
    assert out["status"] == "needs_review" and out["exceptions"][0]["code"] == "QUANTITY"
    assert "unavailable" in out["explanation"]


def test_model_text_is_returned():
    assert run(INV, POS, {}, llm=lambda _: "check the receipt")["explanation"] == "check the receipt"


def test_api_matched():
    body = {"invoice": INV, "purchase_orders": POS, "receipts": {"PO1": {"A": 5}}}
    assert TestClient(app).post("/investigate", json=body).json()["status"] == "matched"


def test_api_bad_input():
    body = {"invoice": INV, "purchase_orders": {"PO1": {}}}
    assert TestClient(app).post("/investigate", json=body).status_code == 422
