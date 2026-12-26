# Data

The seven SAP files are in `data/raw/sap/`. Rebuild the clean database with `uv run python -m evals.sap`.
Raw downloads go in `data/raw/`, which git ignores. Checked on 2026-12-27.

| Source | Use | Licence | Decision |
|---|---|---|---|
| [SAP dataset on Kaggle](https://www.kaggle.com/datasets/mustafakeser4/sap-dataset-bigquery-dataset) | Linked orders (EKKO, EKPO), receipts and invoice history (EKBE), invoices (RBKP, RSEG), suppliers (LFA1), item names (MAKT). About 230 MB for those 7 files | Uploader says MIT. It is a copy of Google's public demo `cloud-training-demos.SAP_REPLICATED_DATA`, so the uploader may not be the one who can grant that. Don't republish raw rows until checked | **In use**, downloaded 2026-12-27 with Vedant's yes |
| [BPI Challenge 2019](https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1) | Real order, receipt and invoice timing from one company. No quantities or prices | CC BY 4.0, confirmed | Use for realistic patterns |
| [Austin purchase orders](https://data.austintexas.gov/d/3ebq-e9iz) | Real items, quantities, units, prices | None stated on the page | Hold until the terms are found |
| [Company Documents on Kaggle](https://www.kaggle.com/datasets/ayoubcherguelaine/company-documents-dataset) | 2,677 PDFs made from the Northwind sample | Apache 2.0 | Maybe in Phase 4, for PDF reading |
| [Purchase Orders and Supplier Performance on Kaggle](https://www.kaggle.com/datasets/thuandao/purchase-orders-and-supplier-performance-dataset) | One spreadsheet of orders, with no invoices or receipts listed | Apache 2.0 | Skip |

SAP demo data has a realistic structure, but it is not a real company's records. Say "SAP demo data", never "real data".
None of these include the emails and contracts the agent has to search. We write those ourselves.

## Cleaning the SAP files

- The files are change logs, so an order can appear several times. We keep the newest version and drop deleted ones.
- We keep the main demo company (client 250) and US dollars, and skip reversed invoices.
- Supplier invoice numbers are blank, so SAP's own document number is used.
- Result: 28,304 invoices, 33,186 order lines, 30,773 receipts, after taking out 4 that were cancelled.
- A random 686 of the invoices all came out `matched`, and only 4 orders in the whole set are billed beyond what was received. So this data tests false alarms and speed. The problem cases have to be planted.
