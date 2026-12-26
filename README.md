# AP Exception Desk

Investigates supplier invoices that fail their checks, so a person can decide with the evidence in front of them. Nothing here can approve or pay an invoice by itself.

**Status:** the matching rules, 20 test cases and a website work. The AI investigator is not built yet. See [PLAN.md](PLAN.md).

## What works today

- 17 matching checks in plain Python: duplicates, price, quantity, partial deliveries, shipping, tax, changed bank details and double billing. The rules are in [docs/POLICY.md](docs/POLICY.md).
- An append-only history of decisions, enforced by the database.
- A website that shows each problem beside its files, lets you type in your own invoice, and checks again before saving a decision.
- About 0.03 seconds per check with 28,000 invoices loaded.

## Run it

You need [uv](https://docs.astral.sh/uv/). It uses Python 3.12 or newer.

```text
uv run uvicorn web.app:app --port 8600
```

Open http://localhost:8600. The example invoices are invented. Anything you add is stored only in `data/web.db` on your computer.

An older, simpler screen still runs with `uv run streamlit run app.py`.

## Tests

```text
uv run pytest -q
uv run ruff check .
```

## Score so far

20 invented cases, each with 7 to 15 files. The correct answer was fixed before anything was scored.

| Version | Correct actions | Correct amounts | Unsafe recommendations |
|---|---|---|---|
| Code alone, reading none of the files | 10 of 20 | 2 of 12 | 0 |
| One model call with search results (simple RAG) | not built | | |
| Agent | not built | | |

Code alone settles repeat bills and missing deliveries. The 10 it misses are the ones whose answer is written in the files. No second person has checked the labels yet.

## Local model

`uv run python -m evals.smoke` asks a local model ten tool-calling questions. It needs [Ollama](https://ollama.com) and `qwen3.5:4b-q4_K_M`. The current score is 8 of 10.

## Data

No real company data is included. Sources and licences are in [docs/DATA.md](docs/DATA.md).

## Known limits

There is no login yet, and totals of $5,000 or more can only be rejected or escalated, because a second approver is not built. More are listed in the policy.
