"""How well the AI fills in the form from invented bills: `uv run python -m evals.bills [--country NZ] [--many 40]`.

The bills are Indian: Divya52/indian-gst-invoices on Hugging Face, CC BY 4.0 (docs/DATA.md). That set
has pictures and the right answers. We print the answers as text in six layouts, because we read text
and not pictures. So this skips the PDF step, and it measures the AI together with the code that checks it. An empty field is safe, a person types it. A wrong one is what counts.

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


def printed(bill, n):
    """(text, answers) in layout n % 6: 0 plain, 1 with tax on every line, 2 with a rounding line and two dates,
    3 with the rate before the quantity, 4 with long names on two lines, 5 with 10% off every line."""
    kind, less = n % 6, Decimal("0.9") if n % 6 == 5 else Decimal(1)

    def cut(value):
        return (Decimal(str(value or 0)) * less).quantize(Decimal("0.01"))

    def cash(value):
        return INDIA.show(Decimal(str(value)))[1:]

    day = "/".join(reversed(bill["invoice_date"].split("-")))
    seller, buyer = bill["supplier"], bill["buyer"] or {}
    goods = sum(cut(one["taxable_value"]) for one in bill["line_items"])
    taxes = {name: cut(bill["totals"][name]) for name in ("cgst", "sgst", "igst")}
    exact = goods + sum(taxes.values())
    total = exact.quantize(Decimal(1)) if kind == 5 else Decimal(str(bill["totals"]["grand_total"]))
    out = ["TAX INVOICE", seller["name"], seller["address"] or "", f"GSTIN: {seller['gstin']}", "",
           f"Invoice No: {bill['invoice_number']}     Dated: {day}", f"Buyer's Order No: PO-{7000 + n}"]
    if kind == 2:
        out.append("Order dated: 02/01/2025     Due date: 28/12/2027")
    out += ["", "Bill to:", buyer.get("name") or "Cash", f"GSTIN: {buyer.get('gstin') or '-'}", ""]
    names = ["Rate", "Qty"] if kind == 3 else ["Qty", "Rate"]
    out.append(f"{'Sl':<4}{'Description of Goods':<34}{'HSN/SAC':<10}" + "".join(f"{one:<14}" for one in names)
               + ("Disc     " if kind == 5 else "") + f"{'Amount':<16}" + ("GST %   Tax" if kind == 1 else ""))
    for i, one in enumerate(bill["line_items"], 1):
        line_tax = sum(Decimal(str(one[k] or 0)) for k in ("cgst_amount", "sgst_amount", "igst_amount"))
        cells = [f"{one['quantity']:g} {one['unit'] or ''}", cash(one["rate"])]
        if kind == 4:
            out += [f"{i:<4}{one['description']}", "    best quality, as per your sample"]
        out.append((" " * 38 if kind == 4 else f"{i:<4}{one['description']:<34}") + f"{one['hsn_sac'] or '':<10}"
                   + "".join(f"{cell:<14}" for cell in (cells[::-1] if kind == 3 else cells)) + ("10%      " if kind == 5 else "")
                   + f"{cash(cut(one['taxable_value'])):<16}" + (f"{one['gst_rate'] or 0:g}%   {cash(line_tax)}" if kind == 1 else ""))
    out += ["", f"Taxable value     {cash(goods)}"]
    out += [f"{name.upper()}     {cash(value)}" for name, value in taxes.items() if value]
    if kind == 2 and total != exact:
        out.append(f"Round off     {total - exact}")
    out += [f"Grand Total     {INDIA.sign}{cash(total)}", "", f"Bank: Test Bank   A/c No: 50100{n:06}   IFSC: TEST0001234"]
    return "\n".join(out), {"bank": f"50100{n:06}", "total": total, "tax": sum(taxes.values()), "shipping": 0}


def kiwi(bill, n):
    """(text, answers) of a New Zealand bill, in layout n % 5: 0 GST added at the end, 1 prices with GST in them,
    2 with freight and a payment slip at the bottom, 3 with the price before the quantity, 4 with long names on two lines."""
    kind = n % 5

    def cash(value):
        return f"{value:,.2f}"

    year, month, day = bill["invoice_date"].split("-")
    when = f"{int(day)} {pdf.MONTHS[int(month) - 1].capitalize()} {year}"
    rows = [(one["description"], Decimal(f"{one['quantity']:g}"), Decimal(str(one["rate"]))) for one in bill["line_items"]]
    goods = sum((q * p).quantize(Decimal("0.01")) for _, q, p in rows)
    freight = Decimal("35.00") if kind == 2 else Decimal(0)
    gst = Decimal(0) if kind == 1 else ((goods + freight) * Decimal("0.15")).quantize(Decimal("0.01"))
    total, bank = goods + freight + gst, f"00-0000-{n:07}-00"
    out = ["Tax Invoice" if n % 2 else "TAXABLE SUPPLY INFORMATION", bill["supplier"]["name"], "12 Example Street, Penrose, Auckland",
           "GST No: 000-000-000", "", f"Invoice Number   {bill['invoice_number']}", f"Invoice Date   {when}",
           f"Reference   PO-{7000 + n}", "Due Date   20 Dec 2027", "", "To: Ourco Foods Ltd, 4 Dock Road, Napier", "",
           f"{'Description':<34}" + (f"{'Unit Price':<14}{'Quantity':<14}" if kind == 3 else f"{'Quantity':<14}{'Unit Price':<14}")
           + "Amount NZD"]
    for name, q, p in rows:
        cells = [f"{q:.2f}", cash(p)]
        if kind == 4:
            out += [name, "best quality, as per your sample"]
        out.append(f"{'' if kind == 4 else name:<34}" + "".join(f"{one:<14}" for one in (cells[::-1] if kind == 3 else cells))
                   + cash(q * p))
    if freight:
        out.append(f"Freight     {cash(freight)}")
    if kind == 1:
        out += ["", f"Total (GST inclusive)     ${cash(total)}"]
    else:
        out += ["", f"Subtotal     {cash(goods + freight)}", f"TOTAL GST 15%     {cash(gst)}", f"TOTAL NZD     {cash(total)}"]
    out += ["", f"Direct credit to {bank}. Terms: 20th of the month following."]
    if kind == 2:
        out += ["", "- - - PAYMENT ADVICE - - -", f"Customer: Ourco Foods Ltd     Amount due: {cash(total)}     Amount enclosed: ________"]
    return "\n".join(out), {"bank": bank, "total": total, "tax": gst, "shipping": freight}


def judged(got, want, place, number=False):
    """"right", "empty" or "wrong: what it said"."""
    if not got:
        return "empty"
    same = Decimal(place.number(got)) == Decimal(str(want)) if number else got.lower() == str(want).lower()
    return "right" if same else f"wrong: {got}, not {want}"


def compare(bill, n, chat, place):
    """{field: "right", "empty", "none" (not on the bill, and left out) or "wrong: what it said"}."""
    text, sums = (kiwi if place is NZ else printed)(bill, n)
    values, lines, _ = pdf.fields(text, chat, place)

    def judge(got, want, number=False):
        return judged(got, want, place, number)

    ends = {"supplier": judge(values["supplier"], bill["supplier"]["name"]), "number": judge(values["number"], bill["invoice_number"]),
            "order": judge(values["order"], f"PO-{7000 + n}"), "date": judge(values["date"], bill["invoice_date"]),
            "bank": judge(values["bank"], sums["bank"]), "total": judge(values["total"], sums["total"], True),
            **{name: judge(values[name], sums[name], True) if sums[name] or values[name] else "none"
               for name in ("tax", "shipping")}}
    if len(lines) != len(bill["line_items"]):
        return ends | {"items": f"wrong: {len(lines)} lines, not {len(bill['line_items'])}"}
    for got, one in zip(lines, bill["line_items"], strict=True):  # the second line of a name is part of it too
        got["item"] = got["item"].removesuffix(" best quality, as per your sample") if one["description"] in got["item"] else got["item"]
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
            if end not in ("right", "none"):
                print(f"bill {n} (layout {n % (5 if place is NZ else 6)})  {field}: {end}", flush=True)
    print(f"\n{len(chosen)} bills")
    for field in dict.fromkeys(field for field, _ in counts):
        print(f"{field:<10}" + "  ".join(f"{end} {counts[field, end]}" for end in ("right", "none", "empty", "wrong")))


if __name__ == "__main__":
    main()
