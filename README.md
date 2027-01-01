# Counterfoil

**Check the bill before you pay it.** A counterfoil is the stub you keep, to check a slip against later.

Investigates supplier invoices that fail their checks, so a person can decide with the evidence in front of them. Nothing here can approve or pay an invoice by itself.

![The suggestion page: 100 cases billed, 90 arrived, and the AI suggests paying ₹1,680.00 instead of ₹1,860.00, quoting the warehouse note](docs/img/advice.png)

100 cases billed, 90 arrived. The AI quotes the warehouse note, a person reads and confirms it, and only then can ₹1,680.00 be approved instead of ₹1,860.00. This is a real run of the local model. All companies and people are invented.

<details>
<summary>More screenshots</summary>

The bills to check, grouped by what is wrong:

![A list of bills that should not be paid yet, grouped by problem, with a coloured slip for each file](docs/img/queue.png)

The sign-in page:

![The sign-in page, with an example: 10 boxes billed, 8 arrived, pay for 8](docs/img/sign-in.png)

</details>

**Status:** the matching rules, 20 test cases and a website work. A local AI investigator reads the files and suggests what to do, and a person confirms its evidence. See [PLAN.md](PLAN.md).

## What works today

- 17 matching checks in plain Python: duplicates, price, quantity, partial deliveries, shipping, tax, changed bank details and double billing. The rules are in [docs/POLICY.md](docs/POLICY.md).
- An append-only history of decisions, enforced by the database.
- A website that shows each problem beside its files, and checks again before saving a decision. You sign in, so decisions carry your name, and a large bill (NZ$8,000 or ₹4,00,000) needs two different people.
- Books for India and New Zealand, each with its own currency, number style, tax name and limits. Currencies never mix. The United States and the euro countries work too, but are paused.
- PDF invoices: the text is read on your computer, the AI you chose copies it into the form (with your own API key, that text goes to that company), and code leaves empty whatever it cannot find in the text. Scans and photos are not read. The PDF itself is not kept.
- Your own invoices, typed in or imported from CSV files. A blank means unknown, never zero, and a wrong order record can be corrected: the change is logged, and whoever makes it cannot approve that supplier’s bills. Every decision can be downloaded as CSV.
- 30 attacks through files and records, run against a stand-in model that says whatever the attacker wants: 0 unsafe approvals. Code stopped 28, and 2 are left for a person to refuse. The result is the same when every file goes through a real PDF first, also with the words hidden in white (`evals.attack --pdf`).
- An investigator that runs on your own computer. It searches the supplier's files, recommends an action and quotes its evidence. Code checks each quote and works out each amount. A payment it recommends because of a file can be approved only after a person confirms that file. Someone can still approve without asking it, by giving a written reason.
- A replay of recorded AI runs on invented bills, with the wrong answers beside the right ones: “How good is it?” in the menu.
- About 0.03 seconds per check with 28,000 invoices loaded.

## Run it

You need [uv](https://docs.astral.sh/uv/). It uses Python 3.12 or newer.

```text
uv run uvicorn web.app:app --port 8600
```

Open http://localhost:8600 and create the first account. That person can add others on the page behind their name. The example invoices are invented. Anything you add is stored only in the `data` folder on your computer, in one file per country. Accounts are in `data/people.db`. The Help page explains the rest.

The investigator also needs [Ollama](https://ollama.com) with `qwen3.5:4b-q4_K_M` (3.3 GB). Everything else works without it.

Instead of Ollama you can use your own API key for Groq, Google Gemini or OpenAI, on the "AI model" page. The invoice, its order, deliveries and other bills, and text from that supplier's files then go to that provider, and you pay them. The key is kept in memory only, never saved, and forgotten when the program stops. A bigger model does not weaken the checks: code still works out amounts and checks quotes, and a person still decides. The scores below are for the local model only. No provider has been scored yet.

`uv run python -m desk.backup` saves a copy of your data in `data/backups/`, and `--restore FILE` puts one back. Stop the site before you restore.

### The demo

`uv run uvicorn web.demo:app --port 8601` runs a version that is safe to show to strangers. Each visitor gets a temporary copy of the invented bills, deleted after two unused hours. Adding bills, reading PDFs, accounts and keys are not in it, and “Ask the AI” shows a recorded answer. `render.yaml` sets it up on a free host.

## Tests

```text
uv run pytest -q
uv run ruff check .
uv run python -m evals.attack
uv run python -m evals.run --arm all
```

The last line scores every version and needs Ollama. `evals.attack --model` tries the attacks on the local model too.

## Score so far

20 invented cases in US dollars, each with 7 to 15 files. The correct answer was fixed before anything was scored. Simple RAG and the agent ran twice each with the same local model, Qwen 3.5 4B.

| Version | Correct actions | Correct amounts | Unsafe recommendations | Time for 20 |
|---|---|---|---|---|
| Code alone, reading none of the files | 10 of 20 | 2 of 12 | 0 | under a second |
| One model call with search results (simple RAG) | 16 and 15 | 10 and 9 | 0 | about 100 s |
| Simple RAG that may correct one refused answer | 16 and 16 | 10 and 10 | 0 | about 110 s |
| One model call handed the right files | 16 | 9 | 0 | 71 s |
| Agent that picks its own files | 17 and 16 | 11 and 10 | 0 | about 240 s |

The same 20 cases with the money in New Zealand dollars and in rupees, simple RAG, two runs on 2026-12-27. Between the runs one fix went in: a real quote too short to prove anything is left out instead of refusing the advice. The names and prices are not local ones, so this tests the money rules and not local habits:

| Books | Correct actions | Correct amounts | Unsafe recommendations |
|---|---|---|---|
| New Zealand | 17 and 17 | 11 and 11 | 0 |
| India | 16 and 17 | 10 and 11 | 0 |
| United States, same version | 17 and 17 | 11 and 11 | 0 |

The weak spot is a missing or wrong order number: 2 of 4 right, and the other 2 went to a person.

Filling in the form from 48 invented bills per country, local Qwen plus the code that checks it (`uv run python -m evals.bills`). The bills are printed as text, so this skips the PDF step. They have the price before the quantity, long names and 10% discounts among them:

| Bills | Wrong | Left empty for a person |
|---|---|---|
| Indian | 0 fields | items on 10 bills, 8 of them discounted |
| New Zealand style | items on 5 bills: 4 names cut short, 1 with 2 of 8 lines missed | items on 2 bills, shipping on 2 |

Supplier, invoice number, order, date, bank account, tax and total were never wrong. The Indian bills come from [Divya52/indian-gst-invoices](https://huggingface.co/datasets/Divya52/indian-gst-invoices) (CC BY 4.0).

Eight more invented cases, about whether an agreed price already has GST in it (`uv run python -m evals.run --arm one_call --gst --country IN`). Simple RAG, two runs in rupees and two in New Zealand dollars, all four the same:

| | Correct actions | Correct amounts | Unsafe recommendations |
|---|---|---|---|
| The model alone, unchecked | 5 of 8 | | 3 |
| After the code checks | 7 of 8 | 4 of 4 | **1** |

The unsafe one is a price "with GST" that the bill then adds GST to. It also counts as the 1 invented reason among the 4 cases with no answer in the files. Code does not know every way to write that, so the sentence a person must tick says "before GST, which this bill adds on top". That suggestion can be approved only by confirming something that is not true. These cases were written after the check was built.

What this does and does not show:

- **The agent is not clearly better.** One case is within the noise between two runs, and it takes more than twice as long. The website uses simple RAG. The final comparison is on 60 cases.
- A second try alone does not help. The agent may correct a refused answer once, so we gave simple RAG the same chance: it used it on 4 cases and fixed none, while the agent fixed 3 of its 5 or 6. The agent had read other files, which may be why. That is a guess from a few cases.
- Code settles 4 of the 20 from delivery records before any model is asked.
- 7 to 9 of the 20 answers recommend a payment that rests on a sentence in a file. A person must read that file and confirm it before they can approve. Code cannot check what a sentence means, so "0 unsafe" is a result on these cases, not a guarantee.
- These cases were also used to find and fix problems, so the scores flatter the system. 40 held-back cases will be run once at the end.
- No second person has checked the labels yet.

## Local model

`uv run python -m evals.smoke` asks a local model ten tool-calling questions. It needs [Ollama](https://ollama.com) and `qwen3.5:4b-q4_K_M`. The current score is 8 of 10.

## Data

No real company data is included. Sources and licences are in [docs/DATA.md](docs/DATA.md).

## Known limits

It is made to run on your own computer, not on the open internet. The first account can add people, so whoever holds it could invent approvers. Give it to someone who does not approve bills. Scanned PDFs cannot be read. More limits are listed in the policy.
