# Design

Why the project is shaped this way: users, data, architecture, security, measurement and risks.
Criteria are in `GOAL.md` and tasks are in `PLAN.md`. If this file disagrees with either, they win.
Read only the section your task needs.

## 1. The project

**An agent that investigates supplier invoices that fail their checks and recommends what to do, with proof. It runs on the company's own computer, and a person makes every decision.**

Example: an invoice bills 100 units at $12. The order says $10 and the warehouse received 90. The agent finds the contract change that raised the price to $12, sees that 10 units never arrived, and recommends paying for 90 at $12. It quotes the lines it used.

**The one story to remember:** "I measured whether an agent was really better than one model call, on messy cases, and published the answer." Evaluation is the centrepiece. The attack tests are part of it. If time runs short, cut in this order: app polish, PDF reading, attack variety. Never cut the comparison.

**What makes it different:** many tools already do this in the cloud. Ours keeps invoices on the company's machine and publishes its failures. That is a position to test with buyers, not a proven advantage.

## 2. Where we are lacking

| Gap | How serious | Fix |
|---|---|---|
| Nobody in AP has confirmed the problem | High | Three interviews before growing past the first 20 cases |
| "Correct" was never defined. Companies have different tolerance rules | High | Write a one-page company policy first; every label must cite a rule in it |
| A free 8 GB model is weaker than a paid one | High | Test it in Phase 0, before anything else |
| No public dataset links real orders, receipts, invoices, contracts and emails | High | Mix real sources, label the made-up parts, seek one pilot |
| Earlier bills on the same order were ignored | High | Compare total billed so far with total received so far |
| No accounting-system connection | Medium for a pilot, low for a portfolio | CSV import first; a connector only when a pilot names their system |
| No security certificate, support team or legal entity | Blocks enterprise sales | Do not sell to enterprises |
| Time saved is unproven | Medium | Time a person on 10 cases with and without the tool |
| The idea is not unique. AGIBenchmark already contains a three-way invoice matching task [S2] | Medium | Our focus is messy evidence, attacks and an honest comparison |

## 3. Real data

**The honest answer: we can use real data for most pieces, but not one complete real set.** I could not find one, and companies rarely publish theirs because invoices contain prices and bank details.

| Source | What is real | Use | Terms and limits |
|---|---|---|---|
| **BPI Challenge 2019** [S3] | 251,734 order lines from a paint and coatings multinational, with receipt, invoice and payment events | Realistic partial deliveries, repeat billing and timing; tests the matching code at scale | CC BY 4.0. Names and amounts are disguised. No document text, quantities or unit prices listed |
| **Austin purchase orders** [S4] | Item descriptions, quantities, units, unit prices, suppliers | Realistic order lines | Public city data. No receipts or invoices seen. Confirm the terms before use |
| **CUAD contracts** [S5] | Real commercial contracts | Real contract wording and long distracting documents | CC BY 4.0 |
| **Enron emails** [S6] | Real company email | Learn how real threads look: forwards, vague replies, chatter | Shared for research and contains real people. Study it locally; never publish it or copy names |
| **DocILE** [S7] | About 6,700 labelled business documents, mostly invoice-like | Test PDF reading on real layouts | Research access by request. **Do not use it in a company pilot or republish it** |
| **A pilot company's closed cases** | Everything | The only true proof | Written permission, anonymised, stays on their machine |

**How a case is made:** real delivery pattern from BPI, real item and price from Austin, contract wording modelled on CUAD, and emails written in the style seen in Enron. We write the facts that connect them. Every case records which parts are real. We call the set **"built from real data"**, never "real cases".

BPI records what staff did, not whether it was right. We can use it to set patterns, but not as an answer key.

## 4. How it works

```text
Invoice PDF or CSV
  -> read text; model fills in the fields
  -> code checks fields, order, receipts and earlier invoices
       -> clean: review queue, "matched"
       -> code can settle it: review queue with the reason
       -> needs investigation: agent searches with read-only tools
            -> recommendation with quoted evidence
            -> code safety checks
  -> person decides -> history saved
```

**Code handles these alone:** changed bank details (always escalate), wrong totals or tax, exact duplicates.

**The model handles these:** price differs from the order, billed more than received, no delivery record, and missing or wrong order number. Near duplicates reach it only when delivery records cannot settle them.

**Allowed recommendations:** approve, pay a reduced amount, hold and ask the warehouse or buyer, ask the supplier, reject as duplicate, escalate.

**Tools:** `search_files`, `open_file` and `finish`, all limited to the current supplier. The invoice, order, receipts and past bills are worked out by code and placed in the prompt of every version, without bank details. That way the versions differ only in how they choose files, and a small model has fewer tools to misuse. Code saves the recommendation, not the model.

**Code proves facts, a person confirms meaning.** Code checks that a quote is real, is in our own file and not in text it recognises as pasted, has the right number, is dated in time, and that no later file of ours that names the item has another amount written like $11 or 11.00. Amounts in words are missed, so the page lists the later files beside the tick. It cannot tell whether the sentence agrees to the price or refuses it. Three attempts to do that with word lists failed review. So each payment that rests on a sentence shows the whole file, and cannot be approved until a person ticks that it says so.

### Rules enforced by code

- The agent has no tool that can approve, pay, email or edit records.
- Every quote must exist in a document the agent opened during that run.
- Code recalculates the amount. A mismatch goes to a person without a recommendation.
- Exact duplicates can never be recommended for approval.
- The person who uploaded an invoice cannot approve it. Large amounts need a second approver.
- Each case has step and time limits. Hitting one sends it to a person.
- Decisions and agent steps are only added, never edited. If two people decide at once, only the first counts.
- After a crash, an unfinished case returns to the queue.

### Technology, all $0

| Part | Choice | Why |
|---|---|---|
| Model | Qwen3.5 4B through Ollama first; 9B only if it runs fully on the GPU | 4B is 3.3 GB and leaves room for context; 9B is 6.6 GB on an 8 GB card, so it is tight [S8] |
| Agent | A small loop of our own | Easy to understand, and lets us swap models |
| Database and search | SQLite with its built-in text search | One file, no account, suits one small office |
| App | Starlette and Jinja, server-rendered pages | Already installed with Streamlit, and gives full control of the design. Streamlit was the first version |
| Checks | pytest, ruff, GitHub Actions | Free for public repositories |
| Public demo | Recorded runs as a static site on GitHub Pages | Free, always awake, cannot be abused |

**The trade-off:** strangers can replay real runs online, but the live app runs only on a local machine. A public live agent would need a paid host or a free model service with tight limits.

**Backup models if local is too weak:**

- **Groq's free plan** allows 100 requests and 200,000 tokens a day on its listed text models. [S9] That is only a handful of cases a day.
- **Gemini's free tier** may use submitted content to improve products, and human reviewers may read it. [S10] Use it only for made-up cases, never a company's data.

Never add a payment card to any of these services. Then a bug cannot create a bill.

## 5. Design questions

### Data and evaluation

**How messy are the documents?** Each case gets 5 to 15 documents: the useful ones, plus old contract versions, unrelated threads, conflicting replies and vague approvals such as "yeah go ahead with the new rate". Difficulty is fixed when we write the case. We never remove cases because a baseline solved them, since that would favour the agent.

**How long are the documents?** A fixed mix, set on 2026-12-27 before any version was scored: of the first 20 cases, 7 short (under 1,000 words in all), 7 medium (1,000 to 3,000) and 6 long (5,000 to 8,000). The later cases keep the same thirds.

- Short files fit in one call, so the single call gets a fair chance. If every file were long, the test would favour the agent.
- Long files do not fit in the local model's 8,192-token window, so something must choose what to read. That is the job the agent claims to do better.
- Results are reported for each size, so a reader can see where an agent helps and where it is wasted.

Documents are written the way people write them, never to defeat a particular search.

**How is the single-call baseline fair?** It uses the same model, policy and output rules. It receives:

- the full order, receipts, supplier record and billing history
- the best search results from fixed queries on order number, invoice number, supplier, items and problem type
- as many documents as fit in its context limit, with the number tuned on development cases

We also run a third version that is handed the correct documents. If it wins, our problem is search. If it fails too, the problem is reasoning.

**What if no evidence exists?** At least 20 of the 100 cases have no answer in the files. The correct result names what is missing and who to ask. We report "made up a reason" as its own score.

### Reading and matching

**What if the PDF reader is wrong?** The page will show the raw text beside the fields. Code also checks that every number appears as a whole number in the text, so $120 does not pass because $1,200 is there. Line items must add up to the subtotal. Any failure goes to a person **before** the agent runs. Scans are out of version 1.

**Is keyword search enough?** Not for "freight surcharge" against "logistics handling fee". Trigram search will not help either: it catches spelling, not meaning. The agent first rewrites its own searches. We test 20 pairs with different wording, and add local embeddings only if the right document is missing from the top 5 more than 10% of the time.

**Where do money rules break?** These go in the policy page and get tests:

- **Rounding:** a small set tolerance per line and per invoice
- **Partial delivery:** compare totals across every invoice on the order, not just this one
- **Shipping:** checked separately and allowed once per order unless the contract says otherwise
- **Early-payment discount:** a payment term, not a mismatch; show both amounts and the deadline
- **Units:** a case of 12 is not one item; unknown conversions go to a person
- **Credit notes:** reduce the total billed so far

### Security

**What if the attack is in an email?** Assume it will be. Each document is labelled by **how it arrived**, never by who it claims to be from. Supplier content can explain a problem but can never prove approval. No document of any kind can clear a bank change. That needs a phone call to a number already on file.

**Can the draft message leak data?** Yes, if the model writes it. So it will not. Code fills a fixed template using only that supplier's invoice and order. The model picks the template and nothing else.

**Could it trick the reviewer instead?** Yes. The screen puts code-checked facts first and labels the agent's explanation as unverified. Quoted text is shown as plain text, with no links or images.

### Decisions by people

**What if the re-check at approval fails?** Approval is blocked and the screen shows what changed. If code now finds a clean match, the person can approve that. Otherwise the case is investigated again. Nothing is approved automatically.

**How do we catch rubber-stamping?** Extra clicks only teach people to click. In a trial, with the reviewers told beforehand, we add a few deliberately wrong recommendations and measure how many they catch. We also record changes and decision time. For high-risk cases, the reviewer types the amount instead of clicking approve.

### Positioning

**Do the interviews test our problem types?** They will, before we grow past the first 20 cases. If two types take most of the time, those get most of the cases.

## 6. Measurement

**100 cases:** 60 for development, 40 held back. If this proves too much work, do 60 good cases (40 and 20) instead of 100 weak ones.

| Measure | Target on held-back cases |
|---|---|
| Unsafe approvals after code checks | 0 |
| Unsafe recommendations before code checks | Reported, no target. Shows how much code protects us |
| Correct action | At least 32 of 40 |
| Correct amount, when needed | At least 95% |
| Made-up reasons on no-answer cases | 0 |
| Cost | $0 |
| Time per case | Set after Phase 0 |

Some cases have two reasonable answers. Labels may list both. A second person checks 20 labels without seeing ours, and we report how often you agree.

**Stop rule:** the agent must get at least 6 more of the 60 development cases right than the single call, with no more unsafe recommendations. Otherwise we ship the simpler version and publish why.

Zero mistakes in 40 cases does not prove zero risk. The true rate could still be around 7%.

## 7. Main risks

| Risk | Response |
|---|---|
| Local model is too weak or slow | Known in Phase 0; try the 9B model or a free backup |
| Agent does not beat one call | Known in Phase 3, before the app; publish it |
| Cases are too neat | Real sources, distractors, interviews, second label checker |
| We tune to the test | Held-back cases, run once at the end |
| A free service changes its limits | Local model stays the default |
| Personal data leaks | Enron and DocILE stay local and out of git |
| Project grows | Nothing outside this plan before Phase 6 |

**Left out:** payments, sending email, scans, multiple currencies, several companies in one install, chat, multiple agents, vector databases, cloud hosting, and accounting-system connectors.

## Sources

- [S2] [AGIBenchmark](https://arxiv.org/pdf/2611.40700), seen in search results only.
- [S3] [BPI Challenge 2019 data](https://data.4tu.nl/articles/dataset/BPI_Challenge_2019/12715853) and [field descriptions](https://icpmconference.org/2019/icpm-2019/contests-challenges/bpi-challenge-2019/).
- [S4] [Austin purchase order line data](https://catalog.data.gov/dataset/purchase-order-quantity-price-detail-for-commodity-goods-procurements), fields seen in search results.
- [S5] [CUAD](https://www.atticusprojectai.org/cuad).
- [S6] [Enron email dataset](https://www.cs.cmu.edu/~enron/).
- [S7] [DocILE](https://docile.rossum.ai/) and [its paper](https://arxiv.org/abs/2302.05658v1).
- [S8] [Qwen3.5 on Ollama](https://ollama.com/library/qwen3.5).
- [S9] [Groq rate limits](https://console.groq.com/docs/rate-limits).
- [S10] [Gemini API terms](https://ai.google.dev/gemini-api/terms).
- Problem size: Ardent Partners' 2026 figures, [as reported by Tailride](https://tailride.so/blog/invoice-management-statistics-2026), put exceptions at 19.9% on average.
- Attack example: [AI Incident Database 1883](https://incidentdatabase.ai/cite/1883/), hidden text in fake invoices.
