"""Accounting tests without credentials or remote requests."""

from datetime import UTC, datetime

import pytest

from aegis.services.llm.decision_accounts import CENT, Balance, Entry, batch_summary, check_window, match_statement
from aegis.services.llm.decision_budget import Denied, Usage

HEADER = b"request_id,model,currency,cache_hit,cache_miss,output,amount_cny\n"
LINE = b"a,deepseek-flash,CNY,0,159,11,0.000203\n"
USAGE = Usage(hit=0, miss=159, output=11)


def item(name="a", delta=0):
    return Entry(name, USAGE, "off_peak", 203000, delta, CENT)


def test_zero_delta_never_settles():
    summary = batch_summary([item()])
    assert summary["expected_nano"] == 203000
    assert "confirmed_nano" not in summary
    with pytest.raises(Denied):
        match_statement([item()], HEADER + LINE.replace(b"0.000203", b"0.00"))


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        HEADER,
        HEADER + LINE + LINE,
        HEADER + LINE.replace(b"deepseek-flash", b"other"),
        HEADER + LINE.replace(b"CNY", b"USD"),
        HEADER + LINE.replace(b"159", b"158"),
        HEADER + LINE.replace(b"0.000203", b"0.000203001"),
        HEADER + LINE.replace(b"0.000203", b"NaN"),
        HEADER + LINE.replace(b"0.000203", b"2.03E-4"),
        HEADER + LINE.replace(b"a,", b"another,"),
        HEADER + LINE.replace(b"11,", b"12,"),
        HEADER + LINE.rstrip() + b",extra\n",
        HEADER + LINE.replace(b"0.000203", b"0.0002030001"),
    ],
)
def test_statement_must_identify_every_charge_exactly(bad):
    with pytest.raises(Denied):
        match_statement([item()], bad)


def test_two_distinct_invoice_lines_can_reconcile_same_usage():
    lines = HEADER + LINE.replace(b"a,", b"b,") + LINE
    matched = match_statement([item(), item("b")], lines)
    assert matched["confirmed_nano"] == 406000 and matched["count"] == 2
    with pytest.raises(Denied):
        match_statement([item(), item("b")], HEADER + LINE)


def test_rounding_cannot_hide_aggregate_drift():
    assert batch_summary([item("a", CENT), item("b")])["balance_consistent"]
    with pytest.raises(Denied):
        batch_summary([item("a", CENT), item("b", CENT)])
    with pytest.raises(Denied):
        batch_summary([item(), item()])
    with pytest.raises(Denied):
        item(delta=-CENT)
    with pytest.raises(Denied):
        item(delta=2 * CENT)
    with pytest.raises(Denied):
        item(delta=1)


def test_changes_in_balance_precision_block():
    with pytest.raises(Denied):
        Balance(1000000000, CENT).delta(Balance(1000000000, 1))
    with pytest.raises(Denied):
        Entry("a", USAGE, "peak", 203000, 0, CENT)


def test_known_non_peak_window_cannot_be_billed_at_peak():
    t = datetime(2026, 12, 31, 10, 31, tzinfo=UTC)
    check_window("off_peak", t)
    with pytest.raises(Denied):
        check_window("peak", t)
    with pytest.raises(Denied):
        check_window("other", t)
