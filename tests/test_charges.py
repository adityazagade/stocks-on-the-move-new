"""The broker's charge schedule and the one function that reads it (ADR-040)."""

from __future__ import annotations

from datetime import date

import pytest

from stocks_on_the_move.charges import SCHEDULE, ChargeSchedule, charges

# Zerodha's charges page as read on the schedule's date. A rate that changes is changed here,
# in charges.py and in ``read_on``, together, in a commit that names ADR-040.
PAGE = {
    "read_on": date(2026, 12, 25),
    "source": "https://zerodha.com/charges",
    "brokerage": 0.0,  # zero on equity delivery
    "stt": 0.1 / 100,  # 0.1% on buy and sell
    "exchange": 0.00307 / 100,  # NSE: 0.00307%
    "sebi": 10 / 1e7,  # Rs 10 a crore
    "stamp_buy": 0.015 / 100,  # 0.015% on the buy side
    "gst": 0.18,  # on brokerage, SEBI charges and transaction charges
    "dp_charge": 15.34,  # Rs 3.50 CDSL + Rs 9.50 Zerodha + Rs 2.34 GST
}


@pytest.mark.parametrize("line", sorted(PAGE))
def test_each_line_of_the_schedule_is_the_pages(line):
    held, read = getattr(SCHEDULE, line), PAGE[line]
    assert held == (pytest.approx(read) if isinstance(read, float) else read)


def test_the_schedule_has_no_line_the_table_lacks():
    assert set(SCHEDULE.__dataclass_fields__) == set(PAGE)


def test_the_dp_charge_is_thirteen_rupees_and_gst():
    assert SCHEDULE.dp_charge == pytest.approx(round((3.50 + 9.50) * 1.18, 2))


def test_a_buy_costs_its_taxes_the_exchanges_charge_and_stamp_duty():
    gst = 0.18 * (0.0000307 + 0.000001)
    assert SCHEDULE.rate("BUY") == pytest.approx(0.001 + 0.0000307 + 0.000001 + 0.00015 + gst)
    assert round(100 * SCHEDULE.rate("BUY"), 4) == 0.1187  # the percentage ADR-040 quotes
    assert charges("BUY", 100_000.0) == pytest.approx(118.74, abs=0.005)


def test_a_sale_pays_no_stamp_duty():
    assert SCHEDULE.rate("BUY") - SCHEDULE.rate("SELL") == pytest.approx(0.00015)
    assert round(100 * SCHEDULE.rate("SELL"), 4) == 0.1037
    assert charges("SELL", 100_000.0) == pytest.approx(103.74, abs=0.005)


def test_the_dp_charge_is_added_to_a_sale_when_due_and_never_to_a_buy():
    assert charges("SELL", 2_000.0, dp_due=True) == pytest.approx(2_000.0 * SCHEDULE.rate("SELL") + 15.34)
    assert charges("SELL", 2_000.0, dp_due=False) == pytest.approx(2_000.0 * SCHEDULE.rate("SELL"))
    assert charges("BUY", 2_000.0, dp_due=True) == charges("BUY", 2_000.0)
    assert round(100 * charges("SELL", 2_000.0, dp_due=True) / 2_000.0, 2) == 0.87  # a Rs 2,000 trim


def test_a_trade_of_nothing_costs_nothing():
    assert charges("BUY", 0.0) == 0.0
    assert charges("SELL", 0.0) == 0.0


def test_the_flat_fee_and_the_schedule_meet_at_a_sale_of_about_33_161_rupees():
    flat = 0.0015  # FEES_PCT's default, what every trade was booked at before
    meet = SCHEDULE.dp_charge / (flat - SCHEDULE.rate("SELL"))  # from the unrounded rates
    assert round(meet) == 33_161
    assert charges("SELL", meet, dp_due=True) == pytest.approx(flat * meet)
    assert charges("SELL", meet - 1_000, dp_due=True) > flat * (meet - 1_000)  # a smaller sale costs more than flat
    assert charges("SELL", meet + 1_000, dp_due=True) < flat * (meet + 1_000)
    assert charges("BUY", 1_000.0) < flat * 1_000.0  # and any buy costs less


def test_gst_is_on_brokerage_the_exchange_and_sebi_and_not_on_the_taxes():
    with_brokerage = ChargeSchedule(
        read_on=date(2026, 1, 1),
        source="a test",
        brokerage=0.0003,
        stt=0.001,
        exchange=0.00003,
        sebi=0.000001,
        stamp_buy=0.00015,
        gst=0.18,
        dp_charge=10.0,
    )
    taxed = 0.0003 + 0.00003 + 0.000001
    assert with_brokerage.rate("SELL") == pytest.approx(0.001 + taxed * 1.18)
    assert with_brokerage.rate("BUY") == pytest.approx(0.001 + taxed * 1.18 + 0.00015)
    assert with_brokerage.charges("SELL", 1_000.0, dp_due=True) == pytest.approx(
        1_000.0 * (0.001 + taxed * 1.18) + 10.0
    )


def test_a_side_that_is_neither_is_refused():
    with pytest.raises(ValueError, match="BUY or SELL"):
        charges("HOLD", 1_000.0)
