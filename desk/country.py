"""What differs between countries: currency, tax, limits, and how numbers are written.

One set of books is for one country, so currencies never mix. The tax caps and limits are working
values, like every number in docs/POLICY.md.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

US_MONEY = r"\$\s?(\d[\d,]*(?:\.\d+)?)|(?<![\w.,/-])(\d[\d,]*\.\d\d)(?![\w/-]|[.,]\d)"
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
    signs: str = r"\$"  # what may stand before a typed amount
    typed: str = COMMAS
    money: str = US_MONEY  # an amount inside a text

    def number(self, text):
        """The digits of a typed number, or None if it is unclear."""
        text = re.sub(rf"^(?:{self.signs})\s?", "", text.strip())
        if not re.fullmatch(self.typed, text, re.ASCII):
            return None
        return _plain(text) if self.code == "EU" else text.replace(",", "")

    def amounts(self, text):
        """Every amount of money written in a text."""
        found = (next(filter(None, groups)) for groups in re.findall(self.money, text))
        return {Decimal(_plain(n) if self.code == "EU" else n.replace(",", "")) for n in found}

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


_EU = r"\d+(?:[.,]\d+)*"
COUNTRIES = {c.code: c for c in (
    # The highest combined US sales tax is far below 15%.
    Country("US", "United States", "USD", "$", "dollars", "Sales tax", Decimal("0.15"),
            Decimal(5000), Decimal(10), Decimal("0.01")),
    # Hungary has the highest standard rate, 27% (europa.eu, checked 2026-12-27).
    Country("EU", "Europe (euro)", "EUR", "€", "euros", "VAT", Decimal("0.28"),
            Decimal(5000), Decimal(10), Decimal("0.01"), "€|EUR",
            # Unclear, so refused: one sign before three digits, as in 1.234
            r"(?!0*[1-9]\d*[.,]\d{3}$)(?:\d+(?:[.,]\d+)?|[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?)",
            rf"(?:€|\bEUR)\s?({_EU})|(?<![\w.,/-])({_EU})\s?(?:€|EUR\b)"
            r"|(?<![\w.,/-])(\d+(?:[.,]\d{3})*[.,]\d\d)(?![\w/-]|[.,]\d)"),
    # The top slab is 40%. Totals are often rounded to a whole rupee.
    Country("IN", "India", "INR", "₹", "rupees", "GST", Decimal("0.41"),
            Decimal(400_000), Decimal(800), Decimal("0.50"), r"₹|Rs\.?|INR",
            r"(\d+|[1-9]\d{0,2}(,\d{3})+|[1-9]\d?(,\d\d)*,\d{3})(\.\d+)?|\.\d+",
            US_MONEY.replace(r"\$\s?", r"(?:₹|\bRs\.?|\bINR)\s?")),
    # GST is 15% (ird.govt.nz), and rounding each line can take it a cent above.
    Country("NZ", "New Zealand", "NZD", "NZ$", "dollars", "GST", Decimal("0.16"),
            Decimal(8000), Decimal(15), Decimal("0.01"), r"(?:NZ)?\$"),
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
