# Rules for this repo

- The agent's tools are read-only. Nothing the model calls may approve, pay, email or edit a record.
- Money, totals and matches are computed by code, never by the model.
- No real company or supplier data in this repo. Use synthetic data or licensed public data, with its source and licence written down.
- Held-back evaluation cases never go in this repo. They live outside it.
- No secrets in the repo. `.env` stays ignored.
- Before any download or install, stop and ask with the exact name, source and size.
- Each task: write a failing test first, then make it pass. Stop after 3 failed attempts and show the evidence.
- Commit messages carry no AI attribution lines (no Co-Authored-By, no "Generated with" footer).
- Keep replies short. One task per session.
