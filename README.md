# AP Exception Desk

Investigates supplier invoices that fail their checks, so a person can decide with the evidence in front of them. Nothing here can approve or pay an invoice by itself.

**Status:** the matching rules and a first review screen work. The AI investigator is not built yet. See [PLAN.md](PLAN.md).

## What works today

- 17 matching checks in plain Python: duplicates, price, quantity, partial deliveries, shipping, tax, changed bank details and double billing. The rules are in [docs/POLICY.md](docs/POLICY.md).
- An append-only history of decisions, enforced by the database.
- A review screen that checks the invoice again before saving a decision.
- About 0.03 seconds per check with 28,000 invoices loaded.

## Run it

You need [uv](https://docs.astral.sh/uv/). It uses Python 3.12 or newer.

```text
uv run streamlit run app.py
```

Open http://localhost:8501. The six invoices are invented.

## Tests

```text
uv run pytest -q
uv run ruff check .
```

## Local model

`uv run python -m evals.smoke` asks a local model ten tool-calling questions. It needs [Ollama](https://ollama.com) and `qwen3.5:4b-q4_K_M`. The current score is 8 of 10.

## Data

No real company data is included. Sources and licences are in [docs/DATA.md](docs/DATA.md).

## Known limits

There is no login yet, and totals of $5,000 or more can only be rejected or escalated, because a second approver is not built. More are listed in the policy.
