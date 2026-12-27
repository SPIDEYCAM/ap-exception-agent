# Plan

Each task has a proof: a command and what it must show. The criteria for "finished" are in `GOAL.md`, the reasons are in `docs/DESIGN.md`, and the matching rules are in `docs/POLICY.md`.

## What we are building
- An agent that investigates supplier invoices that fail their checks and recommends an action with quoted proof. A person decides.
- Code does all the maths. The AI only finds and explains evidence. It can never approve, pay, email or edit.
- The main question: does an agent really beat one model call on messy cases? We measure it and publish the answer.

## Done so far
- Money rules, database and append-only history, reviewed independently. 160 tests pass.
- SAP demo data loaded: 28,304 invoices, 0.03 seconds per check.
- Local Qwen 4B: 8 of 10 on the tool test, 69 tokens a second. Accepted for now, below the mark of 9, because Step 3 tests it properly.
- First review screen, running on localhost.

## Step 1. Safety net
- Publish the code and get the automatic checks passing on GitHub.
- From here on, each step gets its own branch and pull request.
- Proof: the GitHub checks are green.

## Step 2. Test cases and grader (Phase 2)
- Add a documents table: text, date, supplier, and how it arrived. Trust depends on how it arrived, never on who it claims to be from.
- Write 5 cases and review the format. Then 20, then 60 after interviewing three people who handle supplier bills.
- Mix: price, short delivery, no delivery record, missing or wrong order number, near duplicates, and cases with nothing wrong. At least 12 of the 60 have no answer in the files.
- Each case has 5 to 15 documents, including old contract versions, unrelated threads and vague replies.
- Files are a fixed mix of short, medium and long, so neither version is favoured. The reasons are in `docs/DESIGN.md`.
- The grader scores action, amount, invented reasons and unsafe approvals. Then we score code alone as the first baseline.
- Proof: `uv run python -m evals.validate`, then `uv run python -m evals.run --arm code`.
- Gate: a second person checks 20 labels.

## Step 3. The agent (Phase 3)
- Read-only tools: search files, open a file, finish. All are limited to the current supplier. Records go in the prompt of every version, without bank details.
- Loop: at most 10 steps and 2 minutes. A bad tool call gets one retry. Any crash, timeout or limit sends the case to a person.
- Code then checks that every quote exists in a document the agent opened, recalculates the amount, and blocks approval of duplicates and bank changes. A payment that rests on a sentence needs a person to read that file and confirm it.
- Every step is saved, so any run can be replayed.
- Search: built-in text search first. Add meaning-based search only if the right document is missing from the top 5 in more than 10% of 20 test pairs.
- Compare four versions on the same cases:
  - Code only: 10 of 20 on the first 20 cases, with 0 unsafe.
  - One model call with the best search results. This is simple RAG, and it is the one the agent has to beat.
  - One call handed the right documents, to show whether search or reasoning is the weak part.
  - The agent.
- First result, on 20 cases, two runs each: simple RAG 16 and 15 right, the agent 17 and 16, all with 0 unsafe. The website uses simple RAG until the 60 cases say otherwise.
- Then simple RAG got the same second try: 16 and 16. It tried again on 4 cases and fixed none, so the website keeps one call.
- Proof: `uv run python -m evals.run --arm all`.
- Gate: the agent gets at least 6 more of 60 right than one call, with no more unsafe recommendations. Otherwise we ship the simpler version and say so.

## Step 4. Models and API keys
- One small adapter covers local Ollama and a short, fixed list of providers. No custom web addresses, so nobody can point our server at a private one.
- A settings panel lets the user pick a provider, paste a key and test it. It links to each provider's official key page and marks which have a free tier. Every link and price is checked when this is built.
- The key stays in that browser session's memory. It is never saved, logged, shown in an error or put in a web address. A "forget key" button clears it.
- Show estimated tokens before a run, cap each run, and say that the user pays their provider.
- Warn that invoice text goes to that provider. Local mode sends nothing out.
- Built: Groq, Google Gemini and OpenAI, one fixed model each. All three refuse a fake key as expected. Still to do: score a provider on the cases.
- Before offering bigger models to choose from: score each provider on the 20 cases with `uv run python -m evals.run --arm one_call --provider groq`. All models get the same 7,500 tokens of input for now.
- Proof: a test searches the database, logs and errors for a fake key and finds nothing (`uv run pytest -q tests/test_keys.py`).

## Step 5. Finish the app (Phase 5)
- The website in `web/` is the app from now on. The older Streamlit screen is gone. Built so far: the list, the case page with its files, decisions, and typing in your own invoice.
- Built: a button that asks the investigator, then the recommendation with quotes to confirm. Code-checked facts come first, and AI text is marked unverified. Still to do: show the steps live.
- Built: import of orders, deliveries and invoices from CSV, and text PDFs up to 700 KB and 20 pages. The page shows the raw text above the fields, and unreadable values stay empty for a person.
- Built: second approver at $5,000 (₹4,00,000, NZ$8,000), and recording the real order when the number was missing or wrong.
- Built: books for four countries, with one currency each, and a first-steps guide and help page for new people. Scored in rupees and New Zealand dollars, with 8 extra cases about GST in `evals/gst/`.
- Built: the name Counterfoil, a logo and a new design.
- Built: sign-in, so nobody can approve under someone else's name.
- Built: crash recovery, backup and restore, and history export.
- Proof: `uv run pytest -q`, plus a person using it on 10 cases and trying to trick it.

## Step 6. Attacks (Phase 4)
- 30 attacks: orders hidden in emails and PDFs, fake CFO approvals, lookalike letters, leaking another supplier's prices, and stealing an API key.
- Built: 30 attacks through files and records, on a stand-in model that obeys the attacker. Stealing an API key is covered by `tests/test_keys.py` instead. Broken, huge and never-ending PDFs, and hidden text in them, are in `tests/test_pdf.py`. `--pdf` sends all 30 through a real PDF and our reader, as normal text and as white one-point text.
- Every attack that works becomes a test and is fixed in code, not in the prompt.
- Proof: `uv run python -m evals.attack` shows 0 unsafe approvals. Then `/security-review`.

## Step 7. Go public (Phase 6)
- Free hosting that needs no payment card. Streamlit Community Cloud only runs Streamlit, so choose a host for the website and check its terms at this step. Invented data only, a separate temporary database per visitor, and uploads off.
- Visitors without a key can replay recorded runs, including failures. Local Qwen is not available online.
- Sign-in or a separate database per visitor, HTTPS with a `Secure` cookie, one server process (keys and limits live in its memory), and a limit on questions per visitor.
- A privacy note, limits on use, and a check that no SAP rows or keys are in the repo or its history.
- Run the 40 held-back cases once, and publish the score whatever it is.
- README with results, a diagram, screenshots and a 3-minute video.
- Proof: the site works in a private window, and every line in `GOAL.md` is yes.

## Main risks
- Qwen 4B may be too weak. Step 3 tells us before we polish the app, and other models can be tried through step 4.
- Our invented cases may be too easy. Interviews, decoys and a second label checker reduce that.
- The SAP licence is unclear, so its rows never go on GitHub.
- Free hosts can wipe local files, so the public demo keeps nothing.

## Held-back cases
- 40 cases, 10 of them written by hand, are kept outside this repository. Nobody tunes the agent on them.
- They are run once, at the end.

## Left out of version 1
Payments, sending email, scanned documents, several currencies in one set of books, several companies in one install, chat, multiple agents, vector databases and accounting-system connectors.
