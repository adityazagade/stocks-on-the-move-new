"""What a run does with nothing set about its sizes: ADR-055's three defaults, together.

The rest of the suite names the three values from before that ADR
(``conftest.make_settings``), because most of it was written for the size
rebalance. The tests here leave them to the settings, with ``shipped=True``
or from an environment that says nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import EVEN_WEEK_WEDNESDAY, make_candles, trending_closes
from stocks_on_the_move import backtest as bt
from stocks_on_the_move.broker import Funds
from stocks_on_the_move.ledger import read_state, save_state, write_portfolio
from stocks_on_the_move.outside import write_record
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.settings import Settings, SettingsError
from stocks_on_the_move.universe import StaticUniverse
from test_outside_run import LISTINGS, MEMBERS, on_record
from test_reconcile import DRIFTS, LAST_SESSION, B, bull_market, entry, held, read_table

NAMES = ("risk_factor", "resize_after_days", "trim_above_weight")
SHIPPED = (0.002, 0, 0.15)
OF_BEFORE = {"RISK_FACTOR": "0.001", "RESIZE_AFTER_DAYS": "12", "TRIM_ABOVE_WEIGHT": "0"}


def three(of) -> tuple[float, int, float]:
    return tuple(getattr(of, name) for name in NAMES)


def said(monkeypatch, **values: str) -> Settings:
    for name, value in ({"KITE_API_KEY": "k", "KITE_API_SECRET": "s"} | values).items():
        monkeypatch.setenv(name, value)
    return Settings.from_env()


# ── what is in force ─────────────────────────────────────────────────────
def test_with_nothing_said_the_settings_the_parameters_and_a_replay_have_the_same_three(monkeypatch, make_settings):
    settings = said(monkeypatch)
    assert three(settings) == three(make_settings(shipped=True)) == SHIPPED
    assert three(StrategyParams()) == three(StrategyParams.from_settings(settings)) == SHIPPED
    assert bt.parse_overrides([], StrategyParams.from_settings(settings)) == StrategyParams()
    assert (settings.max_weight, settings.max_positions, settings.min_position_fraction) == (0.10, 25, 0.5)


ALONE = {
    "the old risk": ({"RISK_FACTOR": "0.001"}, (0.001, 0, 0.15)),
    "the old interval": ({"RESIZE_AFTER_DAYS": "12"}, (0.002, 12, 0.15)),
    "no interval": ({"RESIZE_AFTER_DAYS": "0"}, SHIPPED),
    "no limit": ({"TRIM_ABOVE_WEIGHT": "1"}, (0.002, 0, 1)),
    "a cap just under the line": ({"MAX_WEIGHT": "0.1499"}, SHIPPED),
    "all three of before": (OF_BEFORE, (0.001, 12, 0)),
}


@pytest.mark.parametrize(("values", "in_force"), ALONE.values(), ids=ALONE)
def test_what_a_line_alone_does_now(monkeypatch, values, in_force):
    params = bt.parse_overrides([f"{name.lower()}={value}" for name, value in values.items()], StrategyParams())
    assert three(said(monkeypatch, **values)) == three(params) == in_force


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("TRIM_ABOVE_WEIGHT", "0", "RESIZE_AFTER_DAYS=0 with TRIM_ABOVE_WEIGHT=0"),
        ("MAX_WEIGHT", "0.15", "under MAX_WEIGHT .* 0 for no trim, which needs RESIZE_AFTER_DAYS above 0"),
        ("MAX_WEIGHT", "1", "under MAX_WEIGHT .* 0 for no trim, which needs RESIZE_AFTER_DAYS above 0"),
    ],
)
def test_what_a_line_alone_can_no_longer_say(monkeypatch, name, value, message):
    with pytest.raises(SettingsError, match=f"TRIM_ABOVE_WEIGHT: .*{message}"):
        said(monkeypatch, **{name: value})
    with pytest.raises(ValueError, match=message):
        bt.parse_overrides([f"{name.lower()}={value}"], StrategyParams())


# ── whole runs ───────────────────────────────────────────────────────────
def market(wide: str):
    """The five names of a bull market, one of them with twice the range of the others."""
    broker = bull_market(DRIFTS)
    token = next(i.token for i in broker.instruments("NSE") if i.tradingsymbol == wide)
    closes = trending_closes(260, daily=DRIFTS[wide])
    broker.candles[token] = make_candles(closes, end=LAST_SESSION, spread=0.02)
    broker.calls.clear()
    return broker


def by_hand(broker, symbol: str, equity: float) -> int:
    """The target by the book: 0.2% of the equity for each rupee of ATR, and never above a tenth of it."""
    token = next(i.token for i in broker._instruments if i.tradingsymbol == symbol)
    last = broker.candles[token][-21:]
    ranges = [
        max(now["high"] - now["low"], abs(now["high"] - then["close"]), abs(now["low"] - then["close"]))
        for then, now in zip(last, last[1:], strict=False)
    ]
    return int(min(equity * 0.002 / (sum(ranges) / 20), equity * 0.10 / last[-1]["close"]))


@pytest.mark.parametrize("last", ["2026-01-07", None], ids=["a rebalance long ago", "none on record"])
def test_a_run_makes_no_rebalance_trims_what_is_too_much_and_buys_at_the_new_size(make_context, last):
    broker = market(wide="CCC")
    ctx = make_context(broker, artifacts=True, shipped=True, cut_off_pct=0.6)
    ctx.universe = StaticUniverse(DRIFTS)
    if last:
        save_state(ctx.settings.state_file, {"last_resize_date": last})
    write_portfolio(ctx.settings.portfolio_file, {"AAA": 300, "BBB": 1})  # far too much, and far too little

    run(ctx)

    made = {(t["symbol"], t["side"]): t["qty"] for t in ctx.portfolio.trades}
    equity = 100_000 + 300 * broker.ltps["NSE:AAA"] + broker.ltps["NSE:BBB"]
    kept = int(equity * 0.10 / broker.ltps["NSE:AAA"])
    assert made.pop(("AAA", "SELL")) == 300 - kept
    bought = made.pop(("CCC", "BUY"))
    assert not made  # BBB is a share of what it could be, and nothing tops it up
    assert bought == by_hand(broker, "CCC", equity) < 0.09 * equity / broker.ltps["NSE:CCC"]  # the risk sized it

    assert read_table(ctx.artifacts.path / "sizing.csv") == []
    assert {row["symbol"]: row["action"] for row in read_table(ctx.artifacts.path / "trims.csv")} == {
        "AAA": "SELL",
        "BBB": "HOLD",
    }
    said_of_it = json.loads((ctx.artifacts.path / "run.json").read_text())
    assert (said_of_it["resize_performed"], said_of_it["last_resize_date_after"]) == (False, last)
    assert read_state(ctx.settings.state_file) == ({"last_resize_date": last} if last else {})


def test_a_forced_rebalance_brings_a_small_holding_to_the_new_size(make_context):
    broker = market(wide="CCC")
    ctx = make_context(broker, artifacts=True, shipped=True, cut_off_pct=0.6, force_resize=True)
    ctx.universe = StaticUniverse(DRIFTS)
    write_portfolio(ctx.settings.portfolio_file, {"BBB": 1})
    run(ctx)
    equity = 100_000 + broker.ltps["NSE:BBB"]
    assert ctx.portfolio.positions["BBB"] == by_hand(broker, "BBB", equity)
    assert read_state(ctx.settings.state_file)["last_resize_date"] == EVEN_WEEK_WEDNESDAY.date().isoformat()


def test_an_account_with_nothing_of_the_strategys_and_a_share_of_the_owners_buys_beside_it(make_context):
    broker = market(wide="AAA")
    broker.set_account([held("BBB", 4_321, isin=B)], Funds(None, None, None, 100_000.0))  # worth far more than the cash
    ctx = make_context(broker, artifacts=True, shipped=True, cut_off_pct=0.6, allow_kite_execution=True)
    ctx.universe = StaticUniverse(MEMBERS, LISTINGS)
    write_record(Path(ctx.settings.outside_holdings_file), on_record((B, "BBB")))

    run(ctx)

    assert (entry(ctx)["causes"], entry(ctx)["outside"]) == ([], 1)
    sent = {order.symbol: (order.side, order.quantity) for order in broker.orders}
    assert sent["AAA"] == ("BUY", by_hand(broker, "AAA", 100_000.0))  # the cash is the whole of the equity
    assert set(sent) == {"AAA", "CCC"} and sent["CCC"][0] == "BUY"
    decisions = {row["symbol"]: row["decision"] for row in read_table(ctx.artifacts.path / "candidates.csv")}
    assert decisions["BBB"] == "SKIP:outside_portfolio"
    assert read_table(ctx.artifacts.path / "trims.csv") == read_table(ctx.artifacts.path / "sizing.csv") == []
