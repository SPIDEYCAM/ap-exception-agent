"""What differs between countries: currency, tax, limits, and how numbers are written.

One set of books is for one country, so currencies never mix. The tax caps and limits are working
values, like every number in docs/POLICY.md.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

# Marks that say which currency an amount is in, longest first.
BEFORE = r"(?:US|NZ|AU|CA|HK|A|C|S)?\$|[€£¥₹]|\b(?i:USD|NZD|AUD|CAD|EUR|GBP|INR|CHF|JPY|Rs\.?)"
AFTER = (r"[€£¥₹$](?!\s?\d)|(?i:USD|NZD|AUD|CAD|EUR|GBP|INR|CHF|JPY|euros?|rupees?|dollars?|pounds?)\b")
SCALE = r"[kKmM]\b|\s?(?i:thousand|million|lakhs?|lacs?|crores?)\b"  # ₹2 lakh is not 2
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
        for m in re.finditer(rf"(?:(?P<before>{BEFORE})\s?(?P<a>{self.written})|(?<![\w.,/-])(?P<b>{self.written})"
                             rf"(?P<after>\s?(?:{AFTER}))?)(?P<scale>{SCALE})?", text):
            mark, number = (m["before"] or m["after"] or "").strip(), m["a"] or m["b"]
            if not mark and (not re.search(r"[.,]\d\d$" if self.code == "EU" else r"\.\d\d$", number)
                             or re.match(r"[\w/-]|[.,]\d", text[m.end("b"):])):
                continue  # a count, a date or a code
            if mark and (m["scale"] or not re.fullmatch(self.signs, mark, re.IGNORECASE)) or " " in number:
                if unclear:
                    found.add(m[0].strip())
            else:
                number = re.sub(r"\s", "", number)
                found.add(Decimal(_plain(number) if self.code == "EU" else number.replace(",", "")))
        return found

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
            Decimal(5000), Decimal(10), Decimal("0.01"), r"(?:US)?\$|USD|dollars?"),
    # Hungary has the highest standard rate, 27% (europa.eu, checked 2026-12-27).
    Country("EU", "Europe (euro)", "EUR", "€", "euros", "VAT", Decimal("0.28"),
            Decimal(5000), Decimal(10), Decimal("0.01"), "€|EUR|euros?",
            # Unclear, so refused: one sign before three digits, as in 1.234
            r"(?!0*[1-9]\d*[.,]\d{3}$)(?:\d+(?:[.,]\d+)?|[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?)",
            # Spaces can group thousands, as in 1 212,50. A plain space is unclear, since "12 500,00"
            # may be 12 of something at 500,00.
            r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:,\d+)?(?!\d)|\d+(?:[.,]\d+)*"),
    # The top slab is 40%. Totals are often rounded to a whole rupee.
    Country("IN", "India", "INR", "₹", "rupees", "GST", Decimal("0.41"),
            Decimal(400_000), Decimal(800), Decimal("0.50"), r"₹|Rs\.?|INR|rupees?",
            r"(\d+|[1-9]\d{0,2}(,\d{3})+|[1-9]\d?(,\d\d)*,\d{3})(\.\d+)?|\.\d+"),
    # GST is 15% (ird.govt.nz), and rounding each line can take it a cent above.
    Country("NZ", "New Zealand", "NZD", "NZ$", "dollars", "GST", Decimal("0.16"),
            Decimal(8000), Decimal(15), Decimal("0.01"), r"(?:NZ)?\$|NZD|dollars?"),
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
