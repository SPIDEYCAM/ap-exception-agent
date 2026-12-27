"""What differs between countries: currency, tax, limits, and how numbers are written.

One set of books is for one country, so currencies never mix. The tax caps and limits are working
values, like every number in docs/POLICY.md.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

# What says which currency an amount is in.
PEOPLE = (r"(?:US|U\.S\.|American|NZ|New Zealand|Australian|Canadian|Singapore|Hong Kong|Fijian|Taiwan"
          r"|Pakistani|Sri Lankan|Nepalese|Nepali|Mauritian|Indian)\s")
MARK = (r"(?:(?<![A-Za-z])[A-Za-z]{1,3})?\$|[€£¥₹₽₩₺₫₱₪฿₴₦]"
        r"|(?<![A-Za-z])(?:(?i:USD|NZD|AUD|CAD|EUR|GBP|INR|CHF|JPY|SFr\.?|Rs\.?|zł|kr)"
        r"|SGD|HKD|FJD|CNY|RMB|KRW|TWD|THB|MYR|IDR|PHP|VND|PKR|LKR|BDT|NPR|AED|SAR|QAR|KWD|ILS|TRY|ZAR|NGN|KES"
        r"|EGP|MXN|BRL|ARS|CLP|COP|PEN|SEK|NOK|DKK|ISK|PLN|CZK|HUF|RON|BGN|RUB|UAH"
        rf"|(?i:(?:{PEOPLE})?(?:dollars?|rupees?)|euros?|sterling))(?![A-Za-z])")
GAP = r"[\s()\[\]:]{0,3}"
MARKS_BEFORE = re.compile(rf"(?:(?:{MARK}){GAP})+$")
MARKS_AFTER = re.compile(rf"(?:[ \u00a0\u202f]?(?:{MARK}|[(\[](?:{MARK})[)\]]))+")  # on the same line
MARK = re.compile(MARK)
# Capitals next to a price may be a currency we do not list. Pounds may be a weight.
CODE = r"(?!(?:NET|PER|FOB|EXW|CIF|DAP|DDP|GST|VAT|TAX|AND|FOR|THE)\b)[A-Z]{3}"
CODE_BEFORE, CODE_AFTER = re.compile(rf"\b{CODE} ?$"), re.compile(rf" ?(?:{CODE}|(?i:pounds?))\b")
SCALE = re.compile(r"[\s-]?(?i:thousand|million|billion|lakhs?|lacs?|crores?|cr|mn|bn)\b|[kKmM]\b|\s?L\b")
SPLIT = re.compile(r"\d[\u00a0\u202f]$|[$€₹]\s?\d{1,3} $")
TOUCHES_BEFORE = re.compile(r"[^\s()\[\]:\d,/-][\s()\[\]:]{0,3}$")
TOUCHES_AFTER = re.compile(r"[\s()\[\]:]{0,3}[^\s()\[\]:\d,./-]")
THOUSANDS = re.compile(r"[ \u00a0\u202f]\d{3}(?!\d)")  # 1 234.50, where it is not how we write it
COMMAS = r"(\d+|[1-9]\d{0,2}(,\d{3})+)(\.\d+)?|\.\d+"  # 1,234.50


@dataclass(frozen=True)
class Country:
    code: str
    name: str
    currency: str
    sign: str
    unit: str  # what people call the currency
    tax: str  # what the tax is called on an invoice
    tax_cap: Decimal  # P18, of subtotal and shipping
    second: Decimal  # P17
    slack: Decimal  # P10, the largest price difference to ignore
    rounding: Decimal  # P4, how far a total may be rounded
    signs: str  # the marks of this currency
    typed: str = COMMAS
    written: str = r"\d[\d,]*(?:\.\d+)?"  # a number inside a text

    def number(self, text):
        """The digits of a typed number, or None if it is unclear."""
        text = re.sub(rf"^(?:{self.signs})\s?", "", text.strip(), flags=re.IGNORECASE)
        if not re.fullmatch(self.typed, text, re.ASCII):
            return None
        return _plain(text) if self.code == "EU" else text.replace(",", "")

    def amounts(self, text, unclear=False):
        """Every amount of this currency written in a text.

        With `unclear` also those in another currency, or that could mean two things, as text. They
        prove nothing, but a later file with one may still change an agreement.
        """
        found = set()
        for m in re.finditer(rf"(?<!\d)(?<!\d[.,])(?:{self.written})", text):
            number, left, right = m[0], text[max(0, m.start() - 40):m.start()], text[m.end():m.end() + 40]
            # Most numbers touch no mark. Seeing that first keeps a long file quick.
            before = MARKS_BEFORE.search(left) if TOUCHES_BEFORE.search(left) else None
            after = MARKS_AFTER.match(right) if TOUCHES_AFTER.match(right) else None
            decimals = re.search(r"[.,]\d\d$" if self.code == "EU" else r"\.\d\d$", number)
            if number.endswith(",") or after and re.match(r"\s?\d", right[after.end():]) and not decimals:
                after = None  # it belongs to the next words: "12 EUR 13,50", "trays of 24, US dollars"
            near = (before[0] if before else "") + " " + (after[0] if after else "")
            strange = self.foreign(near)
            marked = strange or after or before and re.search(rf"(?:{self.signs})\s?$", left, re.IGNORECASE)
            if not marked and (not decimals or left[-1:].isalnum() or left[-1:] in tuple("_.,/-")
                               or re.match(r"[\w/-]|[.,]\d", right)):
                continue  # a count, a date or a code
            rest = right[after.end():] if after else right
            if (strange or SCALE.match(rest) or " " in number or len(number) > 30
                    or decimals and (CODE_BEFORE.search(left) and not before or CODE_AFTER.match(rest))
                    or before and THOUSANDS.match(right) or SPLIT.search(left)):
                if unclear:
                    found.add(" ".join(f"{near} {number}".split()))
            else:
                number = re.sub(r"\s", "", number)
                found.add(Decimal(_plain(number) if self.code == "EU" else number.replace(",", "")))
        return found

    def foreign(self, text):
        """Whether the text names another currency."""
        return any(not re.fullmatch(self.signs, m[0], re.IGNORECASE) for m in MARK.finditer(text))

    def show(self, value):
        """The amount as people there write it: two decimals, or more if it really has them."""
        value = Decimal(value)
        text = f"{value:,.{max(2, -value.normalize().as_tuple().exponent)}f}"
        if self.code == "IN" and value >= 100_000:  # 12,34,567.00
            whole, _, rest = text.replace(",", "").partition(".")
            text = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", whole[:-3]) + f",{whole[-3:]}.{rest}"
        return self.sign + text


def _plain(text):
    """1.234,50 and 1,234.50 both mean 1234.50. The last sign is the decimal one, except before
    three digits, where it groups thousands: 1.234 is 1234, but 0.125 is not."""
    last = max(text.rfind(","), text.rfind("."))
    if last < 0:
        return text
    whole, rest = re.sub("[.,]", "", text[:last]), text[last + 1:]
    groups = len(rest) == 3 and whole.strip("0") and len({c for c in text if c in ",."}) == 1
    return whole + rest if groups else f"{whole or 0}.{rest}"


COUNTRIES = {c.code: c for c in (
    # The highest combined US sales tax is far below 15%.
    Country("US", "United States", "USD", "$", "dollars", "Sales tax", Decimal("0.15"),
            Decimal(5000), Decimal(10), Decimal("0.01"), r"(?:USD?)?\$|USD|(?:(?:US|U\.S\.|American)\s)?dollars?"),
    # Hungary has the highest standard rate, 27% (europa.eu, checked 2026-12-27).
    Country("EU", "Europe (euro)", "EUR", "€", "euros", "VAT", Decimal("0.28"),
            Decimal(5000), Decimal(10), Decimal("0.01"), "€|EUR|euros?",
            # Unclear, so refused: one sign before three digits, as in 1.234
            r"(?!0*[1-9]\d*[.,]\d{3}$)(?:\d+(?:[.,]\d+)?|[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?)",
            # Spaces can group thousands, as in 1 212,50. A plain space is unclear, since "12 500,00"
            # may be 12 of something at 500,00.
            r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?(?![.,]?\d)|\d+(?:[.,]\d+)*"),
    # The top slab is 40%. Totals are often rounded to a whole rupee.
    Country("IN", "India", "INR", "₹", "rupees", "GST", Decimal("0.41"),
            Decimal(400_000), Decimal(800), Decimal("0.50"), r"₹|Rs\.?|INR|(?:Indian\s)?rupees?",
            r"(\d+|[1-9]\d{0,2}(,\d{3})+|[1-9]\d?(,\d\d)*,\d{3})(\.\d+)?|\.\d+"),
    # GST is 15% (ird.govt.nz), and rounding each line can take it a cent above.
    Country("NZ", "New Zealand", "NZD", "NZ$", "dollars", "GST", Decimal("0.16"),
            Decimal(8000), Decimal(15), Decimal("0.01"), r"(?:NZD?)?\$|NZD|(?:(?:NZ|New Zealand)\s)?dollars?"),
)}


def of(conn):
    """The country of these books. Books from before there was a choice are American."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'country'").fetchone()
    return COUNTRIES[row[0] if row else "US"]


def choose(conn, code):
    """Set the country. The caller commits."""
    if code not in COUNTRIES:
        raise ValueError("Choose a country from the list.")
    conn.execute("INSERT INTO settings VALUES ('country', ?) "
                 "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (code,))


def localise(conn, country):
    """Turn new books full of American examples into this country's. The numbers stay the same."""
    conn.execute("UPDATE invoices SET currency = ? WHERE currency = 'USD'", (country.currency,))
    for old, new in (("$", country.sign), ("dollar", country.unit[:-1])):
        conn.execute("UPDATE documents SET body = replace(body, ?, ?), subject = replace(subject, ?, ?)",
                     (old, new, old, new))
    choose(conn, country.code)
