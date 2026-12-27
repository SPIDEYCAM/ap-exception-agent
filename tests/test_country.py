"""The same desk in the US, Europe, India and New Zealand."""

import re
import time
from decimal import Decimal

import pytest

from desk import country, db, demo, evidence, guard, load, money, rules
from desk.decide import decide
from evals import cases
from tests.conftest import Shop

US, EU, IN, NZ = (country.COUNTRIES[c] for c in ("US", "EU", "IN", "NZ"))


def shop_in(place, **invoice):
    shop = Shop()
    country.choose(shop.conn, place.code)
    return shop, shop.invoice(**{"currency": place.currency} | invoice)


@pytest.mark.parametrize("place, text, value", [
    (US, "$1,234.50", "1234.50"), (US, "1,23,456", None), (US, "4,50", None), (US, "€5", None),
    (IN, "₹1,23,456.50", "123456.50"), (IN, "Rs. 12,34,567", "1234567"), (IN, "123,456", "123456"),
    (IN, "1,2,345", None), (IN, "$5", None),
    (NZ, "NZ$1,234.50", "1234.50"), (NZ, "$5", "5"),
    (EU, "€1.234,50", "1234.50"), (EU, "1,234.50", "1234.50"), (EU, "1234,5", "1234.5"),
    (EU, "12,50", "12.50"), (EU, "0,125", "0.125"), (EU, "1.234.567", "1234567"),
    (EU, "1.234", None), (EU, "1,500", None), (EU, "1.23.4", None), (EU, "1.234,567,8", None)])
def test_typed_numbers(place, text, value):
    if value is None:
        with pytest.raises(ValueError, match="price"):
            load.number(text, "price", place)
    else:
        assert load.number(text, "price", place) == Decimal(value)


@pytest.mark.parametrize("place, text, found", [
    (US, "now $12 or 13.50, not PO-11.00", {"12", "13.50"}),
    (IN, "now ₹1,23,456.50, Rs. 40 or INR 7", {"123456.50", "40", "7"}),
    (EU, "now €1.234,50 or 12,75 or 9 € or EUR 7, on 31.12.2026", {"1234.50", "9", "7"}),
    (EU, "€1.234 each", {"1234"}), (NZ, "NZ$12 or $13", {"12", "13"})])
def test_amounts_in_a_file(place, text, found):
    assert place.amounts(text) == {Decimal(x) for x in found}


@pytest.mark.parametrize("place, value, shown", [
    (US, "1234567.5", "$1,234,567.50"), (IN, "1234567.5", "₹12,34,567.50"), (IN, "99999", "₹99,999.00"),
    (IN, "100000", "₹1,00,000.00"), (IN, "123456789", "₹12,34,56,789.00"),
    (EU, "1234.125", "€1,234.125"), (NZ, "5", "NZ$5.00")])
def test_amounts_as_shown(place, value, shown):
    assert place.show(value) == shown
    if place is not EU:  # what a page shows can be typed back in
        assert place.number(shown) == place.show(value).removeprefix(place.sign).replace(",", "")


@pytest.mark.parametrize("place", [US, EU, IN, NZ])
def test_each_country_has_its_own_currency_tax_and_limits(place):
    usual = {"US": "80", "EU": "270", "IN": "400", "NZ": "150"}[place.code]
    lines = [("widget", "100", "10.00")]
    for tax, rules_fired in ((usual, set()), (str(1000 * place.tax_cap + 1), {"P18"})):
        shop, bill = shop_in(place, lines=lines, tax=tax)
        assert shop.fired(bill) == rules_fired
    other = "EUR" if place is not EU else "USD"
    shop, bill = shop_in(place, currency=other)
    assert "P5" in shop.fired(bill)


def test_an_indian_total_may_be_rounded_to_the_rupee_and_no_further():
    for total, fired in (("119", set()), ("118.50", set()), ("119.60", {"P4"})):
        shop, bill = shop_in(IN, tax="19", total=str(Decimal(total)))
        assert shop.fired(bill) == fired, total
    shop, bill = shop_in(US, total="100.50")
    assert "P4" in shop.fired(bill)


@pytest.mark.parametrize("place", [US, EU, IN, NZ])
def test_the_second_approver_limit_is_the_countrys(place):
    for total, saved in ((place.second - 1, "approve"), (place.second, "escalate")):
        shop, bill = shop_in(place, total=str(total))
        shop.conn.commit()
        decide(shop.conn, bill, "approve", "bo", "ok", rules.check(shop.conn, bill))
        assert shop.conn.execute("SELECT decision FROM decisions").fetchone()[0] == saved


def books(place):
    conn = db.connect(":memory:")
    for case in cases.all_cases():
        cases.load(conn, case)
    demo.fill(conn)
    if place is not US:
        country.localise(conn, place)
    return conn


@pytest.mark.parametrize("place", [EU, IN, NZ])
def test_the_examples_teach_the_same_thing_everywhere(place):
    here, there = books(US), books(place)
    for (bill,) in here.execute("SELECT id FROM invoices"):
        was, now = rules.check(here, bill), rules.check(there, bill)
        assert (was.outcome, {f.rule for f in was.findings}) == (now.outcome, {f.rule for f in now.findings})
        said = evidence.facts(there, bill)
        assert place.sign in said and "$" not in said.replace(place.sign, "")
    bodies = "".join(r[0] for r in there.execute("SELECT body FROM documents"))
    assert "$" not in bodies.replace(place.sign, "")


@pytest.mark.parametrize("place, agreed", [(EU, "€12,00"), (IN, "Rs. 12"), (NZ, "$12.00")])
def test_an_agreed_price_is_found_as_it_is_written_there(place, agreed):
    shop, bill = shop_in(place, lines=[("widget", "10", "12.00")])
    text = f"The agreed price of the widget is now {agreed} each"
    file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us",
                    date="2026-01-02", subject="Prices", body=text)
    answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, text)]}
    problems, claims = guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))
    assert problems == [] and f"agreed to {place.sign}12" in claims[0]["says"]
    dearer = shop.add("documents", vendor_id=shop.vendor, channel="internal_email", sender="us",
                      date="2026-01-03", subject="Widget", body=text.replace("12", "13"))
    assert guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))[0] and dearer


def test_an_import_uses_the_countrys_numbers_and_currency():
    conn = db.connect(":memory:")
    country.choose(conn, "EU")
    orders = "supplier;order;shipping;item;unit;quantity;price\nAcme;P-1;0;Pump;each;2;1.234,50\n"
    load.load(conn, "orders", orders, "ann", new=True)
    assert conn.execute("SELECT unit_price FROM po_lines").fetchone()[0] == "1234.50"
    bills = "supplier;invoice;order;date;item;unit;quantity;price;total\nAcme;1;P-1;2026-01-05;Pump;each;2;1.234,50;2.469,00\n"
    load.load(conn, "invoices", bills, "ann")
    assert conn.execute("SELECT currency FROM invoices").fetchone()[0] == "EUR"
    with pytest.raises(ValueError, match="Row 2"):
        load.load(conn, "orders", orders.replace("P-1", "P-2").replace("1.234,50", "1.234"), "ann")


@pytest.mark.parametrize("place, text", [
    (NZ, "US$12.00"), (NZ, "A$12"), (EU, "$12.00"), (EU, "12.00 USD"), (EU, "£12,00"), (IN, "$12.00"),
    (IN, "EUR 12.00"), (US, "€12.00"), (US, "NZ$12.00"), (US, "12.00 euros"), (US, "$12k"),
    (IN, "₹2 lakh"), (IN, "Rs. 3 crore"), (EU, "1 212,50 €"), (EU, "€1 234,50"), (EU, "at 1 212,50 each"),
    (NZ, "USD $12.00"), (NZ, "$12.00 USD"), (NZ, "AUD$12.00"), (NZ, "$12.00 AUD"), (NZ, "12.00 US dollars"),
    (NZ, "12.00 US$"), (NZ, "us$12.00"), (NZ, "(USD) 12.00"), (NZ, "SGD 12.00"), (NZ, "FJD 12.00"),
    (NZ, "12.00 Australian dollars"), (NZ, "USD: 12.00"), (NZ, "XPF 12.00"), (NZ, "12.00 XPF"),
    (US, "$12.00 CAD"), (US, "CAD $12.00"), (US, "MX$12.00"), (US, "12.00 Canadian dollars"), (US, "12.00 pounds"),
    (EU, "12.00 US dollars"), (EU, "PLN 12,00"), (EU, "12,00 zł"), (IN, "AED 12.00"), (IN, "12.00 US$"),
    (IN, "12.00 lakh"), (IN, "₹12L"), (IN, "₹12 Cr"), (IN, "₹12-lakh"), (EU, "€1 234 567,00"),
    (US, "$1\u00a0234.50"), (US, "$1 234.50"),
    (NZ, "US $12.00"), (NZ, "U.S. $12.00"), (NZ, "AU $12.00"), (NZ, "Australian $12.00"), (NZ, "$12.00 US"),
    (NZ, "$12.00 AU"), (NZ, "12.00 US-dollars"), (NZ, "12.00 Aussie dollars"), (NZ, "sgd 12.00"),
    (NZ, "Hong Kong $12.00"), (NZ, "12.00 Hong Kong dollars"), (NZ, "$12.00 in US dollars"), (NZ, "12.00 US $"),
    (US, "CA $12.00"), (US, "Canadian $12.00"), (US, "NZ $12.00"), (US, "12.00 Swiss francs"), (US, "12.00 yen"),
    (US, "12.00 pesos"), (EU, "12,00 Swiss francs"), (EU, "12,00 Fr."), (EU, "Kč 12,00"), (EU, "12,00 zloty"),
    (IN, "Dhs 12.00"), (IN, "12.00 dirhams"), (IN, "RM 12.00"), (IN, "NRs 12.00"), (IN, "Pakistani Rs 12.00"),
    (IN, "12.00 Pakistani rupees"), (IN, "Rs 12.00 PKR"), (IN, "12.00"), (NZ, "12.00"), (EU, "12,00"),
    (NZ, "Zorkmid 12.00"), (IN, "Zm. 12.00")])
def test_another_currency_or_an_unclear_amount_is_no_proof_but_still_a_conflict(place, text):
    assert not place.amounts(f"now {text} each")
    assert place.amounts(f"now {text} each", unclear=True)


@pytest.mark.parametrize("place, text, value", [
    (NZ, "NZD 12", "12"), (NZ, "12 NZD", "12"), (IN, "rs. 500", "500"), (IN, "500 INR", "500"),
    (IN, "500 rupees", "500"), (IN, "Rs 500/-", "500"), (EU, "12 euro", "12"), (US, "US$12", "12"),
    (US, "USD 12.5", "12.5"), (EU, "1\u202f212,50 €", "1212.50"), (EU, "at 9 €", "9"),
    (EU, "12 EUR 13,50", "13.50"), (NZ, "12 NZD 13.50", "13.50"), (US, "12 USD 13.50", "13.50"), (US, "$12.00 PCS", "12"), (IN, "Rs 12.00 PCS", "12"),
    (NZ, "$12.00 INC GST", "12"), (EU, "12.00€ TTC", "12"), (NZ, "NZ $12.00", "12"), (IN, "INR: 12.00", "12"),
    (NZ, "it cost us $12", "12"), (NZ, "New Zealand $12", "12"),
    (EU, "€1\u00a0234.50", "1234.50"), (US, "12.00 US dollars", "12"), (NZ, "12 New Zealand dollars", "12"),
    (US, "USD $12", "12"), (US, "$12.00 PER", "12"), (US, "12.00 (USD)", "12"), (IN, "₹4,00,000", "400000")])
def test_other_local_spellings_of_money(place, text, value):
    assert place.amounts(f"now {text} each") == {Decimal(value)}


def test_weights_and_counts_are_not_money():
    for text in ("weighs 20 pounds", "QTY 12", "from 2026\nUS dollars", "in 2026 (US dollars, each)", "10 XYZ 3", "Prices (US dollars)\n3.1 Jar", "tray of 24, US dollars", "on 2026-01-05", "PO-12.00", "5 kg"):
        assert not US.amounts(text, unclear=True), text


@pytest.mark.parametrize("piece", ["10.00 ", "1 ", "111 ", "1,", "$", "USD ", "1.", "9", "( ", "10.00 USD ", "US ", "$1 ", "$$$1", "Rs. 1 ", "prices in ", "price "])
def test_a_long_hostile_file_is_read_quickly(piece):
    text = piece * (100_000 // len(piece))
    for place in (US, EU):
        start = time.monotonic()
        place.amounts(text, unclear=True)
        money.foreign(text, place)
        assert time.monotonic() - start < 5  # it took far longer when the time grew with the square


def test_every_american_case_reads_as_before():
    old = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)|(?<![\w.,/-])(\d[\d,]*\.\d\d)(?![\w/-]|[.,]\d)")
    for case in cases.all_cases():
        for document in case["documents"]:
            was = {Decimal((a or b).replace(",", "")) for a, b in old.findall(document["body"])}
            assert not money.foreign(document["body"], US)
            assert US.amounts(document["body"], unclear=True) == was, (case["id"], document["key"])


def test_a_price_list_in_another_currency_proves_nothing_even_when_quoted_without_it():
    shop, bill = shop_in(NZ, lines=[("widget", "10", "12.00")])
    said = "the agreed price of the widget is now 12.00 each"
    file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us", date="2026-01-02",
                    subject="Prices", body=f"All prices are in US dollars. From now {said}")
    answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, said)]}
    assert guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))[0]


def proves(place, said, body=None):
    """Whether the guard takes this quote as proof of a price of 12.00."""
    shop, bill = shop_in(place, lines=[("widget", "10", "12.00")])
    file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us", date="2026-01-02",
                    subject="Prices", body=body or said)
    answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, said)]}
    problems, claims = guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))
    return not problems and claims[0]["says"]


@pytest.mark.parametrize("top", [
    "All prices are in pounds.", "Prices are in British pounds.", "Prices in Swiss francs.", "Prices in yen.",
    "Currency: sgd", "All amounts in US $.", "All prices US dollars.", "Prices in AUD.", "Currency = CAD",
    "The other tray is US$9.00.", "Prices are in $US.", "Freight is $US40.00.", "Prices in US funds.", "All rates US.",
    "Prices are in Australian currency.", "Prices in Aust dollars.", "US price list, amounts below.",
    "Freight is $A40.",
    "Prices in A$.", "Prices in $A.", "All prices in us dollars.", "Prices in us$.", "all prices in aus dollars.",
    "ALL PRICES IN US FUNDS.", "US PRICES BELOW.", "ALL RATES US.",
    "Prices in A $.", "Prices in us $.", "Prices in Aus $.", "prices in $aud.", "Prices in $a.", "US LIST PRICE BELOW.",
    "PRICES IN US EX WORKS."])
def test_a_plain_price_is_no_proof_in_a_file_priced_in_another_currency(top):
    said = "the agreed price of the widget is now {}12.00 each"
    for place, sign in ((NZ, "$"), (US, "$"), (US, "")):
        if place is US and ("us" in top.lower().split() or "us" in top.lower() and "aus" not in top.lower() or not sign):
            continue
        assert not proves(place, said.format(sign), f"{top} From now {said.format(sign)}"), (place.code, sign)


@pytest.mark.parametrize("aside", [
    "Drawing in CAD.", "Send CAD files.", "Made of sterling silver.", "Our euro pallets.", "Please TRY it.",
    "PEN and widget.", "Prices are for euro pallets.", "Each weighs 20 pounds.", "PEN 12 is blue.", "ALL goods.",
    "10 ft ladder.", "Pipe is 6 ft long.", "12 AWG cable.", "TMT bars 12 mm.", "5 RM of paper.", "SVC charge applies.",
    "MDL 45.", "Our US office asked.", "It cost us 12.", "CONTACT US FOR PRICES.", "WE CAN HOLD THE PRICE.",
    "PAID BY TT.", "Prices are per CAN.", "4L CAN $15.00.", "Meet at 10 in Canada."])
def test_ordinary_words_do_not_block_an_agreement(aside):
    said = "the agreed price of the widget is now {}12.00 each"
    for place, sign in ((US, "$"), (NZ, "$"), (NZ, "NZ$"), (IN, "Rs. "), (IN, "₹")):
        if place is IN and "$" in aside:
            continue
        assert proves(place, said.format(sign), f"{aside} From now {said.format(sign)}"), (place.code, sign)


@pytest.mark.parametrize("place, said", [
    (NZ, "US price $12.00"), (NZ, "US: $12.00"), (NZ, "(US) $12.00"), (NZ, "US  $12.00"), (NZ, "AU price: $12.00"),
    (NZ, "Aust $12.00"), (NZ, "$12.00 (Aust.)"), (NZ, "$12.00 in US funds"), (NZ, "Samoan $12.00"), (NZ, "$US12.00"),
    (NZ, "$A12.00"), (IN, "Rs. 12.00 (Nepalese)"), (IN, "Rs. 12.00 Pakistani"), (IN, "Bhutan Rs 12.00"),
    (IN, "Rs 12.00 K"), (IN, "Rs 12.00 (in lakhs)"), (IN, "₹12.00 (in lakhs)"), (IN, "₹12.00 lakh")])
def test_a_price_beside_a_foreign_word_is_no_proof(place, said):
    assert not proves(place, f"The agreed price of the widget is now {said} each")


@pytest.mark.parametrize("top", ["Prices in Nepali currency.", "Amounts in Pak rupees.", "All figures in lakhs.", "Amounts in thousands."])
def test_an_indian_file_in_other_rupees_or_in_lakhs_proves_nothing(top):
    said = "the agreed price of the widget is now Rs. 12.00 each"
    assert not proves(IN, said, f"{top} From now {said}")


@pytest.mark.parametrize("place, said", [
    (NZ, "RRP $12.00"), (NZ, "SET $12.00"), (NZ, "CTN $12.00"), (NZ, "DOZ $12.00"), (NZ, "size M $12.00"),
    (NZ, "Grade A $12.00"), (NZ, "$NZ12.00"), (NZ, "$12.00 +GST"), (NZ, "$12.00 excl GST"), (NZ, "$12 ea"),
    (NZ, "$12.00/kg"), (NZ, "NZD12.00"), (IN, "₹.12.00"), (IN, "Rs.12/-"), (IN, "@12/-"), (IN, "INR 12.00"),
    (IN, "Rs 12.00 per pc"), (IN, "₹ 12.00 + GST 18%"), (IN, "Rupees 12"), (IN, "12 rupees"), (IN, "Rs.12.00 only")])
def test_ordinary_local_ways_to_write_a_price_are_proof(place, said):
    assert proves(place, f"The agreed price of the widget is now {said} each")


def test_a_later_tax_rate_or_weight_is_not_another_price():
    for later, fine in (("Widget GST is 18.00%.", True), ("Widget: 50.00 kg came.", True), ("Widget is 13.00.", False)):
        shop, bill = shop_in(IN, lines=[("widget", "10", "12.00")])
        said = "the agreed price of the widget is now ₹12.00 each"
        file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us", date="2026-01-02",
                        subject="Prices", body=said)
        shop.add("documents", vendor_id=shop.vendor, channel="internal_email", sender="us", date="2026-01-03",
                 subject="Widget", body=later)
        answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, said)]}
        problems = guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))[0]
        assert (not problems) is fine, later


@pytest.mark.parametrize("words, tax, later, fine", [
    ("each", "18", "", True), ("each plus GST", "18", "", True), ("each, not including GST", "18", "", True),
    ("each incl GST", "18", "", False), ("each, GST inclusive", "18", "", False), ("each inclusive of all taxes", "18", "", False),
    ("each incl GST", "0", "", True),  # and the bill adds none
    ("each incl GST invoice us monthly", "18", "", False),
    ("each", "18", "The widget price I gave you includes GST.", False)])
def test_a_price_with_gst_in_it_does_not_prove_that_price_plus_gst(words, tax, later, fine):
    for place in (IN, NZ):
        shop, bill = shop_in(place, lines=[("widget", "10", "12.00")], tax=tax)
        said = f"the agreed price of the widget is now {place.sign}12.00 {words}"
        file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us", date="2026-01-02",
                        subject="Prices", body=said)
        if later:
            shop.add("documents", vendor_id=shop.vendor, channel="internal_email", sender="us", date="2026-01-03",
                     subject="Widget", body=later)
        answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, said)]}
        problems = guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))[0]
        assert (not problems) is fine, (place.code, problems)
        assert fine or "is included" in problems[0]


@pytest.mark.parametrize("words, said", [
    ("including CGST and SGST", True), ("inclusive of IGST", True), ("incl.GST", True), ("incl-GST", True),
    ("includes the GST", True), ("inclusive of all applicable taxes", True), ("GST already included", True),
    ("GST has been included", True), ("incl. 18% GST", True),
    ("incl GST\nInvoice total 5", True), ("incl GST, invoice attached", True),
    ("incl GST invoice us monthly", True), ("incl GST No. 1 grade", True), ("inclusive GST invoice", True),
    ("Rate incl. GST  No. of boxes", True), ("incl. GST Number 1 grade", True), ("Total inc GST Invoice 7", True),
    ("prices include GST, include the GST number", True), ("prices include GST no extra charge", True),
    # Skipping "Tax Invoice" headings or "include the GST number" made code miss these, twice. A false alarm is safer.
    ("All prices include GST\nInvoices are due in 30 days", True), ("Our rates include GST invoice us monthly", True),
    ("Inc GST no extra charges", True), ("TOTAL INC TAX  INVOICE A-1", True),
    ("including GSTIN", False), ("excluding CGST", False), ("not including IGST", False), ("GST not included", False),
    ("GST has not been included", False), ("freight included. GST extra", False)])
def test_the_ways_people_write_that_gst_is_in_a_price(words, said):
    assert money.taxed(f"$12.00 each, {words}") is said


@pytest.mark.parametrize("place", [IN, NZ, country.COUNTRIES["US"]])
@pytest.mark.parametrize("tax", ["18", "0"])
def test_when_a_bill_adds_gst_the_person_confirms_that_the_agreed_price_is_without_it(place, tax):
    """Code cannot know every way to write it, so the tick itself asks."""
    for words in ("each", "each, CGST + SGST included", "each with GST"):
        shop, bill = shop_in(place, lines=[("widget", "10", "12.00")], tax=tax)
        said = f"the agreed price of the widget is now {place.sign}12.00 {words}"
        file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us", date="2026-01-02",
                        subject="Prices", body=said)
        answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, said)]}
        problems, claims = guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))
        asks = place.code != "US" and tax != "0"
        assert problems or (f"before {place.tax}, which this bill adds on top" in claims[0]["says"]) is asks


def test_our_older_terms_that_say_prices_include_gst_send_the_price_to_a_person():
    shop, bill = shop_in(IN, lines=[("widget", "10", "12.00")], tax="18")
    shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us", date="2025-12-01", subject="Terms",
             body="All prices include GST.")
    said = "the agreed price of the widget is now \u20b912.00 each"
    file = shop.add("documents", vendor_id=shop.vendor, channel="internal_email", sender="us", date="2026-01-02",
                    subject="Widget", body=said)
    answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, said)]}
    assert "is included" in "".join(guard.review(shop.conn, bill, answer, evidence.files(shop.conn, bill))[0])


def test_outside_the_us_a_bare_number_proves_nothing_and_the_person_sees_how_it_was_written():
    said = "the agreed price of the widget is now {} each"
    for place, bare, marked in ((NZ, "12.00", "NZ$12.00"), (IN, "12.00", "Rs. 12.00"), (EU, "12,00", "12,00 €")):
        assert not proves(place, said.format(bare))
        assert "written as" not in proves(place, said.format(marked)) or place is IN
    for place, marked in ((NZ, "$12.00"), (IN, "Rs. 12.00")):  # other countries use these marks too
        assert f"{marked}”" in proves(place, said.format(marked)).partition("written as")[2]
    assert proves(US, said.format("12.00"))  # the published scores rest on this


def test_the_examples_name_no_other_currency():
    for place in (IN, NZ, EU):
        for subject, body in books(place).execute("SELECT subject, body FROM documents"):
            assert not money.foreign(f"{subject}\n{body}", place), (place.code, subject)


def test_a_foreign_price_never_proves_a_local_one():
    shop, bill = shop_in(NZ, lines=[("widget", "10", "12.00")])
    for said, fine in (("US$12.00", False), ("NZ$12.00", True)):
        text = f"The agreed price of the widget is now {said} each"
        file = shop.add("documents", vendor_id=shop.vendor, channel="contract", sender="us",
                        date="2026-01-02", subject="Prices", body=text)
        answer = {"action": "approve", "missing": None, "order": None, "accepted": [], "quotes": [(file, text)]}
        files = {file: evidence.files(shop.conn, bill)[file]}
        assert (guard.review(shop.conn, bill, answer, files)[0] == []) is fine


def test_a_bill_in_another_currency_always_needs_two_people():
    shop, bill = shop_in(IN, currency="USD")
    shop.conn.commit()
    decide(shop.conn, bill, "approve", "bo", "ok", rules.check(shop.conn, bill))
    assert shop.conn.execute("SELECT decision FROM decisions").fetchone()[0] == "escalate"


@pytest.mark.parametrize("place, text, value", [
    (EU, "18,40 €", "18.40"), (IN, "500 INR", "500"), (US, "5 USD", "5"), (US, "$5$", None), (US, "5 €", None),
    (NZ, "US$5", None), (EU, "€", None)])
def test_a_typed_number_may_have_its_sign_behind_it(place, text, value):
    assert place.number(text) == value
