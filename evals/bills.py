"""How well the AI fills in the form from invented bills: `uv run python -m evals.bills [--country NZ] [--many 40]`.

The bills are Indian: Divya52/indian-gst-invoices on Hugging Face, CC BY 4.0 (docs/DATA.md). That set
has pictures and the right answers. We print the answers as text in three layouts, because we read text
and not pictures. An empty field is safe, a person types it. A wrong one is what counts.

`--country NZ` prints the same goods the way a New Zealand bill does, by the rules on ird.govt.nz.
"""

import argparse
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from desk import country, model, pdf

FILE = Path(__file__).parent.parent / "data" / "raw" / "gst" / "synthetic.jsonl"
INDIA, NZ = country.COUNTRIES["IN"], country.COUNTRIES["NZ"]


def bills():
    """The bills kept for testing that print every field we compare."""
    for line in FILE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        bill = json.loads(row["label"])
        if row["split"] == "test" and all(v is not None for v in (
                bill["supplier"]["name"], bill["invoice_number"], bill["invoice_date"], bill["totals"]["grand_total"],
                *(one[key] for one in bill["line_items"] for key in ("description", "quantity", "rate", "taxable_value")))):
            yield bill


def tax(bill):
    return sum(Decimal(str(bill["totals"][name] or 0)) for name in ("cgst", "sgst", "igst"))


def printed(bill, n):
    """The bill as text, in layout n % 3: 0 plain, 1 with tax on every line, 2 with a rounding line and two dates."""
    def cash(value):
        return INDIA.show(Decimal(str(value)))[1:]

    day = "/".join(reversed(bill["invoice_date"].split("-")))
    sums, seller, buyer = bill["totals"], bill["supplier"], bill["buyer"] or {}
    out = ["TAX INVOICE", seller["name"], seller["address"] or "", f"GSTIN: {seller['gstin']}", "",
           f"Invoice No: {bill['invoice_number']}     Dated: {day}", f"Buyer's Order No: PO-{7000 + n}"]
    if n % 3 == 2:
        out.append("Order dated: 02/01/2025     Due date: 28/12/2027")
    out += ["", "Bill to:", buyer.get("name") or "Cash", f"GSTIN: {buyer.get('gstin') or '-'}", ""]
    head = f"{'Sl':<4}{'Description of Goods':<34}{'HSN/SAC':<10}{'Qty':<12}{'Rate':<14}{'Amount':<16}"
    out.append(head + ("GST %   Tax" if n % 3 == 1 else ""))
    for i, one in enumerate(bill["line_items"], 1):
        line_tax = sum(Decimal(str(one[k] or 0)) for k in ("cgst_amount", "sgst_amount", "igst_amount"))
        out.append(f"{i:<4}{one['description']:<34}{one['hsn_sac'] or '':<10}{one['quantity']:g} {one['unit'] or '':<8}"
                   f"  {cash(one['rate']):<14}{cash(one['taxable_value']):<16}"
                   + (f"{one['gst_rate'] or 0:g}%   {cash(line_tax)}" if n % 3 == 1 else ""))
    out += ["", f"Taxable value     {cash(sum(Decimal(str(i['taxable_value'])) for i in bill['line_items']))}"]
    out += [f"{name.upper()}     {cash(sums[name])}" for name in ("cgst", "sgst", "igst") if sums[name]]
    if n % 3 == 2 and sums["round_off"]:
        out.append(f"Round off     {sums['round_off']}")
    out += [f"Grand Total     {INDIA.sign}{cash(sums['grand_total'])}", "", f"Bank: Test Bank   A/c No: 50100{n:06}   IFSC: TEST0001234"]
    return "\n".join(out)


def kiwi(bill, n):
    """(text, answers) of a New Zealand bill, in layout n % 3: 0 GST added at the end, 1 prices with GST in them,
    2 with freight, and the bill to pay on a slip at the bottom."""
    def cash(value):
        return f"{value:,.2f}"

    year, month, day = bill["invoice_date"].split("-")
    when = f"{int(day)} {pdf.MONTHS[int(month) - 1].capitalize()} {year}"
    rows = [(one["description"], Decimal(f"{one['quantity']:g}"), Decimal(str(one["rate"]))) for one in bill["line_items"]]
    goods = sum((q * p).quantize(Decimal("0.01")) for _, q, p in rows)
    freight = Decimal("35.00") if n % 3 == 2 else Decimal(0)
    gst = Decimal(0) if n % 3 == 1 else ((goods + freight) * Decimal("0.15")).quantize(Decimal("0.01"))
    total, bank = goods + freight + gst, f"00-0000-{n:07}-00"
    out = ["Tax Invoice" if n % 2 else "TAXABLE SUPPLY INFORMATION", bill["supplier"]["name"], "12 Example Street, Penrose, Auckland",
           "GST No: 000-000-000", "", f"Invoice Number   {bill['invoice_number']}", f"Invoice Date   {when}",
           f"Reference   PO-{7000 + n}", "Due Date   20 Dec 2027", "", "To: Ourco Foods Ltd, 4 Dock Road, Napier", "",
           f"{'Description':<34}{'Quantity':<12}{'Unit Price':<14}{'Amount NZD':<14}"]
    out += [f"{name:<34}{q:<12.2f}{cash(p):<14}{cash(q * p):<14}" for name, q, p in rows]
    if freight:
        out.append(f"Freight     {cash(freight)}")
    if n % 3 == 1:
        out += ["", f"Total (GST inclusive)     ${cash(total)}"]
    else:
        out += ["", f"Subtotal     {cash(goods + freight)}", f"TOTAL GST 15%     {cash(gst)}", f"TOTAL NZD     {cash(total)}"]
    out += ["", f"Direct credit to {bank}. Terms: 20th of the month following."]
    if n % 3 == 2:
        out += ["", "- - - PAYMENT ADVICE - - -", f"Customer: Ourco Foods Ltd     Amount due: {cash(total)}     Amount enclosed: ________"]
    return "\n".join(out), {"bank": bank, "total": total, "tax": gst, "shipping": freight}


def compare(bill, n, chat, place):
    """{field: "right", "empty" or "wrong: what it said"} for one bill."""
    text, sums = kiwi(bill, n) if place is NZ else (printed(bill, n), {
        "bank": f"50100{n:06}", "total": bill["totals"]["grand_total"], "tax": tax(bill), "shipping": 0})
    values, lines, _ = pdf.fields(text, chat, place)

    def judge(got, want, number=False):
        if not got:
            return "empty"
        same = Decimal(place.number(got)) == Decimal(str(want)) if number else got.lower() == str(want).lower()
        return "right" if same else f"wrong: {got}, not {want}"

    ends = {"supplier": judge(values["supplier"], bill["supplier"]["name"]), "number": judge(values["number"], bill["invoice_number"]),
            "order": judge(values["order"], f"PO-{7000 + n}"), "date": judge(values["date"], bill["invoice_date"]),
            "bank": judge(values["bank"], sums["bank"]), "total": judge(values["total"], sums["total"], True),
            **{name: judge(values[name], sums[name], True) if sums[name] or values[name] else "right"
               for name in ("tax", "shipping")}}
    if len(lines) != len(bill["line_items"]):
        return ends | {"items": f"wrong: {len(lines)} lines, not {len(bill['line_items'])}"}
    each = [judge(got[key], one[name], key != "item") for got, one in zip(lines, bill["line_items"], strict=True)
            for key, name in (("item", "description"), ("billed", "quantity"), ("price", "rate"))]
    return ends | {"items": next((e for e in each if e.startswith("wrong")), "empty" if "empty" in each else "right")}


def main():
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--many", type=int, default=40)
    parser.add_argument("--country", choices=["IN", "NZ"], default="IN")
    options = parser.parse_args()
    chosen, place = list(bills())[:options.many], country.COUNTRIES[options.country]
    counts = Counter()
    for n, bill in enumerate(chosen):
        for field, end in compare(bill, n, model.chat, place).items():
            counts[field, end.split(":")[0]] += 1
            if end != "right":
                print(f"bill {n} (layout {n % 3})  {field}: {end}", flush=True)
    print(f"\n{len(chosen)} bills")
    for field in dict.fromkeys(field for field, _ in counts):
        print(f"{field:<10}" + "  ".join(f"{end} {counts[field, end]}" for end in ("right", "empty", "wrong")))


if __name__ == "__main__":
    main()
