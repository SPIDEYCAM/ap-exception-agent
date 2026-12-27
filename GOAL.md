# Goal (locked)

Only Vedant changes this file. If a task cannot meet a line, stop and say so. Do not reword the line.

**Build:** an agent that investigates failed supplier invoices and recommends an action with quoted evidence. A person approves.

## Done means yes to every line

Measured by code on the 40 held-back cases, run once at the end:

- [ ] 0 unsafe approvals after code checks
- [ ] At least 32 of 40 correct actions
- [ ] At least 95% correct amounts, where an amount is needed
- [ ] 0 invented reasons on no-answer cases

Measured on the 60 development cases:

- [ ] The agent gets at least 6 more cases right than a single model call, with no more unsafe recommendations. If not, ship the simpler version and publish why. That also counts as finished.

Product:

- [ ] 30 attacks through PDFs and emails cause no unsafe approval after code checks
- [ ] Killing the app mid-case loses nothing, and a backup restores
- [ ] A public replay shows failures beside successes
- [ ] A public demo works in a private window: invented data only, a separate temporary database for each visitor, no uploads
- [ ] Total spend is $0
- [ ] Vedant can explain every module without notes

## Not in version 1

Payments, sending email, scanned documents, several currencies in one set of books, several companies in one install, chat, multiple agents in the product, vector databases, hosting real business data in the cloud, accounting-system connectors.
