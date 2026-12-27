"""What differs between countries: currency, tax, limits, and how numbers are written.

One set of books is for one country, so currencies never mix. The tax caps and limits are working
values, like every number in docs/POLICY.md.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from desk import money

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
        text = re.sub(rf"^(?:{self.signs})\s?|(?<=\d)\s?(?:{self.signs})$", "", text.strip(), count=1,
                      flags=re.IGNORECASE)
        if not re.fullmatch(self.typed, text, re.ASCII):
            return None
        return money.plain(text) if self.code == "EU" else text.replace(",", "")

    def amounts(self, text, unclear=False):
        """The amounts in a text that can prove a price here. With `unclear` also every other one, with
        foreign ones as text: they prove nothing, but a later file with one may change an agreement."""
        return {written if value is None else value for kind, value, written in money.read(text, self)
                if unclear or kind in ("sure", "own") or kind == "bare" and self.code == "US"}

    def show(self, value):
        """The amount as people there write it: two decimals, or more if it really has them."""
        value = Decimal(value)
        text = f"{value:,.{max(2, -value.normalize().as_tuple().exponent)}f}"
        if self.code == "IN" and value >= 100_000:  # 12,34,567.00
            whole, _, rest = text.replace(",", "").partition(".")
            text = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", whole[:-3]) + f",{whole[-3:]}.{rest}"
        return self.sign + text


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


# What only a bill from there has. Rs also fits Pakistan and others, but those have no books here.
MARKS = {"IN": r"₹|\b(?:GSTIN|CGST|SGST|IGST|INR)\b|\bRs\.? ?\d", "NZ": r"NZ ?\$|\bNZD\b"}


def belongs(text, place):
    """The other country whose books this bill is for, or None. A bill with our own currency on it is ours."""
    if any(kind in ("sure", "own") for kind, _, _ in money.read(text, place)):
        return None
    return next((COUNTRIES[code] for code, marks in MARKS.items() if code != place.code and re.search(marks, text)), None)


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
    whose = {"NZ": "New Zealand", "IN": "Indian"}.get(country.code, "")
    dollars = f"{whose} {country.unit}".strip()
    for old, new in (("US dollars", dollars), ("US DOLLARS", dollars.upper()), ("$", country.sign), ("dollar", country.unit[:-1])):
        conn.execute("UPDATE documents SET body = replace(body, ?, ?), subject = replace(subject, ?, ?)",
                     (old, new, old, new))
    choose(conn, country.code)
