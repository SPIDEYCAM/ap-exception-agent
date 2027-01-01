"""How well real PDF files fill in the form: `uv run python -m evals.einvoice [--many 12] [--skip 0]`.

The files are the e-invoice samples of ZUGFeRD/corpus on GitHub, Apache 2.0 (docs/DATA.md), German and
French, in euros. Each PDF carries its own answers as XML, so nobody had to type them. This goes through
the whole path, PDF reader included. The XML can say things the page does not, so read each "wrong" by hand.
"""

import argparse
import io
import json
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

from desk import country, model, pdf
from evals.bills import judged

FOLDER = Path(__file__).parent.parent / "data" / "raw" / "zugferd"
EU = country.COUNTRIES["EU"]
REPLIES = Path(__file__).parent.parent / "data" / "runs" / "einvoice.json"


def answers(data):
    """What the XML inside this PDF says, or None for a credit note, another currency or no lines."""
    xml = next(files[0] for name, files in PdfReader(io.BytesIO(data)).attachments.items() if name.lower().endswith(".xml"))
    if b"<!DOCTYPE" in xml:
        raise ValueError("This XML defines its own entities, which can fill the memory.")
    root = ElementTree.fromstring(xml)
    for node in root.iter():
        node.tag = node.tag.rpartition("}")[2]  # the two versions of the format differ in namespace

    def said(node, *paths):
        found = (node.find(f".//{path}") for path in paths)
        return next((" ".join(one.text.split()) for one in found if one is not None and one.text), "")

    day = said(root, "IssueDateTime/DateTimeString")
    lines = [{"item": said(line, "SpecifiedTradeProduct/Name"), "billed": said(line, "BilledQuantity"),
              "price": said(line, "NetPriceProductTradePrice/ChargeAmount")}
             for line in root.iter("IncludedSupplyChainTradeLineItem")]
    lines = [line for line in lines if line["billed"] and line["price"]]
    if not lines or said(root, "ExchangedDocument/TypeCode", "HeaderExchangedDocument/TypeCode") == "381" or said(
            root, "InvoiceCurrencyCode") != "EUR":
        return None
    return {"supplier": said(root, "SellerTradeParty/Name"), "date": f"{day[:4]}-{day[4:6]}-{day[6:]}" if day else "",
            "number": said(root, "ExchangedDocument/ID", "HeaderExchangedDocument/ID"),
            "order": said(root, "BuyerOrderReferencedDocument/IssuerAssignedID", "BuyerOrderReferencedDocument/ID"),
            "bank": said(root, "PayeePartyCreditorFinancialAccount/IBANID"),
            "total": said(root, "GrandTotalAmount"), "tax": said(root, "TaxTotalAmount"),
            "shipping": str(sum(Decimal(one.text) for one in root.iterfind(".//SpecifiedLogisticsServiceCharge/AppliedAmount"))),
            "lines": lines}


def compare(want, found, chat):
    """({field: "right", "empty", "none" (not on the bill, and left out), "extra: what it said" (the XML is silent)
    or "wrong: what it said"}, doubts)."""
    values, lines, doubts = pdf.fields(found, chat, EU)
    ends = {}
    for name in pdf.FIELDS:
        got, answer = values[name], want[name]
        if name == "bank":
            got, answer = got.replace(" ", ""), answer.replace(" ", "")
        number = name in ("tax", "shipping", "total")
        blank = not answer or number and not Decimal(answer)
        ends[name] = ("extra: " + got if got else "none") if not answer else (
            "none" if blank and not got else judged(got, answer, EU, number))
    def same(got, one):
        return all(judged(got[key], one[key], EU, True) == "right" for key in ("billed", "price"))

    ends["lines"] = Counter(right=sum(any(same(got, one) for got in lines) for one in want["lines"]), all=len(want["lines"]),
                            wrong=sum(bool(got["billed"]) and not any(same(got, one) for one in want["lines"]) for got in lines))
    if len(lines) != len(want["lines"]):
        return ends | {"items": f"wrong: {len(lines)} lines, not {len(want['lines'])}"}, doubts
    each = [judged(got[key], one[key], EU, True) for got, one in zip(lines, want["lines"], strict=True) for key in ("billed", "price")]
    each += ["empty" if not got["item"] else "right" if got["item"].lower() in one["item"].lower() or one["item"].lower() in got["item"].lower()
             else f"wrong: {got['item']}, not {one['item']}" for got, one in zip(lines, want["lines"], strict=True)]
    return ends | {"items": next((e for e in each if e.startswith("wrong")), "empty" if "empty" in each else "right")}, doubts


def recorded(replies):
    """`model.chat`, but a question it has answered before is not asked again. It answers the same way each
    time (temperature 0), so a change in our code can be scored in seconds."""
    def chat(messages, schema):
        key = json.dumps([model.MODEL, messages, schema])
        if key not in replies:
            replies[key] = model.chat(messages, schema=schema, timeout=180)["content"]
            REPLIES.write_text(json.dumps(replies), encoding="utf-8")
        return {"content": replies[key]}
    return chat


def main():
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--many", type=int, default=12)
    parser.add_argument("--skip", type=int, default=0)
    options = parser.parse_args()
    counts, rows, seen, chosen = Counter(), Counter(), set(), []
    for file in sorted(FOLDER.glob("*.pdf")):
        want = answers(file.read_bytes())
        if want and str(want) not in seen:  # the same sample comes back in every version of the format
            seen.add(str(want))
            chosen.append((file, want))
    chat = recorded(json.loads(REPLIES.read_text(encoding="utf-8")) if REPLIES.exists() else {})
    print(f"{len(chosen)} different bills in {FOLDER.name}")
    for file, want in chosen[options.skip:options.skip + options.many]:
        start = time.monotonic()
        try:
            ends, doubts = compare(want, pdf.text(file.read_bytes()), chat)
        except (ValueError, model.Unavailable) as error:
            print(f"{file.stem}  not read: {error}", flush=True)
            counts["bill", "not read"] += 1
            continue
        print(f"{file.stem}  {time.monotonic() - start:.0f} s", flush=True)
        rows += ends.pop("lines")
        for field, end in ends.items():
            counts[field, end.split(":")[0]] += 1
            if end not in ("right", "none"):
                print(f"    {field}: {end}", flush=True)
        for doubt in doubts:
            print(f"    doubt: {doubt}", flush=True)
    for field in dict.fromkeys(field for field, _ in counts):
        print(f"{field:<10}" + "  ".join(f"{end} {counts[field, end]}" for end in ("right", "none", "extra", "empty", "wrong", "not read")))
    print(f"quantity and price of a line: {rows['right']} of {rows['all']} right, {rows['wrong']} wrong")


if __name__ == "__main__":
    main()
