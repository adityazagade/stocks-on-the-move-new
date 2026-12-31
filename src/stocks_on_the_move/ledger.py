"""Five of the six state files: the portfolio before and after, the two ledgers, the state (ADR-020, ADR-029, ADR-043).

Cash is never stored; it is reconstructed from the ledgers on every run. A
trade reaches the ledger only through ``record_trade``. The sixth is the
record of what is not the strategy's, in ``outside.py`` (ADR-053).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from stocks_on_the_move.charges import buy_cost, charges, sell_proceeds
from stocks_on_the_move.context import RunContext
from stocks_on_the_move.files import read_regular, write_atomically

logger = logging.getLogger(__name__)


TRADE_COLUMNS = ["timestamp", "side", "symbol", "qty", "price", "fees_pct", "slippage_pct", "cash_delta"]


def read_portfolio(path: str) -> dict[str, int]:
    """Read SYMBOL,QUANTITY rows from CSV into a dict."""
    pf: dict[str, int] = {}
    if os.path.isfile(path):
        with open(path, newline="") as f:
            for sym, qty in csv.reader(f):
                try:
                    pf[sym.strip().upper()] = int(qty)
                except ValueError:
                    logger.warning("Invalid line in %s: %s,%s", path, sym, qty)
    logger.info("Portfolio loaded – %d positions", len(pf))
    return pf


def _ensure_parent(path: str) -> None:
    """Create the directory a state file is written to; a fresh checkout has no runs/ yet (ADR-029)."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def write_portfolio(path: str, pf: dict[str, int]) -> None:
    """Write the portfolio dict back to CSV (sorted for determinism), whole or not at all.

    A run that parks its cash writes the file twice, and the second write
    must not cost the first one's stocks (ADR-056).
    """
    _ensure_parent(path)
    text = io.StringIO(newline="")
    csv.writer(text).writerows(sorted(pf.items()))
    write_atomically(Path(os.path.realpath(path)), text.getvalue(), newline="")
    logger.info("Portfolio written → %s (%d lines)", path, len(pf))


# Ledgers ------------------------------------------------------------------
def _ensure_csv(path: str, header: list[str]) -> None:
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        _ensure_parent(path)
        with open(path, "w", newline="") as f:
            csv.writer(f).writerow(header)


def _append_row(path: str, row: Sequence[Any]) -> None:
    with open(path, "a", newline="") as f:
        csv.writer(f).writerow(row)


def append_cashflow(path: str, day: date, amount: float, note: str) -> None:
    """Append one dated deposit (+) or withdrawal (-) row; ENV_CASHFLOW and the console's form share it (ADR-031)."""
    _ensure_csv(path, ["date", "amount", "note"])
    _append_row(path, [day.isoformat(), f"{amount:.2f}", note])


def append_env_cashflow_if_any(ctx: RunContext) -> None:
    """If ENV_CASHFLOW!=0, append a dated row to cash ledger for today."""
    s = ctx.settings
    if abs(s.env_cashflow) < 1e-9:
        return
    append_cashflow(s.cash_ledger_file, ctx.now().date(), s.env_cashflow, s.cashflow_note)
    logger.info("Applied ENV_CASHFLOW: %+.2f (%s)", s.env_cashflow, s.cashflow_note)


def cash_from_cash_ledger(path: str) -> float:
    """Sum deposits/withdrawals from cash ledger."""
    if not os.path.isfile(path):
        return 0.0
    total = 0.0
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            try:
                total += float(row.get("amount", "0").strip())
            except Exception:
                continue
    return total


def trades_cash_delta(path: str) -> float:
    """Sum cash impact from the trades ledger (already net of fees/slippage)."""
    if not os.path.isfile(path):
        return 0.0
    total = 0.0
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            try:
                total += float(row.get("cash_delta", "0").strip())
            except Exception:
                continue
    return total


def init_cash_balance(ctx: RunContext) -> float:
    """Reconstruct the cash for this run from the ledgers and store it on the portfolio."""
    s = ctx.settings
    if s.plan_only:  # a plan counts the cash flow and writes nothing (ADR-022)
        if abs(s.env_cashflow) >= 1e-9:
            logger.info("PLAN ONLY – ENV_CASHFLOW %+.2f counted, not written", s.env_cashflow)
        ledger = cash_from_cash_ledger(s.cash_ledger_file) + s.env_cashflow
    else:
        _ensure_csv(s.cash_ledger_file, ["date", "amount", "note"])
        _ensure_csv(s.trades_ledger_file, TRADE_COLUMNS)
        append_env_cashflow_if_any(ctx)
        ledger = cash_from_cash_ledger(s.cash_ledger_file)
    trades = trades_cash_delta(s.trades_ledger_file)
    ctx.portfolio.cash = s.starting_cash + ledger + trades
    logger.info(
        "Cash reconstructed: START=%.2f, ledger=%.2f, trades=%.2f → CASH=%.2f",
        s.starting_cash,
        ledger,
        trades,
        ctx.portfolio.cash,
    )
    return ctx.portfolio.cash


def read_booked_today(ctx: RunContext, on: date | None = None) -> dict[str, set[str]]:
    """The sides booked for each stock on the run's date, read now and kept nowhere.

    The ledger's rows of that date, then this run's; a plan writes no row
    and is counted all the same. The date is the run's, in IST, against the
    date each row's timestamp starts with. The comparison with the broker
    reads the day's trades through this (ADR-042), so that looking does not
    fix the moment at which the run's own record is taken; it names the
    date, ``on``, the one the run started on.
    """
    day = (on if on is not None else ctx.now().date()).isoformat()
    rows: list[dict[str, Any]] = []
    path = ctx.settings.trades_ledger_file
    if os.path.isfile(path):
        with open(path, newline="") as f:
            rows.extend(csv.DictReader(f))
    booked: dict[str, set[str]] = {}
    for row in (*rows, *ctx.portfolio.trades):
        if str(row.get("timestamp") or "")[:10] == day:
            booked.setdefault(str(row.get("symbol") or "").upper(), set()).add(str(row.get("side") or "").upper())
    return booked


def booked_today(ctx: RunContext) -> dict[str, set[str]]:
    """The sides booked for each stock on the run's date: the ledger's rows of that date, then this run's.

    Read from the ledger once a run, the first time a step asks, and kept
    on the portfolio, where ``record_trade`` adds each row it books.
    """
    pf = ctx.portfolio
    if pf.booked_today is None:
        pf.booked_today = read_booked_today(ctx)
    return pf.booked_today


def sides_today(ctx: RunContext, symbol: str) -> set[str]:
    """The sides booked for the stock on the run's date, under its symbol or one it was carried from.

    A holding the comparison followed to another series this run (ADR-042)
    is the stock it was, so a trade booked earlier today under the symbol it
    left counts as its own. The ledger's rows stay as they were booked.
    """
    booked = booked_today(ctx)
    symbol = symbol.upper()
    sides: set[str] = set()
    for name in (symbol, *ctx.portfolio.followed.get(symbol, ())):
        sides |= booked.get(name, set())
    return sides


def sold_today(ctx: RunContext, symbol: str) -> bool:
    """Whether a sale of the stock is booked on the run's date, so that its DP charge is paid (ADR-040)."""
    return "SELL" in sides_today(ctx, symbol)


def record_trade(
    ctx: RunContext, side: str, symbol: str, qty: int, price: float, slippage_pct: float | None = None
) -> float:
    """Write a trade to the trades ledger and return its cash delta (positive when cash increases).

    The portfolio is not touched here; ``Portfolio.apply`` takes the delta
    (ADR-022). In plan mode the row goes to this run's table only, never to
    the ledger file. ``slippage_pct`` is the rate a fill named for itself,
    which only the backtest's fills do (ADR-038); ``None`` books as always.

    Under ``CHARGE_MODEL=schedule`` the row books the broker's charges on a
    delivery trade, the DP charge on a stock's first sale of the date, and
    ``fees_pct`` holds those charges over the row's value; a liquid fund's
    row has no STT (ADR-056). Under ``flat`` it
    books ``FEES_PCT``, as every row did before (ADR-040). ``cash_delta`` is
    the authority either way: cash is its sum. A stock booked on both sides
    of one date is a round trip the broker charges otherwise, and a WARNING
    says so.
    """
    s = ctx.settings
    if qty <= 0 or price <= 0:
        return 0.0
    side = side.upper()
    # A paper price is the price seen, so the slippage estimate applies; a live fill's average
    # price already contains whatever slippage there was (ADR-019). Fees sit outside both.
    slippage = s.slippage_pct if ctx.paper else 0.0
    if slippage_pct is not None:  # the fill named its own rate: it stands in for the estimate, never beside it
        slippage = slippage_pct
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    symbol = symbol.upper()
    sides = sides_today(ctx, symbol)
    dp_due = side == "SELL" and "SELL" not in sides  # once for a stock and a date, whatever the orders (ADR-040)
    if side == "BUY":
        cash_delta = -buy_cost(s, price, qty, slippage, symbol=symbol)
    else:
        cash_delta = sell_proceeds(s, price, qty, slippage, dp_due=dp_due, symbol=symbol)
    if s.charge_model == "flat":
        fees = f"{s.fees_pct:.6f}"
    else:  # the row's own charges over its value; ten decimals give the rupees back to the paisa
        fees = f"{charges(side, qty * price, dp_due=dp_due, symbol=symbol) / (qty * price):.10f}"
    if ("SELL" if side == "BUY" else "BUY") in sides:
        logger.warning(
            "%s is bought and sold on %s: the broker charges a same-day round trip as intraday, "
            "and the ledger books delivery charges (ADR-040)",
            symbol,
            ctx.now().date().isoformat(),
        )
    booked_today(ctx).setdefault(symbol, set()).add(side)
    values = [
        ctx.now().isoformat(timespec="seconds"),
        side,
        symbol,
        qty,
        f"{price:.4f}",
        fees,
        f"{slippage:.6f}",
        f"{cash_delta:.2f}",
    ]
    if not s.plan_only:
        _append_row(s.trades_ledger_file, values)
    ctx.portfolio.trades.append(dict(zip(TRADE_COLUMNS, values, strict=True)))
    ctx.artifacts.write_table("trades", TRADE_COLUMNS, ctx.portfolio.trades)
    return cash_delta


# ── the strategy's own state (ADR-043) ───────────────────────────────────
OUTSIDE_MARK = "outside_record"  # there once a record of outside holdings was made, and for good (ADR-053)


def read_state(path: str) -> dict[str, Any]:
    """``strategy_state.json`` as a dict, empty when nothing is there; an error for one that cannot be read so."""
    try:
        state = json.loads(read_regular(Path(path), through_links=True))
    except FileNotFoundError:
        if os.path.islink(path):  # a link to what is not there now: that is no answer
            raise
        return {}
    if not isinstance(state, dict):
        raise ValueError("not an object")
    return state


def load_state(path: str) -> dict[str, Any]:
    """``read_state``, and empty with a WARNING when the file is unreadable: what a rebalance's date is read with."""
    try:
        return read_state(path)
    except (OSError, ValueError, RecursionError) as exc:
        logger.warning("Ignoring the state file %s: %s", path, exc)
        return {}


def save_state(path: str, state: dict[str, Any]) -> None:
    """Write the state whole and rename it into place: a mark in it must not be lost to a write cut short (ADR-053)."""
    _ensure_parent(path)
    write_atomically(Path(os.path.realpath(path)), json.dumps(state, indent=2, sort_keys=True) + "\n")


def save_resize_date(ctx: RunContext, day: date) -> bool:
    """Record a rebalance, before it is made, with everything else the state has; whether it was recorded.

    The mark is kept, and set where there is a record without one
    (ADR-053). The state is read again to be written, and strictly. One
    that cannot be read may have the mark, so nothing is written over it
    unless a record says that the mark is there, and then only over a file
    whose text is at fault. A rebalance that cannot be recorded would be
    made again on the next run, so the caller makes none.
    """
    s = ctx.settings
    recorded = os.path.lexists(s.outside_holdings_file)
    try:
        state = read_state(s.state_file)
    except (OSError, ValueError, RecursionError) as exc:
        if isinstance(exc, OSError) or not recorded:
            why = type(exc).__name__
            logger.error("No size rebalance: %s could not be read to record it (%s)", s.state_file, why)
            return False
        state = {}
    mark = {OUTSIDE_MARK: True} if recorded else {}
    save_state(s.state_file, {**state, **mark, "last_resize_date": day.isoformat()})
    return True


def last_resize_date(state: dict[str, Any]) -> date | None:
    """The date of the last size rebalance the state records, or ``None``."""
    raw = state.get("last_resize_date")
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        logger.warning("Ignoring last_resize_date %r: not a date", raw)
        return None
