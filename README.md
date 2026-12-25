# Accounts Payable Exception Investigation Agent

Three-way match of invoice, purchase order and goods receipt. Fixed rules find duplicate, missing PO,
vendor, not-ordered, price, quantity and total exceptions; an LLM explains them. It never approves payment.
Tested offline with synthetic data and a stubbed model.

    pip install -r requirements.txt
    python -m pytest
    LLM_API_KEY=... uvicorn api:app
