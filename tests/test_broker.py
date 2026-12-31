"""Tests for the broker boundary: Kite adapter mapping, pacing, backoff, paper wrapper (ADR-008, ADR-019, ADR-036)."""

from __future__ import annotations

import json
import logging
import math
import traceback
from dataclasses import fields as dataclass_fields
from datetime import date
from typing import Any

import pytest
import requests.exceptions
from kiteconnect import KiteConnect
from kiteconnect.exceptions import (
    DataException,
    GeneralException,
    InputException,
    KiteException,
    NetworkException,
    OrderException,
    PermissionException,
    TokenException,
)

from fakes import FakeBroker
from stocks_on_the_move.broker import (
    CONNECTION_ATTEMPTS,
    TERMINAL_STATUSES,
    BrokerError,
    Funds,
    Holding,
    Instrument,
    KiteBroker,
    Order,
    OrderStatus,
    PaperBroker,
    Quote,
    describe,
    refused,
    traced,
)
from stocks_on_the_move.candles import NoAnswerError
from stocks_on_the_move.kite_auth import LoginError
from stocks_on_the_move.rules import SizingError

# Two rows with the keys of Zerodha's own sample of the holdings call (kiteconnect-mocks, holdings.json), and
# made-up values. The second is a share listed on NSE that the broker reports under BSE, as that sample has one.
HOLDING_ROWS = [
    {
        "tradingsymbol": "TCS",
        "exchange": "NSE",
        "instrument_token": 1,
        "isin": "INE000000011",
        "product": "CNC",
        "price": 0,
        "quantity": 10,
        "used_quantity": 0,
        "t1_quantity": 2,
        "realised_quantity": 10,
        "authorised_quantity": 0,
        "opening_quantity": 12,
        "collateral_quantity": 0,
        "collateral_type": "",
        "discrepancy": False,
        "average_price": 3111.25,
        "last_price": 3500.5,
        "close_price": 3490.0,
        "pnl": 4671.0,
        "day_change": 10.5,
        "day_change_percentage": 0.3,
        "mtf": {"quantity": 0, "used_quantity": 0, "average_price": 0, "value": 0, "initial_margin": 0},
    },
    {
        "tradingsymbol": "idea",
        "exchange": "bse",
        "instrument_token": 77,
        "isin": "ine000000029",
        "quantity": 500,
        "t1_quantity": 0,
        "average_price": 9.75,
        "last_price": 10.0,
        "pnl": 125.0,
    },
]

# The shape of Zerodha's sample of the equity margins call (margins_equity.json), with made-up figures.
MARGINS_EQUITY = {
    "enabled": True,
    "net": 99725.05,
    "available": {
        "adhoc_margin": 0,
        "cash": 245431.6,
        "opening_balance": 245431.6,
        "live_balance": 99725.05,
        "collateral": 0,
        "intraday_payin": 0,
    },
    "utilised": {"debits": 145706.55, "exposure": 38981.25, "m2m_realised": 761.7, "span": 101989, "delivery": 0},
}


class FakeKite:
    """Just enough of KiteConnect: the constants and the ten methods, all scripted."""

    VARIETY_REGULAR = "regular"
    EXCHANGE_NSE = "NSE"
    TRANSACTION_TYPE_BUY = "BUY"
    TRANSACTION_TYPE_SELL = "SELL"
    PRODUCT_CNC = "CNC"
    ORDER_TYPE_LIMIT = "LIMIT"
    ORDER_TYPE_MARKET = "MARKET"
    VALIDITY_DAY = "DAY"
    MARKET_PROTECTION_AUTO = -1

    def __init__(self, *, rate_limit_first: int = 0):
        self.remaining_429 = rate_limit_first
        self.calls: list[tuple] = []
        self.instrument_downloads = 0
        self.history: dict[str, list[dict]] = {}  # order id -> the entries order_history returns
        self.holding_rows: Any = [dict(row) for row in HOLDING_ROWS]  # what holdings() answers; a test may replace it
        self.equity_margins: Any = dict(MARGINS_EQUITY)  # what margins("equity") answers

    def _maybe_429(self):
        if self.remaining_429 > 0:
            self.remaining_429 -= 1
            raise NetworkException("Too many requests", code=429)

    def instruments(self, exchange):
        self.instrument_downloads += 1
        return [
            {
                "instrument_token": 1,
                "tradingsymbol": "TCS",
                "exchange": "NSE",
                "segment": "NSE",
                "instrument_type": "EQ",
            },
            {"instrument_token": 0, "tradingsymbol": "BROKEN"},  # dropped: no token
            {"instrument_token": 2, "tradingsymbol": "IDEA-BE", "segment": "NSE", "instrument_type": "EQ"},
        ]

    def ltp(self, keys):
        self._maybe_429()
        self.calls.append(("ltp", keys))
        return {
            "NSE:TCS": {"instrument_token": 1, "last_price": 3500.5},
            "NSE:BAD": {"last_price": "n/a"},
            "NSE:HALTED": {"instrument_token": 3, "last_price": 0},  # not trading: Kite answers nought
            "NSE:NOLAST": {"instrument_token": 4},
            "NSE:NOTANUMBER": {"instrument_token": 5, "last_price": float("nan")},
            "NSE:BELOW": {"instrument_token": 6, "last_price": -1.5},
            "NSE:FLAG": {"instrument_token": 7, "last_price": True},  # float() would make a rupee of it
            "NSE:HUGE": {"instrument_token": 8, "last_price": 10**400},  # float() would raise, and lose the batch
            "NSE:ENDLESS": {"instrument_token": 9, "last_price": float("inf")},
            "NSE:NOROW": None,
        }

    def quote(self, keys):
        return {
            "NSE:IDEA-BE": {
                "last_price": 10.0,
                "depth": {"buy": [{"price": 9.9, "quantity": 5}], "sell": [{"price": 10.1, "quantity": 5}]},
            },
            "NSE:EMPTY": {"last_price": 5.0, "depth": {"buy": [], "sell": []}},
            "NSE:HALTED-BE": {
                "last_price": 0,
                "depth": {"buy": [{"price": 7.4, "quantity": 5}], "sell": [{"price": 7.6, "quantity": 5}]},
            },
        }

    def historical_data(self, token, from_date, to_date, interval, continuous=False, oi=False):
        self.calls.append(("historical_data", token, from_date, to_date, interval, continuous, oi))
        return [{"date": "2026-09-15", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}]

    def place_order(self, **kwargs):
        self._maybe_429()
        self.calls.append(("place_order", kwargs))
        return 240912000001

    def order_history(self, order_id):
        self._maybe_429()
        self.calls.append(("order_history", order_id))
        return self.history.get(order_id, [])

    def cancel_order(self, variety, order_id, parent_order_id=None):
        self._maybe_429()
        self.calls.append(("cancel_order", variety, order_id))
        return order_id

    def holdings(self):
        self._maybe_429()
        self.calls.append(("holdings",))
        return self.holding_rows

    def margins(self, segment=None):
        self._maybe_429()
        self.calls.append(("margins", segment))
        return self.equity_margins

    def profile(self):
        return {"user_id": "AB1234"}


class Clock:
    """A clock that only a sleep or a test moves, so every wait the broker asks for can be read exactly."""

    def __init__(self) -> None:
        self.t = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def paced(kite, *, retries=3, general=0.5, candles=0.25, quotes=1.0, uniform=lambda a, b: 0.0):
    """A ``KiteBroker`` on a ``Clock``, with one gap per pacing rule (ADR-036)."""
    clock = Clock()
    b = KiteBroker(
        kite,
        min_interval=general,
        historical_interval=candles,
        quote_interval=quotes,
        max_retries=retries,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        uniform=uniform,
    )
    return b, clock


def broker(kite, *, retries=3, interval=0.5):
    """The same gap under all three rules: for the tests that are not about pacing."""
    b, clock = paced(kite, retries=retries, general=interval, candles=interval, quotes=interval)
    return b, clock.sleeps


def waits(clock: Clock) -> list[float]:
    return [round(s, 6) for s in clock.sleeps]


# ── Order ────────────────────────────────────────────────────────────────


def test_order_validates_its_own_invariants():
    Order("TCS", "BUY", 1, "MARKET")
    Order("TCS", "SELL", 1, "LIMIT", limit_price=10.0)
    with pytest.raises(ValueError, match="side"):
        Order("TCS", "HOLD", 1, "MARKET")  # ty: ignore[invalid-argument-type]  (the point of the test)
    with pytest.raises(ValueError, match="quantity"):
        Order("TCS", "BUY", 0, "MARKET")
    with pytest.raises(ValueError, match="LIMIT"):
        Order("TCS", "BUY", 1, "LIMIT")
    with pytest.raises(ValueError, match="MARKET"):
        Order("TCS", "BUY", 1, "MARKET", limit_price=10.0)


# ── KiteBroker: throttle and backoff ─────────────────────────────────────


def test_requests_are_spaced_by_min_interval():
    b, sleeps = broker(FakeKite(), interval=0.5)
    b.profile()
    assert sleeps == []  # the first request never waits
    b.profile()
    assert sleeps == [0.5]


# ── KiteBroker: one pacing rule per kind of call (ADR-036) ───────────────
DAY = date(2026, 9, 15)


def test_candle_downloads_keep_their_own_gap_and_not_the_general_one():
    b, clock = paced(FakeKite(), general=0.5, candles=0.25)
    for _ in range(3):
        b.historical_data(1, DAY, DAY)
    assert waits(clock) == [0.25, 0.25]


def test_a_candle_download_stands_outside_the_general_gap():
    kite = FakeKite()
    b, clock = paced(kite, general=0.5, candles=0.25)
    b.place_order(Order("TCS", "BUY", 1, "MARKET"))  # t = 100.0
    clock.t += 0.3
    b.historical_data(1, DAY, DAY)  # does not wait for the order's gap
    assert clock.sleeps == []
    b.order_status("1")  # waits on the order at 100.0, not on the candle request at 100.3
    assert waits(clock) == [0.2]


def test_the_time_a_request_took_counts_towards_the_gap():
    b, clock = paced(FakeKite(), candles=0.25)
    b.historical_data(1, DAY, DAY)
    clock.t += 0.2  # the request and the work on its answer
    b.historical_data(1, DAY, DAY)
    clock.t += 0.4  # a slow one: the next is already due
    b.historical_data(1, DAY, DAY)
    assert waits(clock) == [0.05]


def test_quote_calls_are_a_quote_gap_apart_and_an_order_follows_at_the_general_gap():
    kite = FakeKite()
    b, clock = paced(kite, general=0.5, quotes=1.0)
    b.ltp(["NSE:TCS"])
    b.quote(["NSE:IDEA-BE"])  # the last price and the quote share one rule
    b.place_order(Order("TCS", "BUY", 1, "MARKET"))
    b.ltp(["NSE:TCS"])  # a second after the quote; the general gap after the order is already inside that
    assert waits(clock) == [1.0, 0.5, 0.5]


def test_the_gap_between_an_order_and_its_poll_is_the_general_one_with_no_jitter():
    b, clock = paced(FakeKite(), general=0.5, uniform=lambda low, high: high)  # the largest jitter there could be
    b.place_order(Order("TCS", "BUY", 1, "MARKET"))
    b.order_status("240912000001")
    b.cancel_order("240912000001")
    assert waits(clock) == [0.5, 0.5]


def test_a_retry_after_a_429_takes_its_turn_under_the_same_rule():
    kite = FakeKite(rate_limit_first=1)
    b, clock = paced(kite, general=2.0, quotes=1.0)
    b.profile()  # t = 100.0
    b.ltp(["NSE:TCS"])  # waits 2.0 for the general gap, is refused, backs off 0.25, waits out the rest of both gaps
    assert waits(clock) == [2.0, 0.25, 1.75]


def test_rate_limit_backs_off_then_succeeds():
    kite = FakeKite(rate_limit_first=2)
    b, sleeps = broker(kite, retries=4, interval=0.0)
    assert b.ltp(["NSE:TCS"]) == {"NSE:TCS": 3500.5}
    assert sleeps == [0.25, 0.5]  # jitter patched to zero: pure exponential backoff


def test_rate_limit_exhaustion_raises_broker_error_not_none():
    kite = FakeKite(rate_limit_first=99)
    b, sleeps = broker(kite, retries=3, interval=0.0)
    with pytest.raises(BrokerError, match="3 attempts") as err:
        b.ltp(["NSE:TCS"])
    assert isinstance(err.value.__cause__, NetworkException)
    assert sleeps == [0.25, 0.5, 1.0]


def test_other_errors_propagate_immediately():
    class AngryKite(FakeKite):
        def ltp(self, keys):
            raise TokenException("Incorrect `api_key` or `access_token`.")

        def quote(self, keys):
            raise NetworkException("Gateway timeout", code=504)

        def profile(self):
            raise DataException("Unknown Content-Type (text/html) with response: (...)")  # the status is lost

    b, sleeps = broker(AngryKite(), retries=5, interval=0.0)
    with pytest.raises(TokenException):
        b.ltp(["NSE:TCS"])
    with pytest.raises(NetworkException, match="Gateway"):
        b.quote(["NSE:TCS"])
    with pytest.raises(DataException):
        b.profile()
    assert sleeps == []


def test_a_429_is_known_by_its_status_whatever_the_exception_type():
    class Kite(FakeKite):
        refusals = 2

        def profile(self):
            if self.refusals:
                self.refusals -= 1
                raise GeneralException("slow down", code=429)  # not the type or the words we assumed
            return super().profile()

    b, sleeps = broker(Kite(), retries=4, interval=0.0)
    assert b.profile() == {"user_id": "AB1234"}
    assert sleeps == [0.25, 0.5]
    assert b.call_counts()["other"]["rate_limited"] == 2


def test_each_rate_setting_reaches_its_own_rule(monkeypatch):
    """``momentum.authenticate`` is the one place the three rates are handed over; swapping two would go unseen."""
    from stocks_on_the_move import momentum
    from stocks_on_the_move.settings import Settings

    kite = FakeKite()
    monkeypatch.setattr(momentum.kite_auth, "authenticate", lambda key, secret, settings, identified: kite)
    settings = Settings.from_values(
        kite_api_key="k", kite_api_secret="s", kite_rps=4, kite_historical_rps=2.5, kite_quote_rps=2, kite_max_retries=5
    )

    b = momentum.authenticate(settings)

    assert b.kite is kite
    assert b._min_interval == pytest.approx(0.25)
    assert b._own_interval == {"candles": pytest.approx(0.4), "quotes": pytest.approx(0.5)}
    assert b._max_retries == 5


# ── KiteBroker: a lost connection (ADR-036) ──────────────────────────────
LOST = [
    requests.exceptions.ConnectionError("('Connection aborted.', RemoteDisconnected('closed'))"),
    requests.exceptions.ReadTimeout("read timed out"),
    requests.exceptions.ConnectTimeout("connect timed out"),
]
READS = {
    "instruments": lambda b: b.instruments("NSE"),
    "ltp": lambda b: b.ltp(["NSE:TCS"]),
    "quote": lambda b: b.quote(["NSE:IDEA-BE"]),
    "historical_data": lambda b: b.historical_data(1, DAY, DAY),
    "order_history": lambda b: b.order_status("1"),
    "profile": lambda b: b.profile(),
    "holdings": lambda b: b.holdings(),  # the account's two reads change nothing at the broker (ADR-042)
    "margins": lambda b: b.funds(),
}
WRITES = {
    "place_order": lambda b: b.place_order(Order("TCS", "BUY", 1, "MARKET")),
    "cancel_order": lambda b: b.cancel_order("240912000001"),
}


def losing(kite, method: str, exc: Exception, times: int) -> dict:
    """Make ``kite.<method>`` raise ``exc`` for its first ``times`` calls; the dict counts every call."""
    real = getattr(kite, method)
    seen = {"calls": 0}

    def flaky(*args, **kwargs):
        seen["calls"] += 1
        if seen["calls"] <= times:
            raise exc
        return real(*args, **kwargs)

    setattr(kite, method, flaky)
    return seen


@pytest.mark.parametrize("method", READS)
@pytest.mark.parametrize("exc", LOST, ids=lambda e: type(e).__name__)
def test_a_read_that_loses_its_connection_is_tried_again(method, exc):
    kite = FakeKite()
    seen = losing(kite, method, exc, times=CONNECTION_ATTEMPTS - 1)
    b, sleeps = broker(kite, interval=0.0)
    READS[method](b)  # the answer comes on the last attempt
    assert seen["calls"] == CONNECTION_ATTEMPTS == 3
    assert sleeps == [0.25, 0.5]  # the same backoff a 429 gets
    assert sum(c["connection_retries"] for c in b.call_counts().values()) == 2


@pytest.mark.parametrize("method", READS)
def test_a_read_gives_up_after_three_lost_connections_with_the_original_error(method):
    kite = FakeKite()
    exc = requests.exceptions.ConnectionError("down")
    seen = losing(kite, method, exc, times=99)
    b, _ = broker(kite, retries=6, interval=0.0)
    with pytest.raises(requests.exceptions.ConnectionError) as err:
        READS[method](b)
    assert err.value is exc
    assert seen["calls"] == 3


@pytest.mark.parametrize("method", WRITES)
@pytest.mark.parametrize("exc", LOST, ids=lambda e: type(e).__name__)
def test_an_order_or_a_cancel_is_never_sent_twice_after_a_lost_connection(method, exc):
    kite = FakeKite()
    seen = losing(kite, method, exc, times=1)  # a second attempt would succeed, and would be a second order
    b, sleeps = broker(kite, retries=6, interval=0.0)
    with pytest.raises(type(exc)):
        WRITES[method](b)
    assert seen["calls"] == 1
    assert sleeps == []
    assert b.call_counts()["other"]["connection_retries"] == 0


def test_the_builtin_connection_error_is_not_what_requests_raises_and_is_left_alone():
    kite = FakeKite()
    seen = losing(kite, "profile", ConnectionError("not from requests"), times=1)
    b, _ = broker(kite, interval=0.0)
    with pytest.raises(ConnectionError):
        b.profile()
    assert seen["calls"] == 1


# ── KiteBroker: the counts (ADR-036) ─────────────────────────────────────


def test_call_counts_say_what_was_asked_of_kite_and_nothing_of_what_came_back():
    class SlowKite(FakeKite):
        clock: Clock | None = None

        def historical_data(self, *args, **kwargs):
            assert self.clock is not None
            self.clock.t += 0.1  # the request takes a tenth of a second
            return super().historical_data(*args, **kwargs)

    kite = SlowKite(rate_limit_first=1)
    b, clock = paced(kite, general=0.5, candles=0.25, quotes=1.0)
    kite.clock = clock
    for _ in range(3):
        b.historical_data(1, DAY, DAY)
    b.ltp(["NSE:TCS"])  # refused once, then answered
    b.place_order(Order("TCS", "BUY", 1, "MARKET"))

    counts = b.call_counts()
    assert counts["candles"] == {
        "requests": 3,
        "rate_limited": 0,
        "connection_retries": 0,
        "seconds_in_requests": 0.3,
        "seconds_waiting": 0.3,  # two gaps of 0.25 s, 0.1 s of each spent in the request before it
    }
    assert counts["quotes"] == {
        "requests": 2,
        "rate_limited": 1,
        "connection_retries": 0,
        "seconds_in_requests": 0.0,
        "seconds_waiting": 1.0,  # the 0.25 s backoff, then the rest of the quote gap
    }
    assert counts["other"]["requests"] == 1 and counts["other"]["seconds_waiting"] == 0.5
    assert set(counts) == {"candles", "quotes", "other"}
    assert all(isinstance(v, int | float) for c in counts.values() for v in c.values())


# ── KiteBroker: mapping to our types ─────────────────────────────────────


def test_instruments_are_mapped_filtered_and_fetched_once():
    kite = FakeKite()
    b, _ = broker(kite)
    first = b.instruments("NSE")
    assert first == [
        Instrument(1, "TCS", "NSE", "NSE", "EQ"),
        Instrument(2, "IDEA-BE", "NSE", "NSE", "EQ"),
    ]
    assert b.instruments("NSE") is first
    assert kite.instrument_downloads == 1


def test_ltp_skips_unparseable_prices():
    b, _ = broker(FakeKite())
    assert b.ltp(["NSE:TCS", "NSE:BAD"]) == {"NSE:TCS": 3500.5}
    assert b.ltp([]) == {}


def test_a_last_price_of_nought_or_none_at_all_is_no_quote():
    """ADR-042: what counts as no price is the broker's to say, and Kite says nought for a name not trading."""
    b, _ = broker(FakeKite())
    keys = ["NSE:TCS", "NSE:HALTED", "NSE:NOLAST", "NSE:NOTANUMBER", "NSE:BELOW"]
    keys += ["NSE:FLAG", "NSE:HUGE", "NSE:ENDLESS", "NSE:NOROW"]
    priced = {"NSE:TCS": 3500.5}  # the one real price is kept, whatever the other keys of the batch hold
    assert b.ltp(keys) == priced
    assert PaperBroker(b).ltp(keys) == priced  # a paper run and a plan read through the same call


def test_a_quote_with_depth_is_left_as_it_is_and_still_carries_a_bid_and_an_ask_beside_a_last_price_of_nought():
    b, _ = broker(FakeKite())
    assert b.quote(["NSE:HALTED-BE"])["NSE:HALTED-BE"] == Quote(last_price=0.0, best_bid=7.4, best_ask=7.6)


def test_quote_reads_top_of_book_and_tolerates_an_empty_book():
    b, _ = broker(FakeKite())
    q = b.quote(["NSE:IDEA-BE", "NSE:EMPTY"])
    assert q["NSE:IDEA-BE"] == Quote(last_price=10.0, best_bid=9.9, best_ask=10.1)
    assert q["NSE:EMPTY"] == Quote(last_price=5.0, best_bid=None, best_ask=None)


def test_historical_data_passes_kite_flags_and_types_the_rows():
    kite = FakeKite()
    b, _ = broker(kite)
    rows = b.historical_data(1, date(2026, 9, 1), date(2026, 9, 15))
    assert kite.calls[-1] == ("historical_data", 1, date(2026, 9, 1), date(2026, 9, 15), "day", False, False)
    assert rows == [{"date": "2026-09-15", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10}]


def test_a_volume_that_is_not_a_number_is_none_and_loses_no_candle():
    """One that raised lost the name all its candles, and a name without candles is sold (ADR-052)."""
    prices = {"open": 1, "high": 2, "low": 0.5, "close": 1.5}
    given = [7, 7.0, "7", 0, None, "bad", "", math.nan, math.inf, 10**400, True]
    rows = [{"date": DAY, **prices, "volume": v} for v in given] + [{"date": DAY, **prices}]
    kite: Any = FakeKite()
    kite.historical_data = lambda *_, **__: rows
    b, _ = broker(kite)
    assert [row["volume"] for row in b.historical_data(1, DAY, DAY)] == [7, 7, 7, 0] + [None] * 8


def test_place_order_speaks_kite_vocabulary_only_in_the_adapter():
    kite = FakeKite()
    b, _ = broker(kite)
    assert b.place_order(Order("TCS", "BUY", 10, "MARKET")) == "240912000001"
    assert kite.calls[-1][1] == {
        "variety": "regular",
        "exchange": "NSE",
        "tradingsymbol": "TCS",
        "transaction_type": "BUY",
        "quantity": 10,
        "product": "CNC",
        "order_type": "MARKET",
        "validity": "DAY",
        "market_protection": -1,
    }
    b.place_order(Order("IDEA-BE", "SELL", 5, "LIMIT", limit_price=9.9))
    assert kite.calls[-1][1] == {
        "variety": "regular",
        "exchange": "NSE",
        "tradingsymbol": "IDEA-BE",
        "transaction_type": "SELL",
        "quantity": 5,
        "product": "CNC",
        "order_type": "LIMIT",
        "price": 9.9,
        "validity": "DAY",
    }


def test_profile_is_a_plain_dict():
    b, _ = broker(FakeKite())
    assert b.profile() == {"user_id": "AB1234"}


# ── order status and cancellation (ADR-019) ──────────────────────────────


def test_order_status_is_terminal_only_for_the_three_final_states():
    assert {"COMPLETE", "REJECTED", "CANCELLED"} == TERMINAL_STATUSES
    for status in ("COMPLETE", "REJECTED", "CANCELLED"):
        assert OrderStatus("1", status, 0, 0, 0.0).terminal
    for status in ("OPEN", "PUT ORDER REQ RECEIVED", "VALIDATION PENDING", "TRIGGER PENDING", "UNKNOWN"):
        assert not OrderStatus("1", status, 0, 0, 0.0).terminal


def test_order_status_reads_the_latest_history_entry_and_only_the_named_fields():
    kite = FakeKite()
    kite.history["240912000001"] = [
        {"status": "PUT ORDER REQ RECEIVED", "filled_quantity": 0, "pending_quantity": 10, "average_price": 0},
        {"status": "OPEN", "filled_quantity": 4, "pending_quantity": 6, "average_price": 99.5},
        {
            "status": "COMPLETE",
            "filled_quantity": 10,
            "pending_quantity": 0,
            "average_price": 99.75,
            "status_message": "not read",
            "tag": "not read",
        },
    ]
    b, _ = broker(kite)
    status = b.order_status("240912000001")
    assert status == OrderStatus("240912000001", "COMPLETE", 10, 0, 99.75)
    assert status.terminal
    assert kite.calls[-1] == ("order_history", "240912000001")


def test_order_status_does_not_read_the_rejection_message_and_tolerates_missing_fields():
    kite = FakeKite()
    kite.history["1"] = [{"status": "REJECTED", "status_message": "SECRET-MARKER funds", "average_price": None}]
    kite.history["2"] = [{"status": "open"}]
    b, _ = broker(kite)
    rejected = b.order_status("1")
    # nought is booked for a quantity Kite did not give, and it is not taken for Kite's word (ADR-042)
    assert rejected == OrderStatus("1", "REJECTED", 0, 0, 0.0, filled_known=False)
    assert b.order_status("2") == OrderStatus("2", "OPEN", 0, 0, 0.0, filled_known=False)
    # Kite's sentence on the rejection is nowhere on what the strategy is handed (ADR-050)
    assert "SECRET-MARKER" not in repr(rejected) and not hasattr(rejected, "status_message")


def test_the_last_field_of_an_order_status_is_given_by_name():
    with pytest.raises(TypeError):
        OrderStatus("1", "REJECTED", 0, 0, 0.0, None)  # ty: ignore[too-many-positional-arguments]


@pytest.mark.parametrize(
    "given, booked, known",
    [
        (0, 0, True),
        (7, 7, True),
        ("7", 7, True),
        (7.0, 7, True),
        (None, 0, False),
        ("", 0, False),
        (0.5, 0, False),  # a part of a share: what is booked is what was always booked, and it is no nought of Kite's
        (2.5, 2, False),
        (-1, -1, False),
        (float("nan"), 0, False),  # what could never be booked still is not, and it does not end the run
        (float("inf"), 0, False),
        ("1.5", 0, False),
        ("x", 0, False),
        ([7], 0, False),
        (True, 1, False),
    ],
    ids=repr,
)
def test_a_filled_quantity_is_kites_word_only_when_it_is_a_whole_number_of_shares(given, booked, known):
    kite = FakeKite()
    kite.history["1"] = [{"status": "CANCELLED", "filled_quantity": given, "pending_quantity": 0}]
    b, _ = broker(kite)
    status = b.order_status("1")
    assert (status.status, status.filled_quantity, status.filled_known) == ("CANCELLED", booked, known)


@pytest.mark.parametrize(
    "given, read",
    [
        (99.75, 99.75),
        ("99.75", 99.75),
        (100, 100.0),
        (0, 0.0),
        (None, 0.0),
        ("", 0.0),
        ("N/A", 0.0),
        (True, 0.0),  # and not a price of one rupee
        (float("nan"), 0.0),
        ("NaN", 0.0),
        (float("inf"), 0.0),
        ([99.75], 0.0),
    ],
    ids=repr,
)
def test_an_average_price_is_a_finite_number_or_none(given, read):
    """Nought is none: what filled is then booked at the price the order was made at (ADR-019)."""
    kite = FakeKite()
    kite.history["1"] = [{"status": "COMPLETE", "filled_quantity": 10, "average_price": given}]
    b, _ = broker(kite)
    assert b.order_status("1") == OrderStatus("1", "COMPLETE", 10, 0, read)


@pytest.mark.parametrize("given, read", [(6, 6), ("6", 6), ("x", 0), (float("nan"), 0), (None, 0)], ids=repr)
def test_a_pending_quantity_that_cannot_be_read_does_not_end_the_run(given, read):
    kite = FakeKite()
    kite.history["1"] = [{"status": "OPEN", "filled_quantity": 4, "pending_quantity": given, "average_price": 99.5}]
    b, _ = broker(kite)
    assert b.order_status("1") == OrderStatus("1", "OPEN", 4, read, 99.5)


def test_a_cancelled_order_with_no_filled_quantity_is_missing_the_field_and_not_the_shares():
    kite = FakeKite()
    kite.history["1"] = [{"status": "CANCELLED"}]
    b, _ = broker(kite)
    assert b.order_status("1") == OrderStatus("1", "CANCELLED", 0, 0, 0.0, filled_known=False)


def test_order_status_with_no_history_yet_is_unknown_not_terminal():
    b, _ = broker(FakeKite())
    status = b.order_status("fresh")
    assert status == OrderStatus("fresh", "UNKNOWN", 0, 0, 0.0, filled_known=False)
    assert not status.terminal


# ── KiteBroker: when a send is tried again (ADR-049) ─────────────────────
class AnsweringKite(FakeKite):
    """A client whose ``place_order``, ``cancel_order`` and ``profile`` raise ``answers`` in turn, then go through."""

    def __init__(self, *answers: Exception):
        super().__init__()
        self.answers = list(answers)
        self.attempts = 0

    def _answer(self):
        self.attempts += 1
        if self.answers:
            raise self.answers.pop(0)

    def place_order(self, **kwargs):
        self._answer()
        return super().place_order(**kwargs)

    def cancel_order(self, variety, order_id, parent_order_id=None):
        self._answer()
        return super().cancel_order(variety, order_id, parent_order_id)

    def profile(self):
        self._answer()
        return super().profile()


BUY_ONE = Order("TCS", "BUY", 1, "MARKET")
# What ADR-036 took for a rate limit before Kite had ever sent one: the words, under a status that proves nothing
TOLD_BY_ITS_WORDS = [
    NetworkException("Too many requests", code=503),
    NetworkException("gateway said 429", code=503),
    NetworkException("too many requests"),  # the client's own default for the class is a 503
]
BY_ITS_STATUS = [NetworkException("Too many requests", code=429), GeneralException("slow down", code=429)]
SENDS = {
    "place_order": lambda b: b.place_order(BUY_ONE),
    "cancel_order": lambda b: b.cancel_order("240912000001"),
}


@pytest.mark.parametrize("send", SENDS)
@pytest.mark.parametrize("answer", TOLD_BY_ITS_WORDS, ids=["words", "429 in the text", "no status given"])
def test_a_send_answered_with_the_words_and_no_429_is_made_once_and_its_error_leaves_as_it_came(send, answer):
    kite = AnsweringKite(answer)
    b, sleeps = broker(kite, retries=5, interval=0.0)

    with pytest.raises(NetworkException) as raised:
        SENDS[send](b)

    # the answer does not say the request was not taken, and a second place_order would be a second order
    assert raised.value is answer and kite.attempts == 1 and sleeps == []
    assert not refused(raised.value)  # so the order's row stays SENDING (ADR-042)
    assert b.call_counts()["other"]["rate_limited"] == 0


@pytest.mark.parametrize("send", SENDS)
@pytest.mark.parametrize("answer", BY_ITS_STATUS, ids=["NetworkException", "GeneralException"])
def test_a_send_answered_with_a_429_by_its_status_is_tried_again(send, answer, caplog):
    kite = AnsweringKite(answer)
    b, sleeps = broker(kite, retries=5, interval=0.0)

    with caplog.at_level(logging.WARNING, logger="stocks_on_the_move"):
        answered = SENDS[send](b)

    assert answered == ("240912000001" if send == "place_order" else None)
    assert kite.attempts == 2 and sleeps == [0.25]  # a 429 says the request was turned away: nothing was taken
    assert b.call_counts()["other"]["rate_limited"] == 1
    assert [r for r in caplog.records if r.levelno == logging.ERROR] == []


def test_a_send_tried_again_after_a_429_by_its_status_is_refused_when_the_next_answer_is_a_4xx():
    last = InputException("the order was at fault", code=400)
    kite = AnsweringKite(*BY_ITS_STATUS, last)
    b, _ = broker(kite, retries=5, interval=0.0)

    with pytest.raises(InputException) as raised:
        b.place_order(BUY_ONE)

    assert raised.value is last and refused(raised.value) and kite.attempts == 3  # every attempt was a 4xx


def test_a_send_tried_again_after_a_429_by_its_status_then_told_by_the_words_is_not_made_a_third_time():
    last = NetworkException("Too many requests", code=503)
    kite = AnsweringKite(BY_ITS_STATUS[0], last)
    b, _ = broker(kite, retries=5, interval=0.0)

    with pytest.raises(NetworkException) as raised:
        b.place_order(BUY_ONE)

    assert raised.value is last and kite.attempts == 2 and not refused(raised.value)


@pytest.mark.parametrize("send", SENDS)
def test_a_send_answered_with_a_429_through_every_attempt_is_a_broker_error_and_no_refusal(send):
    kite = AnsweringKite(*[GeneralException("slow down", code=429) for _ in range(9)])
    b, _ = broker(kite, retries=3, interval=0.0)

    with pytest.raises(BrokerError, match="3 attempts") as raised:
        SENDS[send](b)

    assert kite.attempts == 3 and not refused(raised.value)  # the row of such a send stays SENDING (ADR-049)


@pytest.mark.parametrize("answer", TOLD_BY_ITS_WORDS, ids=["words", "429 in the text", "no status given"])
def test_a_read_answered_with_the_words_is_tried_again_as_before(answer):
    last = PermissionException("not allowed", code=403)
    kite = AnsweringKite(answer, last)
    b, sleeps = broker(kite, retries=5, interval=0.0)

    with pytest.raises(PermissionException) as raised:
        b.profile()

    # a read changes nothing at Kite, so ADR-036's reading of the words stays for it
    assert raised.value is last and kite.attempts == 2 and sleeps == [0.25]
    assert b.call_counts()["other"]["rate_limited"] == 1


# ── KiteBroker: the account's holdings and funds (ADR-042) ───────────────


def test_holdings_keep_six_fields_of_a_row_and_nothing_else():
    b, _ = broker(FakeKite())
    held = b.holdings()
    assert held == [
        Holding("TCS", "NSE", "INE000000011", quantity=10, t1_quantity=2),
        Holding(
            "IDEA", "BSE", "INE000000029", quantity=500, t1_quantity=0, collateral_quantity=None
        ),  # upper-cased, under the row's exchange
    ]
    assert [h.owned for h in held] == [12, 500]  # settled and not yet settled, together
    assert {f.name for f in dataclass_fields(Holding)} == {
        "tradingsymbol",
        "exchange",
        "isin",
        "quantity",
        "t1_quantity",
        "collateral_quantity",
    }  # no price, no average, no profit: none of it is the strategy's to read


def test_a_holdings_row_tolerates_missing_fields_and_only_an_empty_list_is_an_empty_account():
    kite = FakeKite()
    kite.holding_rows = [{"tradingsymbol": "TCS", "quantity": None}, {"isin": " ine000000037 ", "t1_quantity": "4"}]
    b, _ = broker(kite)
    assert b.holdings() == [Holding("TCS", "", "", 0, 0, None), Holding("", "", "INE000000037", 0, 4, None)]
    kite.holding_rows = []
    assert b.holdings() == []


@pytest.mark.parametrize("answer", [None, {}, False, 0, "", ("TCS",), ["SECRETCO"], [{"quantity": 1}, None]], ids=repr)
def test_a_holdings_answer_that_is_not_a_list_of_rows_is_an_error_and_never_an_empty_account(answer):
    kite = FakeKite()
    kite.holding_rows = answer
    b, _ = broker(kite)
    with pytest.raises(BrokerError, match="holdings could not be read") as err:
        b.holdings()
    assert "SECRETCO" not in formatted(err.value)


def formatted(exc: BaseException) -> str:
    """The error as a traceback prints it, chain and all: what a log or a terminal would show."""
    return "".join(traceback.format_exception(exc))


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-number-4711",
        2.5,
        float("nan"),
        float("inf"),
        True,
        ["4711"],
        {"qty": 4711},
        "1.0000000000000001",  # a float would round it to one share
        "1e-400",  # and this to none
        "-4711",
        10**13,
        "1e999999999",
    ],
    ids=repr,
)
def test_a_quantity_that_is_not_a_whole_number_of_shares_is_an_error_that_does_not_quote_the_row(bad):
    kite = FakeKite()
    kite.holding_rows = [{"tradingsymbol": "SECRETCO", "isin": "INE000000045", "quantity": bad}]
    b, _ = broker(kite)
    with pytest.raises(BrokerError, match="holdings could not be read") as err:
        b.holdings()
    shown = formatted(err.value)
    assert "SECRETCO" not in shown and "4711" not in shown and "INE0" not in shown
    assert err.value.__cause__ is None and err.value.__suppress_context__  # the chain is cut, not only the message


@pytest.mark.parametrize("good, shares", [("12", 12), (" 12 ", 12), (12.0, 12), ("12.0", 12), (0, 0), ("", 0)])
def test_a_whole_quantity_is_read_exactly_whatever_its_form(good, shares):
    kite = FakeKite()
    kite.holding_rows = [{"tradingsymbol": "TCS", "quantity": good, "t1_quantity": good}]
    b, _ = broker(kite)
    assert b.holdings() == [Holding("TCS", "", "", shares, shares, None)]


@pytest.mark.parametrize("field", ["tradingsymbol", "exchange", "isin"])
@pytest.mark.parametrize("value", [{"nested": "SECRETCO"}, ["SECRETCO"], 4711, True], ids=repr)
def test_a_name_that_is_not_text_is_an_error_not_a_string_made_of_it(field, value):
    kite = FakeKite()
    kite.holding_rows = [{"tradingsymbol": "TCS", "exchange": "NSE", "isin": "INE000000011", "quantity": 1}]
    kite.holding_rows[0][field] = value
    b, _ = broker(kite)
    with pytest.raises(BrokerError, match="holdings could not be read") as err:
        b.holdings()
    shown = formatted(err.value)
    assert "SECRETCO" not in shown and "4711" not in shown


@pytest.mark.parametrize("read", ["holdings", "margins"])
def test_an_answer_the_sdk_could_not_parse_does_not_reach_the_error_it_raises(read):
    """The SDK puts the body it could not parse into its ``DataException``; that body is the account's."""
    kite = FakeKite()

    def unparseable(*args, **kwargs):
        raise DataException("Couldn't parse the JSON response received from the server: b'SECRETCO 4711'")

    setattr(kite, read, unparseable)
    b, _ = broker(kite)
    with pytest.raises(BrokerError, match="could not be parsed") as err:
        READS[read](b)
    shown = formatted(err.value)
    assert "SECRETCO" not in shown and "4711" not in shown
    assert err.value.__cause__ is None and err.value.__suppress_context__


def test_funds_keep_the_equity_segments_four_cash_figures():
    kite = FakeKite()
    b, _ = broker(kite)
    assert b.funds() == Funds(net=99725.05, cash=245431.6, opening_balance=245431.6, live_balance=99725.05)
    assert ("margins", "equity") in kite.calls  # the equity segment, not every segment
    assert {f.name for f in dataclass_fields(Funds)} == {"net", "cash", "opening_balance", "live_balance"}


def test_a_cash_figure_that_is_missing_or_not_a_number_is_none_not_nought():
    kite = FakeKite()
    kite.equity_margins = {"net": "n/a", "available": {"cash": None, "live_balance": True}}
    b, _ = broker(kite)
    assert b.funds() == Funds(None, None, None, None)
    unrepresentable = {"cash": float("nan"), "opening_balance": float("inf"), "live_balance": 10**400}
    kite.equity_margins = {"net": "1e999", "available": unrepresentable}
    assert b.funds() == Funds(None, None, None, None)  # not finite, or too large for a float
    kite.equity_margins = {"net": {"nested": 1}, "available": {"cash": [1]}}
    assert b.funds() == Funds(None, None, None, None)
    kite.equity_margins = {"net": 12.5, "available": None}
    assert b.funds() == Funds(12.5, None, None, None)
    kite.equity_margins = {"net": "40.25", "available": {"cash": 0}}
    assert b.funds() == Funds(40.25, 0.0, None, None)  # nought is a figure


def test_a_funds_answer_that_is_not_an_object_is_an_error():
    kite = FakeKite()
    kite.equity_margins = [1, 2]
    b, _ = broker(kite)
    with pytest.raises(BrokerError, match="margins could not be read"):
        b.funds()


def test_the_accounts_two_reads_wait_their_turn_and_back_off_like_every_other_call():
    kite = FakeKite(rate_limit_first=1)
    b, clock = paced(kite, general=0.5)
    b.holdings()  # refused once, then answered
    b.funds()
    counts = b.call_counts()["other"]
    assert counts["requests"] == 3 and counts["rate_limited"] == 1
    assert clock.sleeps == [0.25, 0.25, 0.5]  # the backoff, the rest of the general gap, then the gap again


def test_cancel_order_speaks_kite_vocabulary_and_goes_through_the_wrapper():
    kite = FakeKite(rate_limit_first=1)
    b, sleeps = broker(kite, retries=3, interval=0.0)
    b.cancel_order("240912000001")
    assert kite.calls[-1] == ("cancel_order", "regular", "240912000001")
    assert len(sleeps) == 1  # one backoff for the one 429


def test_order_status_backs_off_like_every_other_call():
    kite = FakeKite(rate_limit_first=99)
    b, _ = broker(kite, retries=2, interval=0.0)
    with pytest.raises(BrokerError):
        b.order_status("1")


# ── PaperBroker ──────────────────────────────────────────────────────────


def test_paper_broker_delegates_reads_and_swallows_orders(caplog):
    inner = FakeBroker(ltp={"NSE:TCS": 100.0})
    paper = PaperBroker(inner)
    assert paper.ltp(["NSE:TCS"]) == {"NSE:TCS": 100.0}
    assert paper.profile() == {"user_id": "FAKE01"}

    order = Order("TCS", "BUY", 3, "MARKET")
    with caplog.at_level("DEBUG", logger="stocks_on_the_move.broker"):
        assert paper.place_order(order) == "PAPER-0001"
        assert paper.place_order(order) == "PAPER-0002"
    assert paper.orders == [order, order]
    assert inner.orders == []  # never reached the real broker
    assert "not sent" in caplog.text


def test_paper_broker_passes_the_accounts_two_reads_through():
    held = [Holding("TCS", "NSE", "INE000000011", 10, 0)]
    funds = Funds(net=1.0, cash=2.0, opening_balance=3.0, live_balance=4.0)
    inner = FakeBroker().set_account(held, funds)
    paper = PaperBroker(inner)
    assert paper.holdings() == held and paper.funds() == funds
    assert inner.calls == [("holdings", None), ("funds", None)]


def test_the_fake_brokers_account_is_empty_until_it_is_set_and_raises_what_it_is_told_to():
    fake = FakeBroker()
    assert fake.holdings() == [] and fake.funds() == Funds(None, None, None, None)
    fake.account_error = BrokerError("down")
    with pytest.raises(BrokerError):
        fake.holdings()
    with pytest.raises(BrokerError):
        fake.funds()


def test_paper_broker_fills_every_order_in_full_on_the_first_poll():
    inner = FakeBroker(ltp={"NSE:TCS": 100.0})
    paper = PaperBroker(inner)
    market = paper.place_order(Order("TCS", "BUY", 3, "MARKET"))
    limit = paper.place_order(Order("IDEA-BE", "SELL", 50, "LIMIT", limit_price=9.9))

    assert paper.order_status(market) == OrderStatus(market, "COMPLETE", 3, 0, 100.0)
    assert paper.order_status(limit) == OrderStatus(limit, "COMPLETE", 50, 0, 9.9)
    assert ("ltp", ["NSE:TCS"]) in inner.calls  # the market fill is the wrapped broker's last price
    paper.cancel_order(market)  # nothing to cancel, nothing raised
    assert inner.calls[-1] == ("ltp", ["NSE:TCS"])  # and nothing reached the wrapped broker


# ── an error by whose words its text is (ADR-050) ────────────────────────
MARKER = "SECRET-MARKER"
# Each class of Kite's client, and the code it carries when it is given none
KITES_ERRORS = [
    (TokenException, 403),
    (PermissionException, 403),
    (InputException, 400),
    (OrderException, 500),
    (NetworkException, 503),
    (DataException, 502),
    (GeneralException, 500),
]


@pytest.mark.parametrize(("error", "its_code"), KITES_ERRORS, ids=[e.__name__ for e, _ in KITES_ERRORS])
def test_an_error_of_kites_client_is_its_type_and_its_code_and_never_its_text(error, its_code):
    assert describe(error(f"{MARKER} said Kite")) == f"{error.__name__} (code {its_code})"  # the client's own figure
    assert describe(error(f"{MARKER} said Kite", code=429)) == f"{error.__name__} (code 429)"


@pytest.mark.parametrize("code", [None, "403", MARKER, 403.0, True], ids=repr)
def test_a_code_that_is_no_whole_number_is_not_printed(code):
    error = PermissionException(f"{MARKER} said Kite")
    error.code = code
    assert describe(error) == "PermissionException (no code)"


def test_an_error_of_the_packages_own_keeps_its_words():
    assert (
        describe(BrokerError("Kite's holdings could not be read")) == "BrokerError: Kite's holdings could not be read"
    )
    assert describe(BrokerError()) == "BrokerError"
    assert describe(NoAnswerError("no candles came")) == "NoAnswerError: no candles came"
    # the four that were Python's types until their words were wanted in the log, each still what it was
    assert describe(LoginError("no terminal to log in from")) == "LoginError: no terminal to log in from"
    assert describe(SizingError("ATR zero")) == "SizingError: ATR zero"
    assert issubclass(LoginError, RuntimeError) and issubclass(SizingError, ValueError)


class TheTests(Exception):
    """An error class that no module of the package defines."""


@pytest.mark.parametrize(
    "error",
    [
        ValueError(f"invalid literal for int() with base 10: '{MARKER}'"),
        KeyError(MARKER),
        OSError(28, MARKER),
        RuntimeError(MARKER),
        requests.exceptions.ConnectionError(MARKER),
        TheTests(MARKER),
        KeyboardInterrupt(MARKER),
    ],
    ids=lambda e: type(e).__name__,
)
def test_any_other_error_is_its_type_alone(error):
    assert describe(error) == type(error).__name__


def test_an_error_raised_while_an_answer_is_read_carries_the_field_and_its_description_does_not():
    class Kite(FakeKite):
        def quote(self, keys):
            return {"NSE:TCS": {"last_price": MARKER}}

    b, _ = broker(Kite())
    with pytest.raises(ValueError) as raised:
        b.quote(["NSE:TCS"])
    assert MARKER in str(raised.value)  # Python quotes what it could not read: this is what a log must not carry
    assert describe(raised.value) == "ValueError"


def test_retries_that_run_out_name_the_last_error_by_its_description():
    class Kite(FakeKite):
        def profile(self):
            raise NetworkException(f"{MARKER} too many requests", code=429)

    b, _ = broker(Kite(), retries=2, interval=0.0)
    with pytest.raises(BrokerError) as raised:
        b.profile()
    assert str(raised.value) == (
        "Kite kept answering 'too many requests' through 2 attempts: NetworkException (code 429)"
    )
    assert MARKER in str(raised.value.__cause__) and MARKER not in describe(raised.value)


class Answer:
    """What ``requests`` hands Kite's client: a status, a content type and a body."""

    def __init__(self, status: int, body: bytes, content_type: str):
        self.status_code = status
        self.content = body
        self.headers = {"content-type": content_type}

    def json(self):
        return json.loads(self.content)


class AnsweringSession:
    """In the place of the client's ``requests`` session: every request gets the one answer, and none leaves."""

    def __init__(self, status: int, body: bytes, content_type: str = "application/json"):
        self.answer = Answer(status, body, content_type)
        self.requests = 0
        self.sent: list[tuple[str, str, dict[str, Any]]] = []  # the method, the address and the form of each

    def request(self, method, url, **kwargs):
        self.requests += 1
        self.sent.append((method, url, dict(kwargs.get("data") or {})))
        return self.answer


def installed_client(status: int, body: bytes, content_type: str = "application/json") -> KiteBroker:
    """A ``KiteBroker`` over the installed ``KiteConnect``, whose session is ours: no request reaches the network."""
    kite = KiteConnect(api_key="test-key")
    kite.reqsession = AnsweringSession(status, body, content_type)  # ty: ignore[invalid-assignment]
    return KiteBroker(kite, min_interval=0.0, historical_interval=0.0, quote_interval=0.0, max_retries=2)


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize(
    ("symbol", "kind", "limit", "its_own"),
    [
        ("TCS", "MARKET", None, {"market_protection": -1}),  # without it Zerodha rejects the order (ADR-057)
        ("IDEA-BE", "LIMIT", 9.9, {"price": 9.9}),  # and no protection: the limit is one
    ],
)
def test_what_the_installed_client_sends_for_an_order(side, symbol, kind, limit, its_own):
    b = installed_client(200, b'{"data": {"order_id": "261231000001"}}')
    assert b.place_order(Order(symbol, side, 10, kind, limit_price=limit)) == "261231000001"
    [(method, url, form)] = b._kite.reqsession.sent
    assert (method, url) == ("POST", "https://api.kite.trade/orders/regular")
    assert form == {
        "variety": "regular",
        "exchange": "NSE",
        "tradingsymbol": symbol,
        "transaction_type": side,
        "quantity": 10,
        "product": "CNC",
        "order_type": kind,
        "validity": "DAY",
        **its_own,
    }


@pytest.mark.parametrize("status", [200, 429])
def test_an_answer_that_will_not_parse_is_a_data_exception_with_the_clients_code_whatever_the_status(status):
    b = installed_client(status, f'{{"data": {MARKER}'.encode())
    with pytest.raises(DataException) as raised:
        b.profile()
    assert MARKER in str(raised.value)  # the client quotes the whole body it was sent
    assert raised.value.code == 502  # the client's own figure, and not the status
    assert describe(raised.value) == "DataException (code 502)"


def test_an_answer_that_is_no_json_is_the_same():
    b = installed_client(200, f"<html>{MARKER}</html>".encode(), "text/html")
    with pytest.raises(DataException) as raised:
        b.profile()
    assert MARKER in str(raised.value) and describe(raised.value) == "DataException (code 502)"


def test_an_answer_the_client_reads_as_an_error_of_kites_carries_the_status():
    body = json.dumps({"status": "error", "error_type": "PermissionException", "message": f"{MARKER} said Kite"})
    b = installed_client(403, body.encode())
    with pytest.raises(PermissionException) as raised:
        b.profile()
    assert MARKER in str(raised.value) and describe(raised.value) == "PermissionException (code 403)"
    assert isinstance(raised.value, KiteException)


def raised_from(fn) -> BaseException:
    try:
        fn()
    except BaseException as exc:  # the error itself, with its frames
        return exc
    raise AssertionError("nothing was raised")


def test_a_traceback_is_the_frames_and_each_error_of_the_chain_by_its_description():
    def kite_says():
        raise PermissionException(f"{MARKER} said Kite", code=403)

    def with_its_cause():
        try:
            kite_says()
        except KiteException as exc:
            raise BrokerError("the read failed") from exc

    text = traced(raised_from(with_its_cause))

    assert MARKER not in text
    assert text.count("Traceback (most recent call last):") == 2
    cause, link, last = text.split("\n\n")
    assert cause.endswith("PermissionException (code 403)") and "in kite_says" in cause
    assert link == "The above exception was the direct cause of the following exception:"
    assert last.endswith("BrokerError: the read failed") and "in with_its_cause" in last
    assert 'tests/test_broker.py", line' in last  # the frames say where, as Python's own would


def test_a_traceback_names_the_error_that_was_being_handled_unless_it_was_suppressed():
    def reading():
        return int(MARKER)

    def in_its_handling():
        try:
            reading()
        except ValueError:
            raise RuntimeError(f"{MARKER} again")  # noqa: B904  (the point: the context, not a cause)

    def suppressed():
        try:
            reading()
        except ValueError:
            raise LoginError("no terminal to log in from") from None

    text = traced(raised_from(in_its_handling))
    assert MARKER not in text
    first, link, last = text.split("\n\n")
    assert first.endswith("\nValueError") and "in reading" in first
    assert link == "During handling of the above exception, another exception occurred:"
    assert last.endswith("\nRuntimeError")

    text = traced(raised_from(suppressed))
    assert MARKER not in text and "ValueError" not in text
    assert text.count("Traceback (most recent call last):") == 1
    assert text.endswith("LoginError: no terminal to log in from")


def test_a_traceback_of_a_chain_that_comes_back_on_itself_ends():
    first, second = RuntimeError(MARKER), RuntimeError(MARKER)
    first.__cause__, second.__cause__ = second, first
    assert traced(first).count("Traceback (most recent call last):") == 2


def test_pythons_own_formatting_would_have_printed_the_text():
    def kite_says():
        raise PermissionException(f"{MARKER} said Kite", code=403)

    error = raised_from(kite_says)
    assert MARKER in "".join(traceback.format_exception(error))  # why the lines are built from the frames
    assert MARKER not in traced(error)
