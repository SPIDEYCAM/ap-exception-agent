"""Finds the amounts in a text, and says how sure it is that each is in the currency of these books.

A price is proof only when our own mark touches it, so a spelling we have never seen proves nothing.
Only American books also accept a bare 12.00, since the published scores rest on that.
"""

import re
from dataclasses import dataclass
from decimal import Decimal


def _words(text):
    return frozenset(text.split())


SIGNS = "$€£¥₹₽₩₺₫₱₪฿₴₦"
ISO = _words("""AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLP CNH CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ
GYD HKD HNL HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD
MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG
QAR RMB RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD
TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWL""")
WORDY = _words("ALL BAM BOB CAD COP CUP GEL LAK MAD MOP NAD PEN PHP RON SAR SOS TOP TRY")
# Units of money that are hardly ever another word beside a number.
UNITS = _words("""DOLLAR DOLLARS RUPEE RUPEES EURO EUROS YEN YUAN RENMINBI FRANC FRANCS PESO PESOS STERLING QUID
DIRHAM DIRHAMS RIYAL RIYALS RIAL RIALS DINAR DINARS KRONER KRONOR KRONA KRONE KORUNA ZLOTY ZLOTYS FORINT FORINTS
LIRA BAHT RINGGIT RUPIAH RAND TAKA RUBLE RUBLES ROUBLE ROUBLES SHEKEL SHEKELS NAIRA SHILLING SHILLINGS DONG
RS NRS SLRS FR SFR RM DHS DH KR ZŁ KČ FT TK""")
# Whose dollars or rupees. Short ones count only in capitals, as "it cost us $12" is not American.
PLACES = _words("""US USA AMERICAN NZ ZEALAND KIWI AU AUS AUSTRALIAN AUSTRALIA AUSSIE CA CDN CAN CANADIAN CANADA SG
SINGAPORE SINGAPOREAN HK KONG TW NT TAIWAN TAIWANESE FJ FIJI FIJIAN JAMAICAN BAHAMIAN BARBADIAN BDS BZ BELIZE TT
TRINIDAD EC CARIBBEAN GUYANESE LIBERIAN NAMIBIAN BRUNEI CAYMAN BERMUDIAN BERMUDA MX MEXICAN
INDIAN PAKISTANI PAKISTAN LANKAN LANKA NEPALESE NEPALI NEPAL MAURITIAN MAURITIUS SEYCHELLES""")
PLAIN = _words("""AT FOR NET PER NOW IS TO OF ALL THE BE AND BY WAS GST VAT TAX INC EX EXW FOB CIF DAP DDP PO NO IN ON
OR DUE EA QTY REF KG PCS SKU NEW OLD ARE ITS TIN BOX""")


@dataclass(frozen=True)
class Own:
    sign: str
    sure: frozenset  # these can only mean our currency
    plain: frozenset  # these may also mean someone else's


OWN = {
    "USD": Own("$", frozenset({"USD", "US", "USA", "AMERICAN"}), frozenset({"DOLLAR", "DOLLARS"})),
    "NZD": Own("$", frozenset({"NZD", "NZ", "ZEALAND", "KIWI"}), frozenset({"DOLLAR", "DOLLARS"})),
    "INR": Own("₹", frozenset({"INR", "INDIAN"}), frozenset({"RS", "RUPEE", "RUPEES"})),
    "EUR": Own("€", frozenset({"EUR", "EURO", "EUROS"}), frozenset()),
}

LETTERS = r"[^\W\d_]"
# Read backwards from the number, so that a long file stays quick.
LEFT = re.compile(rf"[\s()\[\]:]{{0,3}}(?P<sign>[{SIGNS}])?(?P<gap>[\s-]?)(?P<word>\.?{LETTERS}(?:{LETTERS}|\.){{0,13}})?"
                  rf"(?:[\s-](?P<word2>{LETTERS}{{1,14}}))?")
RIGHT = re.compile(rf"(?P<gap>[ \u00a0\u202f-]?[(\[]?)(?P<one>{LETTERS}(?:{LETTERS}|\.(?={LETTERS})){{0,13}}\.?)?"
                   rf"(?: ?(?P<sign>[{SIGNS}])(?!\s?\d))?"
                   rf"(?:[ \u00a0-](?P<two>{LETTERS}{{1,14}})(?:[ \u00a0-](?P<three>{LETTERS}{{1,14}}))?)?")
SCALE = re.compile(r"[\s-]?(?i:thousand|million|billion|lakhs?|lacs?|crores?|cr|mn|bn)\b|[kKmM]\b|\s?L\b")
THOUSANDS = re.compile(r"[ \u00a0\u202f]\d{3}(?!\d)")  # 1 234.50, where it is not how we write it
SPLIT = re.compile(rf"\d[\u00a0\u202f]$|[{SIGNS}]\s?\d{{1,3}} $")


def _tidy(word):
    return (word or "").replace(".", "").upper()


def _capitals(word):
    return word.replace(".", "").isupper()


def _whose(word, own, glued=False):
    """'sure' if this word makes money ours, 'foreign' if someone else's, else None."""
    name = _tidy(word)
    if not name or len(name) <= 3 and not glued and not _capitals(word):
        return None  # "it cost us $12", "you can $5"
    if name in own.sure:
        return "sure"
    return "foreign" if name in PLACES else None


def _code(word, own):
    """The same for a word that is a currency itself."""
    name = _tidy(word)
    if name in own.sure and name in ISO | UNITS:
        return "sure"
    if name in own.plain:
        return "own"
    return "foreign" if name in UNITS or name in ISO and (name not in WORDY or _capitals(word)) else None


def _left(found, own):
    """What the words and sign before a number say. Everything in `found` is still backwards."""
    sign, word, before = found["sign"], (found["word"] or "")[::-1], (found["word2"] or "")[::-1]
    if not sign:
        said = _code(word, own)
        return "foreign" if said == "own" and _whose(before, own) == "foreign" else said
    if sign != own.sign:
        return "foreign"
    glued = not found["gap"]
    if sign != "$":
        return "foreign" if _code(word, own) == "foreign" and _tidy(word) in ISO else "sure"
    said = _whose(word, own, glued) or _code(word, own)
    if said in ("sure", "foreign"):
        return said
    short = 0 < len(_tidy(word)) <= 3 and (glued or _capitals(word)) and _tidy(word) not in PLAIN
    return "foreign" if short else "own"


def _right(found, own):
    """What the sign and words after a number say, and which of them says it."""
    one, two, three, sign = (found[x] or "" for x in ("one", "two", "three", "sign"))
    if sign:
        if sign != own.sign:
            return "foreign", "sign"
        if one:
            return "sure" if _tidy(one) in own.sure else "foreign", "sign"
        return _whose(two, own) or ("own" if sign == "$" else "sure"), "sign"
    if said := own.sign == "$" and _whose(one, own) or _code(one, own):
        return said, "one"
    for whose, unit, name in ((one, two, "two"), (two, three, "three")):  # Swiss francs, in US dollars
        if whose and _tidy(unit) in UNITS and len(unit) > 3:
            if _tidy(whose) in own.sure and _tidy(unit) in own.plain:
                return "sure", name
            if whose[0].isupper() or _tidy(whose) in PLACES:
                return "foreign", name
    return None, None


def read(text, place):
    """Every amount as (kind, value, as written).

    Kinds: sure (NZ$12 in New Zealand), own ($12 there), bare (12.00), and with no value foreign, and
    unclear, such as 2 lakh.
    """
    own = OWN[place.currency]
    comma = place.code == "EU"
    for m in re.finditer(rf"(?<!\d)(?<!\d[.,])(?:{place.written})", text):
        number, start, end = m[0], m.start(), m.end()
        left, right = text[max(0, start - 40):start], text[end:end + 60]
        decimals = re.search(r"[.,]\d\d$" if comma else r"\.\d\d$", number)
        back = LEFT.match(left[::-1])
        before = None if left[-1:].isdigit() else _left(back, own)
        if before == "foreign" and not decimals and not back["sign"] and _tidy((back["word"] or "")[::-1]) in WORDY:
            before = None  # "PEN 12" is an item
        if before and not back["sign"] and "\n" in left[-4:]:
            before = None  # a heading above it: "Prices (US dollars)", then "3.1 Jar label"
        follows = RIGHT.match(right)
        after, by = (None, None) if number.endswith(",") else _right(follows, own)
        if after and not decimals and (re.match(r"\s?\d", right[follows.end(by):]) or "(" in follows["gap"]):
            after = None  # "12 EUR 13,50" and "in 2026 (US dollars": it belongs to other numbers
        marks = {before, after} - {None, "", False}
        if not marks and (not decimals or left[-1:].isalnum() or left[-1:] in tuple("_.,/-")
                          or re.match(r"[\w/-]|[.,]\d", right)):
            continue  # a count, a date or a code
        written = (re.search(r"(?:\S{1,12} )?\S{0,12}$", left)[0] + number + right[:follows.end(by) if after else 0]).strip()
        code = not marks and any(re.fullmatch(r"[A-Z]{3}", w) and w not in PLAIN for w in
                                 [follows["one"] or "", (left.split() or [""])[-1]])
        if "foreign" in marks or not marks and _tidy(follows["one"]) in ("POUND", "POUNDS"):
            yield "foreign", None, written
        elif (code or SCALE.match(right) or " " in number or len(number) > 30
              or before and THOUSANDS.match(right) or SPLIT.search(left)):
            yield "unclear", None, written
        else:
            digits = re.sub(r"\s", "", number)
            value = Decimal(plain(digits) if comma else digits.replace(",", ""))
            yield "sure" if "sure" in marks else "own" if marks else "bare", value, written


# "Prices are in yen", "Currency: sgd"
ABOUT = re.compile(rf"\b(?:prices?|amounts?|currency|rates?|totals?|figures|values?|sums?|quoted|invoiced|billed|charged"
                   rf"|payable|paid|pay)\b(?:[^.\n\d]{{0,30}}?\bin\b|\s(?:is|are)\b|\s?:|\s?=)\s{{0,3}}"
                   rf"(?P<what>(?:{LETTERS}+[ -]?){{1,3}}[{SIGNS}]?)", re.IGNORECASE)
NAMED = re.compile(rf"\b(?P<whose>{LETTERS}+(?:\.{LETTERS}\.?)?)[ -]?(?P<unit>[$]|(?i:dollars?|rupees?)\b)")


def foreign(text, place):
    """Whether a text prices anything in another currency, so that its plain $12 may not be ours."""
    own = OWN[place.currency]
    if any(kind == "foreign" for kind, _, _ in read(text, place)):
        return True
    if any(word not in own.sure and word not in WORDY for word in re.findall(r"\b[A-Z]{3}\b", text) if word in ISO):
        return True
    for m in NAMED.finditer(text):
        if _whose(m["whose"], own) == "foreign" or m["unit"] == "$" and _whose(m["whose"], own, True) == "foreign":
            return True
    for m in ABOUT.finditer(text):
        words = m["what"].replace("-", " ").split()
        for n, word in enumerate(words):
            name, after = _tidy(word), _tidy(words[n + 1]) if n + 1 < len(words) else ""
            if name == "EURO" and after not in ("", "PER", "EACH", "AND", "ONLY", "BEFORE", "EXCLUDING"):
                continue  # euro pallets
            if name == "STERLING" and after == "SILVER":
                continue
            if name in ("POUNDS", "GBP") or _code(word, own) == "foreign":
                return True
    return False


def plain(text):
    """1.234,50 and 1,234.50 both mean 1234.50. The last sign is the decimal one, except before
    three digits, where it groups thousands: 1.234 is 1234, but 0.125 is not."""
    last = max(text.rfind(","), text.rfind("."))
    if last < 0:
        return text
    whole, rest = re.sub("[.,]", "", text[:last]), text[last + 1:]
    groups = len(rest) == 3 and whole.strip("0") and len({c for c in text if c in ",."}) == 1
    return whole + rest if groups else f"{whole or 0}.{rest}"
