from matcher import investigate

POS = {"PO1": {"vendor": "Acme", "lines": {"A": {"unit_price": "10.00"}}}}
REC = {"PO1": {"A": 5}}


def invoice(**kw):
    base = {"vendor": "Acme", "number": "INV-1", "po": "PO1",
            "lines": [{"sku": "A", "qty": 5, "unit_price": "10.00"}], "total": "50.00"}
    return {**base, **kw}


def codes(inv, seen=()):
    return [e["code"] for e in investigate(inv, POS, REC, seen)]


def line(sku="A", qty=5, price="10.00"):
    return {"sku": sku, "qty": qty, "unit_price": price}


def test_clean():
    assert codes(invoice()) == []


def test_duplicate_ignores_case():
    assert codes(invoice(), [("Acme", "inv-1")]) == ["DUPLICATE"]


def test_missing_po():
    assert codes(invoice(po="X")) == ["NO_PO"]


def test_vendor():
    assert codes(invoice(vendor="Other")) == ["VENDOR_MISMATCH"]


def test_price_over_tolerance():
    assert codes(invoice(lines=[line(price="10.50")], total="52.50")) == ["PRICE"]


def test_price_within_tolerance():
    assert codes(invoice(lines=[line(price="10.20")], total="51.00")) == []


def test_split_lines_cannot_hide_over_billing():
    assert codes(invoice(lines=[line(qty=3), line(qty=3)], total="60.00")) == ["QUANTITY"]


def test_not_ordered():
    assert codes(invoice(lines=[line(sku="B")])) == ["NOT_ORDERED"]


def test_total():
    assert codes(invoice(total="55.00")) == ["TOTAL"]
