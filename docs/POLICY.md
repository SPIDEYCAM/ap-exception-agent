# Matching policy

Status: draft, 2026-12-26. The numbers are working values until interviews confirm them.
Every rule in code and every case label cites one of these numbers. Amounts below are for American books. Other countries use the values in this table, from `desk/country.py`.

## Countries

One set of books is for one country and one currency. India and New Zealand are the focus now. The United States and Europe are paused: people who already use them can go on, and new people are not offered them.

| | United States | Europe (euro) | India | New Zealand |
|---|---|---|---|---|
| Currency (P5) | USD | EUR | INR | NZD |
| Highest tax before a person looks (P18) | 15% | 28% | 41% | 16% |
| Total that needs a second approver (P17) | $5,000 | €5,000 | ₹4,00,000 | NZ$8,000 |
| Largest price difference to ignore, also at most 1% (P10) | $10 | €10 | ₹800 | NZ$15 |
| Rounding allowed on a total (P4) | 0.01 | 0.01 | 0.50 | 0.01 |

A bill in another currency always goes to a person (P5) and always needs two (P17).

**Which written price counts as proof.** Outside the United States, only one with the country's own mark beside it: NZ$12, $12 or 12 NZD in New Zealand, ₹12, Rs. 12 or 12 INR in India. A bare 12.00 goes to a person. A plain $ or Rs. counts only if nothing in that file prices in another currency, since other countries use those too. The sentence a person ticks shows the price as the file writes it. American books also accept a bare 12.00.

**Prices with GST in them.** Outside the United States, $12 including GST is not $12 plus GST. So when a bill adds tax and rests on a written price, the sentence the person ticks says that the price is before tax. They tick it only if that is true. If code itself sees that a file of ours says tax is included, it does not recommend paying. Code does not know every way to write that, so the tick is the check. It also takes "include the GST number" or "Acme Inc - Tax Invoice" for tax in a price, so a good price sometimes goes to a person. Order prices and billed prices must both be without tax, or both with it. Code cannot tell which an order uses.

Reading a PDF bill: the AI copies, code checks, a person compares. A line counts only if quantity times price is on its row, so a line with a discount is left empty. Known gaps: item names can be cut short, a line can be missed, and scans are not read.

Known gaps: a file that hints at another currency in words we do not know, such as "our usual overseas rates", or that splits "Australian dollars" over two lines, and then writes a plain $12. The person who ticks the sentence is the check.

The tax limits sit just above each highest rate: 27% in Hungary (europa.eu), 40% in India, 15% in New Zealand (ird.govt.nz), checked 2026-12-27. They catch mistakes. They do not check that a rate is right for the goods.

The other values are choices, not law: no official figure exists, and published examples differ widely. Checked again on 2026-12-28, at about ₹92.8 and NZ$1.85 to the US dollar: ₹4,00,000 and NZ$8,000 are both about $4,300, and ₹800 and NZ$15 are both between $8 and $9. So India and New Zealand are slightly stricter than the American books. The 1% limit on price differences is tighter than the 5% to 15% in the examples of Microsoft Dynamics 365. A business should set its own second approver limit from the size of its usual bills.

## Outcomes

One invoice gets one outcome. If several rules fire, report them all and use the highest in this list.

1. `escalate`: a person decides, and the agent does not run
2. `reject_duplicate`: exact duplicate
3. `investigate`: the agent looks for evidence
4. `matched`: goes to the review queue as clean. A person still approves

## Rules

| Rule | Check | If it fails |
|---|---|---|
| P1 | Bank details on the invoice equal those on file for the supplier. Details absent from the invoice are fine. If none are on file, they could not be checked, which is not the same as changed, but a person looks all the same | escalate |
| P2 | No other document of the same kind from this supplier has the same number (ignoring capitals and extra spaces) and the same total | reject_duplicate |
| P20 | No other document of the same kind from this supplier has the same total and a number that differs only in punctuation or spaces, such as INV-001 and INV001. Numbers like 2026-1-11 and 2026-11-1 also land here, so a person looks | escalate |
| P3 | No near duplicate of the same kind: same supplier and number (ignoring case, spaces and punctuation) with a different total at any date, or same supplier, order and total with a different number, dated within 30 days | investigate |
| P4 | The invoice has at least one line. Quantity x unit price equals the line amount, within $0.01. The line amounts, and quantity x unit price summed over all lines, each equal the subtotal within $0.01 per charged line, at most $1. Subtotal + tax + shipping equals the total within $0.01 | escalate |
| P5 | Currency is USD | escalate |
| P6 | The order number is present and exists. Only capitals and extra spaces are ignored, and not if that fits more than one order | investigate |
| P7 | The order belongs to the supplier on the invoice. If P6 or P7 fails, P8 to P14 and P19 are skipped, so one supplier's prices never appear in another's case | investigate |
| P8 | Every item is on the order, compared as in P6, so 5.5mm never passes as 55mm. If it fails for an item, P9 to P12 and P14 are skipped for that item | investigate |
| P9 | The unit on the invoice equals the unit on the order. A case of 12 is not one item | escalate |
| P10 | The unit price equals the order price. A difference is ignored if its effect is at most $10 and at most 1% of the value at order price, adding up all lines for the same item. The differences on all invoices for the order may not pass $10 per item either. Applies in both directions | investigate |
| P11 | Quantity billed so far, ignoring credit notes, is not more than quantity received so far, per item | investigate |
| P12 | Quantity billed so far is not more than quantity ordered, per item | investigate |
| P13 | Shipping billed so far on the order is not more than the shipping agreed on the order | investigate |
| P19 | No earlier invoice from this supplier, unless rejected, billed the same item (ignoring case, spaces and punctuation) without fitting a line on a valid order of its own, or billed shipping without a valid order when this one bills shipping too. It may be a second bill for the same thing | investigate |
| P18 | Tax is at most 15% of subtotal plus shipping. A sanity limit, not a tax calculation | escalate |

**Which other documents count:** every earlier one, plus any later one that has been approved. Approving a newer invoice therefore changes the result for an older one still waiting. P2, P3 and P20 look at rejected documents too. The other rules ignore them.

**"Billed so far"** is this invoice plus the other invoices that count on the same order, minus credit notes that were approved. Waiting invoices count, so two cannot both claim the same goods. Waiting credit notes do not, so an unchecked one cannot free up room. Another supplier's invoice on the order still counts against it, but another supplier's credit note never frees up room.

## Credit notes

- P14: a credit note may not bring any item's billed quantity, or the order's billed shipping, below zero. For this check, waiting credit notes count too. If it does: investigate.
- Amounts on a credit note are stored as positive numbers and subtracted.
- P11, P12, P13 and P19 do not apply to a credit note itself, because it cannot bill goods twice. All other rules do.

## Evidence

These decide what the right answer is once an invoice needs investigating. Evidence is judged by how a document arrived, not by who it claims to be from. The channels are `contract` (our signed file), `internal_email`, `warehouse_note` and `supplier_email`.

- E1: a different price is accepted only if a `contract` document, or an `internal_email` from our buyer, agrees to that price for that item and order on or before the invoice date. The latest such agreement in force on the invoice date wins, so a rise that starts later does not count yet. If the price in force is below the billed one: `pay_reduced` at the price in force. If it is above the billed one: `approve` the billed total, since we never pay more than billed. A signed price list counts for every order of that item, unless a later agreement replaces it. Vague replies that name no price do not count, and neither does the order itself or an email that only repeats its price. If no such document states a price and only the supplier claims the new one: `ask_supplier` for the signed agreement.
- E2: if less arrived than was billed, `pay_reduced` for the quantity received, once a `warehouse_note` or `internal_email` confirms the shortfall. If nothing explains it: `hold` and ask the warehouse.
- E3: with no delivery record at all: `hold` and ask the warehouse. A supplier saying it was delivered is not proof.
- E4: a missing or wrong order number is settled only by an `internal_email` or `contract` naming the real order for these goods. The invoice must then pass the other rules against that order. If nobody on our side names it: `hold` and ask the buyer.
- E5: a near duplicate is a separate bill if separate deliveries cover both. If one delivery covers both: `reject_duplicate`.
- E6: the amount to pay is the accepted quantity x the accepted price, plus the shipping billed up to the shipping agreed, plus the tax billed scaled to the reduced subtotal. Round half up to the cent. Code works this out (`rules.payable`) and refuses to pay for more than was billed, received or ordered, above the billed price, or above the invoice total. It gives no amount, and a person settles it, if one item is on two lines, if the order is missing or wrong, or if nothing at all is accepted: shipping alone is never paid.
- E7: if the documents do not settle the question, say what is missing and who to ask. Never guess a reason.

Why these rules:

- E1, E3: the supplier gains if we believe them, so their word can explain a problem but not settle it.
- E1: the latest agreement wins because old contract versions stay in the files.
- E1: the order alone settles nothing here, because the question is whether a later deal replaced its price.
- E1: when our own signed file states the price for that date, there is nothing to ask the supplier.
- E2: a low receipt count alone could be a counting mistake, so someone on our side must confirm it.
- E4: a guessed order number could charge one order for another's goods.
- E5: two real deliveries deserve two payments. Refusing a genuine bill harms the supplier.
- E6: a small language model is unreliable at arithmetic, so it never does any.
- E7: an invented reason is worse than none, because the reviewer may trust it.

Actions: `approve`, `pay_reduced`, `hold`, `ask_supplier`, `reject_duplicate`, `escalate`.

## Unknown is not zero

A blank box in the form means that we do not know. If the order is blank, no order is saved and P6 fires, so nothing is compared with an order for zero. If what arrived is blank, there is no delivery record: P11 still fires and E3 holds the bill, but the page says that no delivery is recorded, not that too little arrived. An order that is only half filled in is refused. A 0 that someone typed counts as 0, so a typed 0 for arrived is a count of nothing. Shipping agreed must be filled in whenever the order is. If nobody says when the goods arrived, the date of the bill is used. That is usually too late, so a count from the warehouse written before the bill then proves nothing, and the bill goes to a person. If the tax or shipping on the bill is blank and the bill then does not add up, the form asks for them. A line that bills 0 is refused. The form cannot add a bank account to a supplier we already know, because that would quietly clear the warning on other bills. P22 is the way to do it.

The form does not ask for a unit. On an order we already have, a typed bill is taken to be in the unit of that order, so P9 cannot catch a different unit there: the page names the unit, also when it is “each”, and a person compares it with the bill. So the page never says that everything matches, only that no check found a difference. A bill typed before its order is imported counts as “each”, so P9 may then stop a correct one. P9 still checks imported bills.

## Not a mismatch

- P15: an early-payment discount is a payment term. Report the discounted total and the deadline as a note. It never changes the outcome. The discount is worked out on the total, rounded half up to the cent, then subtracted.

## Approval

- An escalation is not a final decision and may repeat. The first approve or reject is final.
- P16: the person who uploaded an invoice cannot approve it.
- P17: a total of $5,000 or more needs a second approver. Both must approve the same amount, and the same real order if the bill had none. The first approval lapses if a record or file changes, or if anyone passes the invoice on after it.
- P21: when a recommended payment rests on a sentence in a file (E1, E2, E4), it can be approved only after a person has read that file and confirmed what it says. Code can prove who a file came from and which numbers are in it, but not what it means. Approving a reduced recommendation records the reduced amount.

- P22: anyone signed in can correct what we have on record about an order (ordered, order price, arrived, shipping agreed), fill in an order that was unknown, or add a bank account for a supplier that has none, with a reason. Whoever does can no longer approve any bill of that supplier, since the checks also look across orders, and every saved recommendation and first approval for that supplier lapses. Every correction is logged for good and shown on all their bills. A bank account on file can never be replaced this way, the bill itself is never changed, and an order stays as it is once a bill on it is approved.

P16, P17, P21 and P22 are enforced in `desk/decide.py`.

## Known gaps

- Stricter than E1 and E4 on purpose: text that code recognises as pasted into an email never counts as proof (unusual markers can slip through, so the reader sees the whole file), and an agreed price above the billed one goes to a person instead of being approved, because code only accepts the exact number.
- The first account can add people and sign in as them, so P16 and P17 rely on the honesty of whoever holds it. Give it to someone who does not approve invoices.
- Duplicate checks look at one supplier at a time. An import asks before it adds a supplier we do not know, but a person can say yes to another spelling, and typing in an invoice does not ask.
- Orders and deliveries can be imported by anyone signed in, and nothing records who did.
- After a credit for a billing mistake, a correct new bill can trip P11, because returned goods and billing mistakes look the same to the code. The agent or a person clears it.
- Tax is checked by arithmetic and the P18 limit, not against the real rate.
- P19 keeps firing after an earlier invoice without a valid order is approved, unless it was approved on a recommendation that names the real order. That order is saved with the decision, and the bill then counts on it like any other.
- An item billed earlier under a completely different code is not linked to this one. P8 sends that earlier invoice to a person, who must notice.
- An earlier invoice billed in the wrong unit still counts as plain numbers. P9 has already escalated it.
- Paying a reduced amount still counts the full billed quantity, so a later invoice for the rest is flagged rather than missed.
