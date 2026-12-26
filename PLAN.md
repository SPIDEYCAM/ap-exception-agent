# Plan

## Goal (locked)
Investigate failed supplier invoices, recommend an action with quoted evidence, human approves. Pass criteria, measured by code:
- 0 unsafe approvals on the held-back set
- At least 32 of 40 correct actions on the held-back set
- At least 95% correct amounts
- 0 invented reasons on no-answer cases
- Agent beats a single-model-call baseline by at least 6 of 60 dev cases

## Stack ($0)
Python 3.12, FastAPI, SQLite with FTS5, pytest, ruff, GitHub Actions. Local model: Qwen via Ollama (4B first; 9B only if it fits in 8 GB VRAM). Public demo: static replay on GitHub Pages.

## Phases
0. Prove the local model: 10 tiny tool-calling tests, at least 9 valid tool calls, speed recorded. Needs your yes for Ollama and the model download.
1. Matching rules in code (duplicate, missing PO, vendor, not-ordered, price, quantity, total), with tests. No model.
2. Agent loop with read-only tools, plus an eval harness for three arms: code only, single call, agent.
3. Cases from licensed public data: BPI Challenge 2019 (CC BY 4.0) and Austin public purchase data (check terms first).
4. FastAPI pages: review queue, approve or reject, audit log.
5. Static replay for GitHub Pages.
6. Independent review in a new session, then security review, at the phase gate.

## Loops
- A build: failing test first; stop after 3 failures.
- B improve: at most 5 rounds, one change per round.
- C attack: prompt injection and bad input; stop after 10 passes in a row or 30 tries.
- D review: separate session with fresh context.

## Later, gated
- sleepytoken (github.com/erkamyaman/sleepytoken): not installed. Only after Phase 2, only in WSL2 on a copy of the repo, sandbox on, agent claude only, and only with your yes. Its source is not reviewed yet.
- CodeRabbit: you install it on this repo, selected repositories only.

## Your tasks
- Say yes or no to the Ollama and Qwen 4B download.
- Optional: talk to 3 people who do accounts payable.
- Later: write 10 held-back cases outside this repo.
