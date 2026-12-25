from decimal import DecimalException

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent import run

app = FastAPI(title="AP Exception Investigation Agent")


class Line(BaseModel):
    sku: str
    qty: int = Field(gt=0)
    unit_price: str


class Invoice(BaseModel):
    vendor: str
    number: str
    po: str | None = None
    lines: list[Line] = Field(min_length=1)
    total: str


class Case(BaseModel):
    invoice: Invoice
    purchase_orders: dict
    receipts: dict = {}
    seen_invoices: list[tuple[str, str]] = []


@app.post("/investigate")
def investigate_case(case: Case):
    try:
        return run(case.invoice.model_dump(), case.purchase_orders, case.receipts, case.seen_invoices)
    except (KeyError, TypeError, ValueError, AttributeError, DecimalException) as error:
        raise HTTPException(422, f"bad input: {type(error).__name__}")
