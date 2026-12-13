import pytest

from frontdesk.common.money import allowed_amounts, format_inr, parse_amounts, unsupported_amounts


def values(text):
    return [a.value for a in parse_amounts(text)]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("85 lakh", [8_500_000]),
        ("₹85 lakhs", [8_500_000]),
        ("Rs. 85 lac", [8_500_000]),
        ("1.2 cr", [12_000_000]),
        ("₹2.325 crore", [23_250_000]),
        ("2,32,00,000", [23_200_000]),
        ("₹23200000", [23_200_000]),
        ("85L", [8_500_000]),
        ("₹85 लाख", [8_500_000]),
        ("८५ लाख", [8_500_000]),
        ("ek 2 karod", [20_000_000]),
        ("budget 1.5-2 crore", [15_000_000, 20_000_000]),
        ("80 lakh se 1 crore", [8_000_000, 10_000_000]),
        ("₹45,000 per month", [45_000]),
    ],
)
def test_parses_indian_money_formats(text, expected):
    assert values(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "3 BHK, 1,450 sq ft, floor 12, tower A-1204, Sector 82",
        "visit on 12 Dec at 11:00 AM",
        "call me on +91 98765 43210",
        "my number is 9876543210",
        "possession in 2028",
    ],
)
def test_non_money_numbers_are_ignored(text):
    assert parse_amounts(text) == []


def test_format_round_trips_through_the_parser():
    for price in (4_500_000, 8_550_000, 23_200_000, 23_250_000, 31_650_000, 45_000):
        assert [a.value for a in parse_amounts(format_inr(price))] == [price]


def test_format_inr():
    assert format_inr(8_500_000) == "₹85 lakh"
    assert format_inr(23_200_000) == "₹2.32 crore"
    assert format_inr(23_250_000) == "₹2.325 crore"
    assert format_inr(10_000_000) == "₹1 crore"
    assert format_inr(45_000) == "₹45,000"


def test_unsupported_amounts_detects_invented_prices():
    allowed = {8_500_000}
    assert unsupported_amounts("It costs ₹85 lakh", allowed) == []
    assert unsupported_amounts("It costs ₹90 lakh", allowed)
    assert unsupported_amounts("Rs 85,00,000", allowed) == []
    assert unsupported_amounts("Rs 85,10,000", allowed)  # exact digits: no rounding slack


def test_rounding_tolerance_follows_stated_precision_but_is_capped():
    assert unsupported_amounts("₹2.33 crore", {23_250_000}) == []  # honest 2-dp rounding
    assert unsupported_amounts("₹2.4 crore", {23_250_000})  # too far
    assert unsupported_amounts("₹1 crore", {9_600_000})  # 4% off: capped at 1%


def test_allowed_amounts_collects_only_price_like_fields():
    results = [
        {
            "tool": "search_units",
            "result": {
                "ok": True,
                "data": {
                    "units": [
                        {
                            "price_inr": 8_500_000,
                            "price_display": "₹85 lakh",
                            "carpet_sqft": 1450,
                            "floor": 12,
                        }
                    ]
                },
            },
        },
        {
            "tool": "get_unit_fact",
            "result": {"ok": True, "data": {"field": "price_inr", "value": 9_000_000}},
        },
    ]
    got = allowed_amounts(results, {"budget_max_inr": 10_000_000, "bhk": 3}, ["under ₹1.1 crore"])
    assert got == {8_500_000, 9_000_000, 10_000_000, 11_000_000}
    assert 1450 not in got
