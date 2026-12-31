"""Many runs in a row over one account, with units of a liquid fund in it (ADR-056, step 5 of its plan).

The real pipeline trades against ``parking_kit.Bank``, week after week, on
the files the runs leave: the ledgers, the snapshot that is promoted, the
run directories. Beside it the test keeps a book of its own. It knows only
what filled at the broker and Zerodha's rates, written out here a second
time, and after every run the cash, the units and the shares must be the
book's. What each run sent is written down in full. Every figure is made up.
"""

from __future__ import annotations

import json
import math
import shutil
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from fakes import IST, make_candles
from parking_kit import FUND, PRICE, Bank
from stocks_on_the_move.ledger import append_cashflow, cash_from_cash_ledger, trades_cash_delta, write_portfolio
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.reconcile import Listing
from stocks_on_the_move.universe import StaticUniverse
from test_reconcile import NIFTY, read_table

FIRST = date(2026, 1, 7)  # a Wednesday, and every run is on the next
RUNS = 16
NAMES = ["ANT", "BEE", "CAT", "DOG", "ELK", "FOX", "GNU", "HEN", "IBX"]  # best placed first
ISINS = {name: f"INE0000000{n}{n}" for n, name in enumerate(NAMES, start=1)}

STT, EXCHANGE, SEBI, STAMP = Decimal("0.001"), Decimal("0.0000307"), Decimal("0.000001"), Decimal("0.00015")
GST, DP, PAISA = Decimal("1.18"), Decimal("15.34"), Decimal("0.01")


def booked(symbol: str, side: str, qty: int, price: float, *, first_sale: bool) -> Decimal:
    """What a fill does to the cash, to the paisa, from Zerodha's rates: STT on a share and none on the fund's unit."""
    value = qty * Decimal(str(price))
    rate = (EXCHANGE + SEBI) * GST + (0 if symbol == FUND else STT)
    if side == "BUY":
        return (-value * (1 + rate + STAMP)).quantize(PAISA)
    return (value * (1 - rate) - (DP if first_sale else 0)).quantize(PAISA)


class Diary:
    """The account's weeks: the bank, the files, and the book the test keeps by itself."""

    def __init__(self, make_context, tmp_path: Path) -> None:
        self.make_context, self.files = make_context, tmp_path
        self.day = FIRST
        self.cash = Decimal(0)
        self.shares: dict[str, int] = {}
        self.sold: set[tuple[date, str]] = set()  # a DP charge is one a stock and a day, whichever run sold it
        self.bank = Bank(ISINS)
        last = FIRST + timedelta(weeks=RUNS)
        self.bank._instruments.append(NIFTY)
        for token, name in enumerate(NAMES, start=1):
            closes = [100.0 * (1.003 - 0.0002 * token) ** i for i in range(360)]
            self.bank.add_equity(name, token, closes, end=last)
            if name == "FOX":  # it swings twice as far, so a position in it is half as large
                self.bank.candles[token] = make_candles(closes, end=last, spread=0.02)
        self.bank.list_fund()
        # below its average on the first day, and above it from the second on
        index = make_candles([20_000.0] * 360, end=last)
        for candle in index:
            on = candle["date"].date()
            close = 19_000.0 if FIRST - timedelta(days=7) <= on < FIRST else 21_000.0 if on >= FIRST else 20_000.0
            candle.update(open=close, high=close * 1.01, low=close * 0.99, close=close)
        self.bank.candles[NIFTY.token] = index
        write_portfolio(str(tmp_path / "current_portfolio.csv"), {})

    # -- between runs --------------------------------------------------------
    def moves_money(self, amount: int) -> None:
        """A deposit or a withdrawal of the owner's: a row in the ledger, and the bank's own balance."""
        append_cashflow(str(self.files / "cash_ledger.csv"), self.day, amount, "the owner's")
        self.cash += amount

    def promote(self) -> None:
        shutil.copyfile(self.files / "next_portfolio.csv", self.files / "current_portfolio.csv")

    def next_week(self) -> None:
        self.promote()
        self.day += timedelta(days=7)
        self.bank.next_day()

    # -- a run ---------------------------------------------------------------
    def runs(self, *, hour: int = 10, balance: float | None = None, **overrides):
        """One live run at the day's prices, and the proof that its books are the account's."""
        for token, name in enumerate(NAMES, start=1):
            before = [c["close"] for c in self.bank.candles[token] if c["date"].date() < self.day]
            self.bank.ltps[f"NSE:{name}"] = round(before[-1], 2)
        self.bank.balance = float(self.cash) if balance is None else balance
        self.bank.calls.clear()
        sent_before = len(self.bank.orders)
        filled_before = len(self.bank.executed)
        now = datetime(self.day.year, self.day.month, self.day.day, hour, tzinfo=IST)
        settings: dict[str, Any] = {
            "allow_kite_execution": True,
            "park_cash_in": FUND,
            "starting_cash": 0.0,
            "cut_off_pct": 1.0,
            "hold_cut_off_pct": 1.0,
            "resize_after_days": 0,
            "trim_above_weight": 0.15,
            "fill_timeout_seconds": 10,
            "fill_poll_seconds": 2,
        }
        ctx = self.make_context(self.bank, now=lambda: now, artifacts=True, **(settings | overrides))
        ctx.universe = StaticUniverse(set(NAMES), {name: Listing(isin, "EQ") for name, isin in ISINS.items()})
        run(ctx)

        fills = self.bank.executed[filled_before:]
        self._book(fills)
        assert ctx.portfolio.cash == pytest.approx(float(self.cash), abs=0.005 * len(fills) + 1e-6)
        written = cash_from_cash_ledger(ctx.settings.cash_ledger_file) + trades_cash_delta(
            ctx.settings.trades_ledger_file
        )
        assert written == pytest.approx(float(self.cash), abs=1e-6)  # every row to the paisa
        assert ctx.portfolio.held == self.shares
        assert self.shares == {s: q for s, q in self.bank.total().items() if q}
        assert ctx.portfolio.units == {s: q for s, q in self.shares.items() if s == FUND}
        assert self.cash >= 0 or overrides.get("short")
        # an order in the fund is a LIMIT order, whatever became of the run
        assert all(o.order_type == "LIMIT" and o.limit_price for o in self.bank.orders if o.symbol == FUND)
        self.ctx = ctx
        self.sent = [(o.side, o.symbol, o.quantity) for o in self.bank.orders[sent_before:]]
        return self.sent

    def _book(self, fills: list[tuple[str, str, int, float]]) -> None:
        for symbol, side, qty, price in fills:
            self.cash += booked(symbol, side, qty, price, first_sale=(self.day, symbol) not in self.sold)
            if side == "SELL":
                self.sold.add((self.day, symbol))
            self.shares[symbol] = self.shares.get(symbol, 0) + (qty if side == "BUY" else -qty)
            if not self.shares[symbol]:
                del self.shares[symbol]

    # -- what the run says ---------------------------------------------------
    def table(self, name: str) -> list[dict[str, str]]:
        path = self.ctx.artifacts.path / f"{name}.csv"
        return read_table(path) if path.exists() else []

    def decided(self) -> dict[str, str]:
        return {
            row["symbol"]: row["decision"]
            for row in self.table("candidates")
            if row["decision"] != "SKIP:max_positions"
        }

    def parked(self) -> list[tuple[str, str]]:
        return [(row["purpose"], row["decision"]) for row in self.table("parking")]

    def meta(self) -> dict:
        return json.loads((self.ctx.artifacts.path / "run.json").read_text())


def test_a_year_of_the_account_in_sixteen_weeks(make_context, tmp_path):
    d = Diary(make_context, tmp_path)
    b, sell, purchase = d.bank, "SELL", "BUY"

    # 1. A bear regime: the whole deposit is parked. A unit is expected to take 1,140.79 with charges and cushion, and
    #    87 of them are 99,180.87. They cost 18.59 on top, and 800.54 stays
    d.moves_money(100_000)
    assert d.runs(max_positions=2) == [(purchase, FUND, 87)]
    assert not d.meta()["regime"]["bull"] and d.cash == Decimal("800.54")
    d.next_week()

    # 2. A bull regime, and two purchases with a sale of units before each. 23 ANT at 220.62 are 5,074.26 and 6.03;
    #    four units bring 4,560.00 less 0.17 and the day's one DP charge of 15.34, and leave 264.74. 24 BEE at 208.52
    #    are 5,004.48 and 5.94; five units bring 5,700.00 less 0.21. That leaves 954.11, on a day units were sold
    assert d.runs(max_positions=2) == [(sell, FUND, 4), (purchase, "ANT", 23), (sell, FUND, 5), (purchase, "BEE", 24)]
    assert d.parked() == [("ANT", "SELL"), ("BEE", "SELL"), ("park", "SKIP:sold_today")]
    assert d.cash == Decimal("954.11") and d.shares == {FUND: 78, "ANT": 23, "BEE": 24}
    d.next_week()

    # 3. A withdrawal of 3,000: the ledger is short of 2,045.89, two units bring 2,280.00 less 0.09 and 15.34, and no
    #    stock goes. The bank still has the money: it leaves once the sale has settled
    d.moves_money(-3_000)
    assert d.runs(max_positions=2, balance=float(d.cash) + 3_000) == [(sell, FUND, 2)]
    assert d.parked()[0] == ("withdrawal", "SELL") and d.cash == Decimal("218.68")
    d.next_week()

    # 4. Two of the five units fill and the rest is cancelled: the purchase is cut to what that pays for
    b.script_fills(FUND, ("CANCELLED", 2, PRICE))
    assert d.runs(max_positions=3) == [(sell, FUND, 5), (purchase, "CAT", 12)]
    assert d.parked()[0] == ("CAT", "SELL:partial") and d.shares[FUND] == 74
    [row] = [row for row in d.table("candidates") if row["symbol"] == "CAT"]
    assert (row["qty"], row["target_qty"]) == ("12", "24")
    b.fills.clear()
    d.next_week()

    # 5. An order for units that never ends: no other goes out after it, for units or for a stock they would pay for
    b.script_fills(FUND, ("OPEN", 0, 0.0))
    b.deaf = {FUND}
    assert d.runs(max_positions=4) == [(sell, FUND, 5)]
    assert d.parked() == [("DOG", "SKIP:no_fill:unsettled"), ("park", "SKIP:order_unsettled")]
    assert d.decided()["DOG"] == "SKIP:no_cash" and d.shares[FUND] == 74
    b.fills.clear()
    b.deaf = set()

    # 6. A second run of the day: that order may have filled since, so none goes out
    d.promote()
    assert d.runs(max_positions=4, hour=12) == []
    assert d.meta()["parked"]["doubts"] == {FUND: "orders_today"}
    d.next_week()

    # 7. It did not fill. The purchase is made a week later, and waits for a credit that takes four looks
    b.looks = 3
    assert d.runs(max_positions=4) == [(sell, FUND, 5), (purchase, "DOG", 25)]
    assert [kind for kind, _ in b.calls].count("funds") == 1 + 4  # the comparison's, and these
    b.looks = 0
    d.next_week()

    # 8. A credit that does not come. The cash alone would pay for FOX, and it is not bought either
    d.moves_money(3_000)
    b.never = True
    assert d.runs(max_positions=6) == [(sell, FUND, 2)]
    assert (d.decided()["ELK"], d.decided()["FOX"]) == ("SKIP:not_credited", "SKIP:not_credited")
    [fox] = [row for row in d.table("candidates") if row["symbol"] == "FOX"]
    assert float(fox["est_cost"]) < d.cash and d.parked()[-1] == ("park", "SKIP:not_credited")
    b.never = False
    d.next_week()

    # 9. A credit that covers the first purchase and not the second
    d.moves_money(-5_000)
    b.never_after_a_purchase = True
    assert d.runs(max_positions=6) == [(sell, FUND, 4), (purchase, "ELK", 26), (sell, FUND, 2)]
    assert (d.decided()["ELK"], d.decided()["FOX"]) == ("BUY", "SKIP:not_credited")
    b.never_after_a_purchase = False
    d.next_week()

    # 10. A bid that is infinite is no price: the units count for nothing, and FOX is judged by the cash
    d.moves_money(-2_500)
    b.quote_fund(math.inf, PRICE + 0.01)
    assert d.runs(max_positions=6) == [] and d.decided()["FOX"] == "SKIP:below_min_fraction"
    b.quote_fund(PRICE, PRICE + 0.01)
    d.next_week()

    # 11. A stock's order that is rejected after its units were sold. Its money goes to the next name
    b.script_fills("FOX", ("REJECTED", 0, 0.0))
    assert d.runs(max_positions=6) == [
        (sell, FUND, 2), (purchase, "FOX", 13), (sell, FUND, 2), (purchase, "GNU", 28),
    ]  # fmt: skip
    assert d.decided()["FOX"] == "SKIP:no_fill" and "FOX" not in d.shares and d.shares["GNU"] == 28
    b.fills.clear()
    d.next_week()

    # 12. A stock's order that never ends, with cash left that is worth parking: it may still take that cash
    d.moves_money(25_000)
    b.script_fills("FOX", ("OPEN", 0, 0.0))
    b.deaf = {"FOX"}
    assert d.runs(max_positions=7) == [(purchase, "FOX", 16), (purchase, "HEN", 38)]
    assert d.cash > 10_000 and d.parked() == [("park", "SKIP:order_unsettled")]
    b.fills.clear()
    b.deaf = set()
    d.next_week()

    # 13. It did not fill either: FOX is bought with cash, and what that leaves is parked
    assert d.runs(max_positions=8) == [(purchase, "FOX", 16), (purchase, FUND, 14)]
    assert d.parked() == [("park", "BUY")]
    d.next_week()

    # 14. PARK_CASH_IN=sell: every unit goes, those of last week too, and a purchase is paid from the money
    units = d.shares[FUND]
    assert d.runs(max_positions=9, park_cash_in="sell") == [(sell, FUND, units), (purchase, "IBX", 40)]
    assert d.parked() == [("sell", "SELL")] and FUND not in d.shares
    d.next_week()

    # 15. PARK_CASH_IN=none, and no units: the run is one that knows of no fund
    assert d.runs(max_positions=9, park_cash_in="none") == []
    assert d.table("parking") == [] and "parked" not in d.meta()
    d.next_week()

    # 16. Parked again, and the kill switch the week after sells the stocks and then the units
    [(side, symbol, units)] = d.runs(max_positions=9)
    assert (side, symbol) == (purchase, FUND) and units > 60 and d.parked() == [("park", "BUY")]
    d.next_week()
    sent = d.runs(max_positions=9, kill_switch=True)
    assert [symbol for _, symbol, _ in sent] == [*NAMES, FUND] and sent[-1] == (sell, FUND, units)
    assert d.shares == {} and {side for side, _, _ in sent} == {sell}
