"""Money logic: example tests for readability, property tests for confidence."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from udhaar.money import (
    SplitError,
    Transfer,
    compute_shares,
    format_inr,
    net_balances,
    settle,
    split_equal,
    to_paise,
)

# --- conversions -----------------------------------------------------------------


@pytest.mark.parametrize(
    "amount, paise",
    [(450, 45000), ("99.99", 9999), (12.345, 1235), (0.1 + 0.2, 30), ("1e3", 100000)],
)
def test_to_paise(amount, paise):
    assert to_paise(amount) == paise


def test_to_paise_rejects_garbage():
    with pytest.raises(ValueError):
        to_paise("abc")


@pytest.mark.parametrize(
    "paise, text",
    [
        (45000, "₹450"),
        (3333, "₹33.33"),
        (100000, "₹1,000"),
        (12345678, "₹1,23,456.78"),
        (-5050, "-₹50.50"),
        (0, "₹0"),
    ],
)
def test_format_inr(paise, text):
    assert format_inr(paise) == text


# --- splits ----------------------------------------------------------------------


def test_equal_split_spreads_leftover_paise():
    assert split_equal(10000, ["A", "B", "C"]) == {"A": 3334, "B": 3333, "C": 3333}


def test_equal_split_ignores_duplicate_names():
    assert split_equal(600, ["A", "B", "A"]) == {"A": 300, "B": 300}


def test_exact_split():
    shares = compute_shares(45000, "exact", ["A", "B"], {"A": 200, "B": 250})
    assert shares == {"A": 20000, "B": 25000}


def test_exact_split_rest_goes_equally_to_people_without_amount():
    # "450 total, Rahul ka 200, baaki me and Aman"
    shares = compute_shares(45000, "exact", ["me", "Rahul", "Aman"], {"Rahul": 200})
    assert shares == {"Rahul": 20000, "me": 12500, "Aman": 12500}


def test_exact_split_tolerates_rounding_gap():
    shares = compute_shares(10000, "exact", ["A", "B", "C"], {"A": 33.33, "B": 33.33, "C": 33.33})
    assert sum(shares.values()) == 10000


def test_exact_split_that_does_not_add_up_is_rejected():
    with pytest.raises(SplitError):
        compute_shares(45000, "exact", ["A", "B"], {"A": 100, "B": 100})


def test_exact_split_over_total_is_rejected():
    with pytest.raises(SplitError):
        compute_shares(10000, "exact", ["A", "B", "C"], {"A": 80, "B": 30})


def test_percent_split():
    assert compute_shares(1000, "percent", ["A", "B"], {"A": 70, "B": 30}) == {"A": 700, "B": 300}


def test_percent_split_rest_shared_by_others():
    shares = compute_shares(1000, "percent", ["A", "B", "C"], {"A": 50})
    assert shares == {"A": 500, "B": 250, "C": 250}


def test_percent_not_100_is_rejected():
    with pytest.raises(SplitError):
        compute_shares(1000, "percent", ["A", "B"], {"A": 60, "B": 60})


def test_shares_split_with_default_weight_one():
    # "Rahul ne 2 plate khayi, baaki sab ne 1"
    shares = compute_shares(40000, "shares", ["Rahul", "A", "B"], {"Rahul": 2})
    assert shares == {"Rahul": 20000, "A": 10000, "B": 10000}


def test_people_only_in_shares_are_included():
    assert compute_shares(300, "exact", ["A"], {"A": 1, "B": 2}) == {"A": 100, "B": 200}


@pytest.mark.parametrize("total, people", [(0, ["A"]), (100, [])])
def test_invalid_split_inputs(total, people):
    with pytest.raises(SplitError):
        compute_shares(total, "equal", people)


def test_unknown_split_type():
    with pytest.raises(SplitError):
        compute_shares(100, "vibes", ["A"])


names = st.lists(st.sampled_from("ABCDEFGHIJ"), min_size=1, max_size=10, unique=True)


@given(total=st.integers(1, 10**9), people=names)
def test_equal_split_always_sums_and_is_fair(total, people):
    shares = split_equal(total, people)
    assert sum(shares.values()) == total
    assert max(shares.values()) - min(shares.values()) <= 1


@given(
    total=st.integers(1, 10**9),
    weights=st.dictionaries(st.sampled_from("ABCDEF"), st.integers(1, 20), min_size=1),
)
def test_weighted_split_always_sums(total, weights):
    shares = compute_shares(total, "shares", list(weights), weights)
    assert sum(shares.values()) == total
    assert all(v >= 0 for v in shares.values())


# --- balances and settlement --------------------------------------------------------


def test_net_balances():
    entries = [
        ("A", 30000, {"A": 10000, "B": 10000, "C": 10000}),  # A paid 300 for all
        ("B", 6000, {"A": 3000, "B": 3000}),  # B paid 60 for A and B
    ]
    assert net_balances(entries) == {"A": 17000, "B": -7000, "C": -10000}


def test_settlement_payment_cancels_debt():
    entries = [
        ("A", 20000, {"A": 10000, "B": 10000}),
        ("B", 10000, {"A": 10000}),  # B pays A back 100
    ]
    assert net_balances(entries) == {"A": 0, "B": 0}


def test_settle_simple():
    transfers = settle({"A": 17000, "B": -7000, "C": -10000})
    assert transfers == [Transfer("C", "A", 10000), Transfer("B", "A", 7000)]


def test_settle_everyone_even():
    assert settle({"A": 0, "B": 0}) == []


def test_settle_rejects_unbalanced():
    with pytest.raises(ValueError):
        settle({"A": 100})


@given(st.lists(st.integers(-(10**7), 10**7), min_size=1, max_size=12))
def test_settle_zeroes_everyone_in_at_most_n_minus_1_payments(values):
    balances = {f"p{i}": v for i, v in enumerate(values)}
    balances["last"] = -sum(values)  # make it sum to zero

    transfers = settle(balances)

    after = dict(balances)
    for t in transfers:
        assert t.amount > 0
        after[t.debtor] += t.amount
        after[t.creditor] -= t.amount
    assert all(v == 0 for v in after.values())
    assert len(transfers) <= max(0, len(balances) - 1)
