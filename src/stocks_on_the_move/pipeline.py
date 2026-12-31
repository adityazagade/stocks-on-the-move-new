"""The weekly routine, step by step (ADR-020, ADR-021, ADR-022).

``run(ctx)`` is steps 2 to 12 over an assembled ``RunContext``. Each step
decides through the pure rules into ``TradeIntent``s, hands each to
``execution.trade``, which runs it through the context's executor and books
what filled, and writes its table through the context's artifacts. Cash flows
through the run in order: a step decides on the portfolio the previous step's
fills left. ``gather_snapshots`` reads the candle store for a run, through
``context.take_snapshot``, the one place that does.
``main()`` in ``momentum.py`` builds the context and calls ``run``.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from stocks_on_the_move.broker import Instrument, describe
from stocks_on_the_move.candles import NoAnswerError, last_day
from stocks_on_the_move.charges import described, rate
from stocks_on_the_move.context import (
    Fill,
    RunContext,
    TradeIntent,
    build_token_cache,
    filled_qty,
    strategy_params,
    take_snapshot,
    token_of,
)
from stocks_on_the_move.execution import (
    gross_cost_for_buy,
    held_prices,
    last_close_for,
    live_value,
    ltp_map,
    outcome_for,
    ownership_refusal,
    price_for,
    quantity_to_raise,
    trade,
    worth,
    write_orders,
)
from stocks_on_the_move.funds import fund_of
from stocks_on_the_move.indicators import Snapshot, SnapshotError
from stocks_on_the_move.ledger import (
    TRADE_COLUMNS,
    init_cash_balance,
    last_resize_date,
    load_state,
    read_portfolio,
    save_resize_date,
    sold_today,
    write_portfolio,
)
from stocks_on_the_move.outside import beside_the_command
from stocks_on_the_move.outside import needed as needed_record
from stocks_on_the_move.ownership import ownership_of
from stocks_on_the_move.params import StrategyParams
from stocks_on_the_move.parking import buy, covered, order_open, park_cash, raise_cash, sell_all, spendable
from stocks_on_the_move.parking import record as record_parking
from stocks_on_the_move.parking import start as start_parking
from stocks_on_the_move.reconcile import read_account, read_listings, unsettled_orders
from stocks_on_the_move.reconcile import report as report_account
from stocks_on_the_move.reporting import (
    CANDIDATE_COLUMNS,
    EXIT_COLUMNS,
    RANKING_COLUMNS,
    SIZING_COLUMNS,
    TRIM_COLUMNS,
    UNIVERSE_COLUMNS,
    ranking_rows,
)
from stocks_on_the_move.rules import (
    Evaluation,
    ExitCheck,
    RankItem,
    Regime,
    RegimeReadError,
    Sizing,
    Unplaced,
    by_turnover,
    evaluate,
    exit_check,
    left_out,
    missing_closes,
    most_traded,
    rank,
    regime,
    size,
    stop_disqualification,
    unplaced,
    unrankable,
)
from stocks_on_the_move.universe import NO_BANDS, NseArchives, NsePriceBands, PriceBands, get_universe

logger = logging.getLogger(__name__)


def price_bands(ctx: RunContext) -> PriceBands:
    """The run's price bands: what ``run`` resolved or a test injected; permissive before either (ADR-034)."""
    return ctx.bands if ctx.bands is not None else NO_BANDS


# ── gathering: the one place the candle store is read (ADR-021) ──────────
PROGRESS_EVERY = timedelta(seconds=60)  # how often a long gathering says how far it has got


def gather_snapshots(ctx: RunContext, instruments: Iterable[Instrument]) -> None:
    """One candle read and one ``Snapshot`` per instrument and per holding, into ``ctx.snapshots``.

    Symbols already gathered are left alone, so a step may call this with no
    instruments to be sure its holdings are covered. A fetch or a build that
    throws becomes a failed snapshot with the error on it, and a WARNING
    (``take_snapshot``). A long gathering says how far it has got once a
    minute: the download writes nothing else, and a log that stays silent
    reads as a dead run.
    """
    wanted: dict[str, int | None] = {i.tradingsymbol: i.token for i in instruments}
    for sym in ctx.portfolio.held:  # a liquid fund's candles too, for its last close and nothing else (ADR-056)
        wanted.setdefault(sym, None)
    todo = [(sym, tok) for sym, tok in wanted.items() if sym not in ctx.snapshots]
    last_said = ctx.now()
    for done, (sym, tok) in enumerate(todo):
        if ctx.now() - last_said >= PROGRESS_EVERY:
            logger.info("Candles: %d of %d names read", done, len(todo))
            last_said = ctx.now()
        take_snapshot(ctx, sym, tok)


# ── the regime's index read: believed only when it passes four checks (ADR-041) ──
# The last index candle may be dated this many days before the run's date. The longest gap between two
# NSE sessions since 2008 is 6 days; a file left from the week before is at least 8 behind.
REGIME_MAX_AGE_DAYS = 7


@dataclass(frozen=True)
class IndexRead:
    """What step 5 decided the regime on: ``run.json`` records the regime with the frame's size and last date."""

    trend: Regime
    rows: int
    last_candle: date


def index_snapshot(ctx: RunContext) -> tuple[Snapshot, date | None]:
    """The regime index's snapshot over its own, longer window, and the date of its last candle (ADR-041).

    The read asks for more candles than the average needs, so that a year's holidays cannot leave the
    frame short. And it must be answered: a cached file Kite gave nothing new for is refused here, where
    a stock's would be served.
    """
    params = strategy_params(ctx)
    tok = token_of(ctx)
    try:
        frame = ctx.candles.get(tok, params.regime_history_days, must_answer=True)
    except NoAnswerError as exc:
        raise RegimeReadError("answered", str(exc)) from exc
    return Snapshot.from_candles(ctx.settings.index_symbol, tok, frame, params), last_day(frame)


def index_regime(ctx: RunContext) -> IndexRead:
    """Step 5: the regime, from an index read that is answered, enough, complete and recent (ADR-041).

    A read that fails a check raises ``RegimeReadError`` after one ERROR line that names the check and
    says what was read, and the run ends there. Nothing has been ranked yet, so nothing is bought or sold
    on a regime nobody can vouch for. A fetch that raises is the broker's own error and passes through.
    """
    params = strategy_params(ctx)
    read = ""  # what the read held, for the line that refuses it; stays empty when nothing was served
    try:
        snapshot, last = index_snapshot(ctx)
        read = f" (candles: {snapshot.rows}, last candle: {last}, closes missing: {missing_closes(snapshot, params)})"
        trend = regime(snapshot, params)
        run_date = ctx.now().date()
        if last is None or (run_date - last).days > REGIME_MAX_AGE_DAYS:
            raise RegimeReadError(
                "recent",
                f"the last index candle is dated {last}, "
                f"more than {REGIME_MAX_AGE_DAYS} days before the run's date, {run_date}",
            )
        return IndexRead(trend, snapshot.rows, last)
    except RegimeReadError as exc:
        logger.error("Index read refused on the '%s' check: %s%s", exc.check, exc, read)
        raise


def rank_step(ctx: RunContext, universe: list[Instrument]) -> list[RankItem]:
    """Step 6: gather, evaluate every instrument into universe.csv, rank, write ranking.csv (ADR-033).

    ``universe.csv`` gives every name its turnover and its place by it (ADR-044). With ``UNIVERSE_MOST_TRADED``
    set, only that many names by turnover are ranked, and the holdings the ranking does not hold go to
    ``ctx.unplaced``, which steps 7, 8 and 9 read.

    The ranking holds what ``rank_scope`` asks for — the qualified names, or
    every name that has a score with its qualification beside it — followed by
    the names with no score at all, listed but never placed.
    """
    params = strategy_params(ctx)
    bands = price_bands(ctx)
    gather_snapshots(ctx, universe)
    evaluations = by_turnover(evaluate(ctx.snapshots[i.tradingsymbol], params, bands) for i in universe)
    evaluations = most_traded(evaluations, params)
    ctx.artifacts.write_table("universe", UNIVERSE_COLUMNS, [e.row() for e in evaluations])
    ranks = rank(evaluations, params)
    held = ctx.portfolio.positions
    ctx.unplaced = unplaced(evaluations, ranks, held, params)
    ctx.artifacts.write_table(
        "ranking", RANKING_COLUMNS, ranking_rows(ranks, held, unrankable(evaluations), ctx.unplaced.values())
    )
    ctx.artifacts.record(ranked_count=len(ranks))
    buyable = sum(1 for r in ranks if r.qualified)
    logger.info("Ranked universe: %d symbols, %d of them buyable", len(ranks), buyable)
    if params.universe_most_traded:
        _log_most_traded(ctx, evaluations, params)
    elif ctx.settings.use_full_nifty_universe and ctx.settings.allow_kite_execution:  # a live run or a plan of one
        logger.warning(
            "UNIVERSE_MOST_TRADED is 0 on the whole exchange: no entry filter looks at how much a name trades (ADR-052)"
        )
    return ranks


def _log_most_traded(ctx: RunContext, evaluations: Sequence[Evaluation], params: StrategyParams) -> None:
    """The one line on the most-traded universe: its size, what its last name trades, the holdings kept outside it."""
    traded = [
        e.turnover
        for e in evaluations
        if e.turnover is not None and left_out(e.turnover_rank, ctx.snapshots[e.symbol].last, params) is None
    ]
    kept = [symbol for symbol, out in ctx.unplaced.items() if out.kept is not None]
    logger.info(
        "Most traded: %d of the first %d names by turnover, the last at Rs %.2f crore a day; kept outside them: %s",
        len(traded),
        params.universe_most_traded,
        min(traded, default=0.0) / 1e7,
        ", ".join(kept) or "none",
    )


def size_for(ctx: RunContext, sym: str, account_equity: float) -> Sizing:
    """The ATR size for a gathered symbol; raises like ``size`` does, or when nothing was gathered."""
    snap = ctx.snapshots.get(sym)
    if snap is None:
        raise LookupError(f"no snapshot for {sym}")
    return size(snap, account_equity, strategy_params(ctx))


def _describe(exc: BaseException) -> str:
    """A sizing error for its log line: what the failed snapshot kept of its cause, or the error's description."""
    return str(exc) if isinstance(exc, SnapshotError) else describe(exc)


def _reference(snap: Snapshot | None) -> float:
    """The candle close a decision was made at; ``nan`` when the step had none."""
    return snap.last if snap is not None and not math.isnan(snap.last) else math.nan


# ── 7 ▸ exits ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class ExitDecision:
    """One holding's verdict at step 7: the rules that fired and the sell they imply, if any.

    ``ranked`` is what it was judged on: its place in the ranking, or the score of a holding kept outside the
    most-traded names, which has none (ADR-044).
    """

    symbol: str
    qty: int
    ranked: RankItem | None
    pct_rank: float
    check: ExitCheck
    intent: TradeIntent | None


def decide_exits(
    positions: dict[str, int],
    ranks: list[RankItem],
    snapshots: dict[str, Snapshot],
    params: StrategyParams,
    unplaced: Mapping[str, Unplaced] | None = None,
) -> list[ExitDecision]:
    """Step 7's decisions, pure: every holding against the exit rules (ADR-022).

    ``unplaced`` is what the rank step found of the holdings the ranking does not hold, with the most-traded
    universe on (ADR-044). One it kept is judged at its own percentile; one beyond the hold rank is sold as
    ``unranked:turnover``.
    """
    idx = {r.symbol: i for i, r in enumerate(ranks)}
    rmap = {r.symbol: r for r in ranks}
    total = len(ranks)
    decisions: list[ExitDecision] = []
    for sym, qty in positions.items():
        ranked = rmap.get(sym)
        pct = (idx[sym] + 1) / total if sym in idx else 1.0
        snap = snapshots.get(sym)
        cause = None
        out = (unplaced or {}).get(sym)
        if ranked is None and out is not None and out.kept is not None:
            ranked = out.kept
            pct = 1.0 if out.pct_rank is None else out.pct_rank
        elif ranked is None and out is not None and out.reason == "turnover":
            cause = out.reason
        elif ranked is None and snap is not None:  # say which filter dropped a held name (ADR-025)
            cause = evaluate(snap, params).reason or "not_in_universe"
        check = exit_check(snap, ranked, pct, params, unranked_cause=cause)
        intent = None
        if check.sell:
            intent = TradeIntent(sym, "SELL", qty, "exit:" + ";".join(check.reasons), _reference(snap))
        decisions.append(ExitDecision(sym, qty, ranked, pct, check, intent))
    return decisions


def prune_portfolio(ctx: RunContext, ranks: list[RankItem]) -> None:
    """Sell names that violate exit rules; every holding's verdict goes to exits.csv. Guarded against empty ranking.

    A holding whose price band is below ``MIN_PRICE_BAND_PCT`` is held like
    any other — it trades only in periodic call auctions, which no order from
    here can reach — but it is named in a WARNING, in the ``band`` column and
    under ``stranded`` in ``run.json``, because its exit is by hand (ADR-034).
    """
    if not ranks:
        logger.warning("Ranking empty – skipping prune to avoid accidental liquidation")
        ctx.artifacts.write_table("exits", EXIT_COLUMNS, [])
        return

    pf = ctx.portfolio
    params = strategy_params(ctx)
    bands = price_bands(ctx)
    gather_snapshots(ctx, ())  # the run's rank step covered these; a direct call gets them here
    idx = {r.symbol: i for i, r in enumerate(ranks)}
    rows: list[dict[str, Any]] = []
    stranded: dict[str, float] = {}
    for d in decide_exits(dict(pf.positions), ranks, ctx.snapshots, params, ctx.unplaced):
        band = bands.band_of(d.symbol)
        if band is not None and params.min_price_band_pct > 0 and band < params.min_price_band_pct:
            stranded[d.symbol] = band
            logger.warning(
                "%s is held at a %g%% price band, below MIN_PRICE_BAND_PCT=%g: it trades only in periodic call "
                "auctions, which this run cannot reach; any exit is by hand (ADR-034)",
                d.symbol,
                band,
                params.min_price_band_pct,
            )
        decision = "HOLD"
        price: float | None = None
        if d.intent is not None:
            fill = trade(ctx, d.intent, exit=True)  # even a partial exit bars a buy-back this run
            decision = outcome_for(ctx, d.intent, fill)
            if fill is None:  # nothing was sent, so nothing changes (ADR-017)
                logger.warning(
                    "%s: exit wanted (%s) and not sent (%s); the holding stays",
                    d.symbol,
                    ";".join(d.check.reasons),
                    decision.removeprefix("SKIP:"),
                )
            price = fill.price if fill is not None and fill.filled > 0 else None
        rows.append(
            {
                "symbol": d.symbol,
                "qty": d.qty,
                "rank": idx[d.symbol] + 1 if d.symbol in idx else None,
                "pct_rank": d.pct_rank,
                "close": d.ranked.close if d.ranked else None,
                "ma100": d.ranked.ma100 if d.ranked else None,
                "band": band,
                "stop_level": d.check.stop_level,
                "reasons": ";".join(d.check.reasons),
                "decision": decision,
                "price": price,
            }
        )
    ctx.artifacts.write_table("exits", EXIT_COLUMNS, rows)
    ctx.artifacts.record(stranded=stranded)


# ── 9 ▸ size rebalance ───────────────────────────────────────────────────
def resize_positions(
    ctx: RunContext, bull: bool, ranks: Sequence[RankItem] = (), held_back: Sequence[str] = ()
) -> None:
    """Rebalance sizes toward ATR targets when the last rebalance is old enough (ADR-043); verdicts go to sizing.csv.

    Due when ``strategy_state.json`` records no rebalance, or one at least
    ``resize_after_days`` before the run date, or when ``FORCE_RESIZE`` is set.
    With ``resize_after_days`` at 0 the rebalance is off, whatever the file
    says, and only ``FORCE_RESIZE`` makes one. The date is written back when
    a rebalance was performed, trades or not; a plan reads it and leaves it
    alone.

    An increase into a name the entry filters refuse is skipped — new money
    at new risk is what those filters decide — and a decrease always goes
    (ADR-034). With the most-traded universe on, so is an increase of any
    holding the ranking does not hold, under the reason ``universe.csv``
    gives it (ADR-044). With it off, a holding outside the ranking is still
    not increased below its trailing stop or without one: an empty ranking
    says nothing of it (ADR-046). Nor is a holding this run tried to exit
    increased, whatever became of the exit's order: refused, unfilled or
    filled in part, the run wanted it closed (ADR-047). Nor one with a sale
    booked on the run's date, by this run or an earlier one of the day: the
    withdrawal sale of step 8 is the case, and buying it back pays two sets
    of charges and intraday brokerage (ADR-048). Nor one the run keeps but
    would not buy, ranked beyond the entry cut-off and within the wider one
    for a holding: it reads ``SKIP:beyond_cutoff`` (ADR-045).

    ``held_back`` is what the comparison with the broker found that holds
    back this run's buys (ADR-042). With a cause in it an increase that
    every other rule let through is not sent and reads ``SKIP:reconcile``;
    a decrease goes, as it does in a bear regime.

    What an increase may cost is the cash and what the units of a liquid
    fund would bring, which are sold for it once every test is passed
    (ADR-056).
    """
    pf = ctx.portfolio
    s = ctx.settings
    params = strategy_params(ctx)
    today = ctx.now().date()
    state = load_state(s.state_file)
    last = last_resize_date(state)
    since = (today - last).days if last is not None else None
    ctx.artifacts.record(last_resize_date_before=last.isoformat() if last else None)
    off = params.resize_after_days == 0
    if (off or (since is not None and since < params.resize_after_days)) and not s.force_resize:
        if off:
            logger.info("Size rebalance off (RESIZE_AFTER_DAYS=0; last on %s)", last or "no date")
        else:
            logger.info(
                "Size rebalance skipped (last on %s, %d days ago; due after %d)", last, since, params.resize_after_days
            )
        ctx.artifacts.write_table("sizing", SIZING_COLUMNS, [])
        ctx.artifacts.record(resize_performed=False, last_resize_date_after=last.isoformat() if last else None)
        return
    if not s.plan_only and not save_resize_date(ctx, today):  # not recorded, so not made (ADR-053)
        ctx.artifacts.write_table("sizing", SIZING_COLUMNS, [])
        ctx.artifacts.record(resize_performed=False, last_resize_date_after=last.isoformat() if last else None)
        return
    ctx.artifacts.record(resize_performed=True, last_resize_date_after=today.isoformat())
    gather_snapshots(ctx, ())

    account_equity = pf.cash + live_value(ctx, last_close=True)  # a holding without a quote at its last close (ADR-042)

    rows: dict[str, dict[str, Any]] = {}
    sells: list[TradeIntent] = []
    buys: list[TradeIntent] = []
    for sym, qty in pf.positions.items():
        try:
            sizing = size_for(ctx, sym, account_equity)
        except Exception as exc:
            logger.warning("size calc error %s – %s", sym, _describe(exc))
            rows[sym] = {"symbol": sym, "qty": qty, "action": "SKIP:size_error"}
            continue
        diff = sizing.target_qty - qty
        rows[sym] = {
            "symbol": sym,
            "qty": qty,
            "price": sizing.price,
            "atr": sizing.atr,
            "risk_qty": sizing.risk_qty,
            "cap_qty": sizing.cap_qty,
            "target_qty": sizing.target_qty,
            "delta": diff,
            "action": "BUY" if diff > 0 else "SELL" if diff < 0 else "HOLD",
        }
        if diff > 0:
            buys.append(TradeIntent(sym, "BUY", diff, "resize", sizing.price))
        elif diff < 0:
            sells.append(TradeIntent(sym, "SELL", -diff, "resize", sizing.price))

    # 1️⃣ sell downs first
    for intent in sells:
        fill = trade(ctx, intent)  # the quantity moves by what filled, or not at all (ADR-017, ADR-019)
        rows[intent.symbol]["action"] = outcome_for(ctx, intent, fill)

    if not bull or (pf.cash <= 0 and spendable(ctx) <= 0):
        for intent in buys:
            rows[intent.symbol]["action"] = "SKIP:bear" if not bull else "SKIP:no_cash"
        ctx.artifacts.write_table("sizing", SIZING_COLUMNS, rows.values())
        return

    disqualified = {r.symbol: r.reason for r in ranks if not r.qualified}
    if params.universe_most_traded:  # no new money into a holding the ranking does not hold, whatever keeps it out
        placed = {r.symbol for r in ranks}
        for sym in pf.positions.keys() - placed:
            disqualified[sym] = ctx.unplaced[sym].reason if sym in ctx.unplaced else "not_in_universe"
    exit_wanted = {i.symbol for i, _ in pf.intents if i.reason.startswith("exit:")}  # step 7's intents, filled or not
    beyond = {r.symbol for place, r in enumerate(ranks, start=1) if place / len(ranks) > params.cut_off_pct}
    prices = ltp_map(ctx.broker, [i.symbol for i in buys]) if buys else {}
    for intent in buys:
        if intent.symbol in disqualified:  # new money into a name the entry filters refuse (ADR-034)
            rows[intent.symbol]["action"] = f"SKIP:disqualified:{disqualified[intent.symbol]}"
            continue
        price = prices.get(intent.symbol, 0.0)
        need = gross_cost_for_buy(ctx.settings, price, intent.quantity)
        if need > pf.cash + 1e-6 and need > spendable(ctx) + 1e-6:
            rows[intent.symbol]["action"] = "SKIP:no_cash"
            continue
        if intent.symbol in exit_wanted:  # the run does not add to what it tried to close (ADR-047)
            rows[intent.symbol]["action"] = "SKIP:exit_wanted"
            continue
        if sold_today(ctx, intent.symbol):  # no buy of a name with a sale booked today (ADR-048)
            rows[intent.symbol]["action"] = "SKIP:sold_today"
            continue
        # a ranked name has passed this with the entry filters; one the ranking does not hold is asked here (ADR-046)
        if (reason := stop_disqualification(ctx.snapshots.get(intent.symbol), params)) is not None:
            rows[intent.symbol]["action"] = f"SKIP:disqualified:{reason}"
            continue
        if intent.symbol in beyond:  # kept by the wider hold cut-off, and not a name the run would buy (ADR-045)
            rows[intent.symbol]["action"] = "SKIP:beyond_cutoff"
            continue
        if held_back:  # every rule of the strategy's let it through: the comparison holds it back (ADR-042)
            rows[intent.symbol]["action"] = "SKIP:reconcile"
            continue
        _, fill = buy(ctx, intent)
        rows[intent.symbol]["action"] = outcome_for(ctx, intent, fill)
    ctx.artifacts.write_table("sizing", SIZING_COLUMNS, rows.values())


# ── 9 ▸ the trim ─────────────────────────────────────────────────────────
def trim_positions(ctx: RunContext) -> None:
    """Sell a holding worth more than ``trim_above_weight`` of equity down to ``max_weight`` of it (ADR-043).

    Off at 0 and at 1. Otherwise made on every run, after the size rebalance
    and before the new buys, in any regime, with an empty ranking and
    whatever holds back the buys. Every holding gets a row in trims.csv.

    One batch of quotes gives every weight and the equity they are taken of,
    read before the first sale. A holding no quote came back for is valued
    at its last close, which counts in the equity and sells nothing. A quote
    of nought stands: a replay's holding written down to nothing. With a
    holding that has neither, the account looks smaller than it is and every
    other holding larger, so nothing is trimmed; nor on an equity that is no
    number above nought. The units of a liquid fund count in the equity in
    the same way, and are never trimmed (ADR-056).

    A holding above the line is left alone, for the next run to look at,
    where a sale of it may have gone out already without being booked, and
    where this run or an earlier one of the day has sold or tried to sell
    it. A trim has no date to keep it from being made twice, as the
    rebalance has. The first case that applies is what its row reads:
    ``no_price``, ``orders_today``, ``unconfirmed``, ``sold_today``,
    ``sale_tried``.
    """
    params = strategy_params(ctx)
    if not params.trims:
        return
    pf = ctx.portfolio
    held = pf.held
    quotes = {sym: p for sym, p in ltp_map(ctx.broker, held).items() if math.isfinite(p) and p >= 0}
    prices = dict(quotes)
    for sym in held:
        if sym not in quotes and (close := last_close_for(ctx, sym)) > 0:
            prices[sym] = close
    rows = {sym: {"symbol": sym, "qty": qty, "price": prices.get(sym)} for sym, qty in pf.positions.items()}

    # worked out in whole paise and exact fractions: a float puts a holding at the line a hair above it, and a
    # target of 100 shares a hair under 100
    unvalued = [sym for sym in held if sym not in prices]
    values = {sym: qty * _exact(prices[sym]) for sym, qty in pf.positions.items() if sym in prices}
    parked = sum(qty * _exact(prices[sym]) for sym, qty in pf.units.items() if sym in prices)
    equity = _exact(round(pf.cash, 2)) + sum(values.values()) + parked if math.isfinite(pf.cash) else Fraction(0)
    if rows and (unvalued or equity <= 0):
        why = f"no price for {', '.join(unvalued)}" if unvalued else "the equity is not above nought"
        logger.warning("TRIM: no holding can be weighed (%s): nothing is trimmed this run", why)
        for row in rows.values():
            row["action"] = "SKIP:unvalued" if unvalued else "SKIP:no_equity"
        ctx.artifacts.write_table("trims", TRIM_COLUMNS, rows.values())
        return

    line = _exact(params.trim_above_weight) * equity
    cap = _exact(params.max_weight) * equity
    weights = {sym: float(value / equity) for sym, value in values.items()}
    over = [sym for sym, value in values.items() if value > line]
    earlier = unsettled_orders(ctx, (ctx.started or ctx.now()).date()) if over else 0
    tried = {intent.symbol for intent, _ in pf.intents if intent.side == "SELL"}
    for sym, weight in weights.items():
        rows[sym].update(weight=weight, action="HOLD")
    for sym in over:
        left = "no_price"
        if sym in quotes:
            target = math.floor(cap / _exact(prices[sym]))
            rows[sym]["target_qty"] = target
            left = _trim_left_alone(ctx, sym, earlier_orders=earlier, tried=tried)
        if left:
            logger.warning("TRIM %s: %.1f%% of equity, and left alone (%s)", sym, 100 * weights[sym], left)
            rows[sym]["action"] = f"SKIP:{left}"
            continue
        intent = TradeIntent(sym, "SELL", pf.positions[sym] - target, "trim", prices[sym])
        fill = trade(ctx, intent)
        rows[sym]["action"] = outcome_for(ctx, intent, fill)
    ctx.artifacts.write_table("trims", TRIM_COLUMNS, rows.values())


def _exact(figure: float) -> Fraction:
    """A finite figure as the decimal number it is written as: 0.15 is fifteen hundredths, which no float is."""
    return Fraction(repr(float(figure)))


def _trim_left_alone(ctx: RunContext, sym: str, *, earlier_orders: int, tried: Collection[str]) -> str:
    """Why a holding above the line is not sold this run, the first reason that applies; empty when it is (ADR-043)."""
    if earlier_orders:  # of any stock: a live run of today left an order that may have filled
        return "orders_today"
    if sym.upper() in ctx.portfolio.unconfirmed:  # the broker does not bear out the ledger's count
        return "unconfirmed"
    if sold_today(ctx, sym):
        return "sold_today"
    return "sale_tried" if sym in tried else ""


# ── 3.5 ▸ kill switch, 8 ▸ cash for withdrawals ──────────────────────────
def liquidate_all(ctx: RunContext) -> None:
    """KILL SWITCH: sell every position in the portfolio, but for one that may be the owner's (ADR-053).

    Then the units of a liquid fund, if an order in it may go out (ADR-056).
    """
    pf = ctx.portfolio
    logger.warning("KILL SWITCH activated – liquidating all %d positions", len(pf.positions))
    for sym, qty in list(pf.positions.items()):
        trade(ctx, TradeIntent(sym, "SELL", qty, "kill_switch", math.nan))
    unsold = [f"{sym} x{qty}" for sym, qty in pf.positions.items()]  # nothing sent or nothing filled: it stays
    if unsold:
        logger.warning("KILL SWITCH could not sell %d position(s), still held: %s", len(unsold), ", ".join(unsold))
    sell_all(ctx, "kill_switch")
    logger.warning("KILL SWITCH complete – %d position(s) remain, cash: %.2f", len(pf.positions), pf.cash)


def raise_cash_if_needed(ctx: RunContext, ranks: list[RankItem]) -> None:
    """If cash < 0 (withdrawal > cash), sell units of a liquid fund and then the worst-ranked holdings to cover.

    What the units did not bring, by a confirmed fill, the holdings do. With
    an order in a fund that has no verdict, this run's or an earlier one's of
    the day, nothing is sold on top of it, and the run says what it is short
    of (ADR-056).

    A holding with no place goes first. One kept outside the most-traded
    names goes at the percentile it was judged at, before a ranked one that
    has the same, and the worse score of two such first (ADR-044).

    Each sale is sized on the whole sale, at the price its order goes out
    at, with the DP charge counted once where the stock has no sale booked
    that date (ADR-040). A holding the sale of which would bring in nothing
    after its charges is passed over, and so is one that may be the owner's
    own, with a WARNING (ADR-053).
    """
    pf = ctx.portfolio
    if pf.cash >= 0:
        return
    if ctx.parking is not None:
        raise_cash(ctx, -pf.cash, "withdrawal", any_bid=True)
        if covered(-pf.cash):
            logger.info("Raised cash for withdrawal. Cash now: %.2f", pf.cash)
            return
    if order_open(ctx):
        logger.warning(
            "Short by %.2f for a withdrawal, and an order of today in a liquid fund has no verdict, or an earlier "
            "run's orders cannot be read: no stock is sold on top of it. Kite's order book says what became of it",
            -pf.cash,
        )
        return
    need = -pf.cash + 1e-6

    place = {r.symbol: ((i + 1) / len(ranks), 0, 0.0) for i, r in enumerate(ranks)}
    for sym, out in ctx.unplaced.items():
        if out.kept is not None and out.pct_rank is not None:
            place[sym] = (out.pct_rank, 1, -out.kept.score)

    def sort_key(sym: str) -> tuple[float, int, float]:
        return place.get(sym, (math.inf, 0, 0.0))

    hold_syms = sorted(pf.positions.keys(), key=sort_key, reverse=True)

    for sym in hold_syms:
        if need <= 0:
            break
        qty = pf.positions[sym]
        if ownership_refusal(ctx, sym, "SELL") is not None:  # asked before it is priced (ADR-053)
            continue
        # the price the order goes out at: the best bid in a series without market orders (ADR-034, ADR-040)
        priced = price_for(ctx, sym, "SELL", qty)
        if isinstance(priced, str) or priced[0] <= 0:
            continue
        price = priced[0]
        sell_qty = quantity_to_raise(ctx.settings, price, qty, need, dp_due=not sold_today(ctx, sym))
        if sell_qty <= 0:
            continue
        trade(ctx, TradeIntent(sym, "SELL", sell_qty, "raise_cash", price))
        need = -pf.cash  # update remaining need after whatever filled

    if pf.cash < 0:
        logger.warning("Could not fully raise cash for withdrawal. Short by %.2f", -pf.cash)
    else:
        logger.info("Raised cash for withdrawal. Cash now: %.2f", pf.cash)


# ── 11 ▸ new buys ────────────────────────────────────────────────────────
def buy_candidates(
    ctx: RunContext, ranks: list[RankItem], bull: bool, account_equity: float, held_back: Sequence[str] = ()
) -> None:
    """Step 11: open new positions down the ranking while the regime is bull and cash allows.

    Every ranked name visited gets a row in candidates.csv with the decision taken
    on it. One intent is decided at a time, because each fill changes the equity
    the next size is computed from. A candidate the cash covers only below
    ``min_position_fraction`` of its target is passed over for the next (ADR-026).
    A name sold this run, or with a sale booked on the run's date by an earlier
    run, is passed over too (ADR-048).

    ``held_back`` is what the comparison with the broker found that holds back
    this run's buys (ADR-042). With a cause in it no order is sent: a candidate
    that every other rule let through reads ``SKIP:reconcile``. Nothing is
    bought, so each is judged against the cash and the positions the run has.

    The cash is what there is and what the units of a liquid fund would
    bring. They are sold for one purchase at a time, once it has passed every
    test, and it is then cut to what is confirmed (ADR-056).
    """
    s = ctx.settings
    pf = ctx.portfolio
    params = strategy_params(ctx)
    total = len(ranks)
    candidates: list[dict[str, Any]] = []
    if bull and (pf.cash > 0 or spendable(ctx) > 0):
        for idx, r in enumerate(ranks):
            pct_rank = (idx + 1) / total
            row: dict[str, Any] = {"rank": idx + 1, "symbol": r.symbol, "pct_rank": pct_rank}
            candidates.append(row)
            if pct_rank > params.cut_off_pct:
                row["decision"] = "SKIP:beyond_cutoff"
                continue
            if len(pf.positions) >= s.max_positions:
                logger.info("Max positions reached (%d) – stopping new buys", s.max_positions)
                row["decision"] = "SKIP:max_positions"
                break
            if r.symbol in pf.positions:
                row["decision"] = "SKIP:held"
                continue
            if r.symbol in pf.sold:
                row["decision"] = "SKIP:sold_this_run"
                continue
            if sold_today(ctx, r.symbol):  # sold by an earlier run of the day: the ledger's rows say so (ADR-048)
                row["decision"] = "SKIP:sold_today"
                continue
            if not r.qualified:  # ranked on its momentum, but an entry filter says not to open it (ADR-033)
                row["decision"] = f"SKIP:disqualified:{r.reason}"
                continue
            try:
                qty = size_for(ctx, r.symbol, account_equity).target_qty
            except Exception as exc:
                logger.warning("size calc error %s – %s", r.symbol, _describe(exc))
                row["decision"] = "SKIP:size_error"
                continue
            if qty < params.min_shares:
                row["decision"] = "SKIP:below_min_shares"
                continue
            cost_needed = gross_cost_for_buy(s, r.close, qty)
            affordable_qty = qty
            if cost_needed > pf.cash + 1e-6 and cost_needed > (money := spendable(ctx)) + 1e-6:
                # buy as much as possible
                affordable_qty = int(math.floor(money / (r.close * (1.0 + rate(s, "BUY") + s.slippage_pct))))
            row.update(qty=affordable_qty, target_qty=qty, est_cost=gross_cost_for_buy(s, r.close, affordable_qty))
            if affordable_qty < params.min_shares:
                row["decision"] = "SKIP:no_cash"
                continue
            if affordable_qty < params.min_position_fraction * qty:  # a fragment of the risk it was sized for (ADR-026)
                row["decision"] = "SKIP:below_min_fraction"
                continue

            if held_back:  # every rule of the strategy's let it through: the comparison holds it back (ADR-042)
                row["decision"] = "SKIP:reconcile"
                continue
            intent = TradeIntent(r.symbol, "BUY", affordable_qty, "new_position", r.close)
            intent, fill = buy(ctx, intent, target=qty)  # the position is what filled, not what was asked (ADR-019)
            if intent.quantity != affordable_qty:  # cut to what a sale of units brought (ADR-056)
                row.update(qty=intent.quantity, est_cost=gross_cost_for_buy(s, r.close, intent.quantity))
            row["decision"] = outcome_for(ctx, intent, fill)
            if filled_qty(fill):
                account_equity = pf.cash + live_value(ctx, last_close=True)  # update for subsequent picks
                row["cash_after"] = pf.cash
        kept = sum(1 for row in candidates if row.get("decision") == "SKIP:reconcile")
        if kept:
            logger.info("No new buys – %d candidate(s) held back by the comparison with the broker (ADR-042)", kept)
    else:
        logger.info("No new buys – bear regime or no cash.")
    ctx.artifacts.write_table("candidates", CANDIDATE_COLUMNS, candidates)


# ── the run ──────────────────────────────────────────────────────────────
def plan_summary(intents: Sequence[tuple[TradeIntent, Fill | None]]) -> str:
    """One line on what a plan decided: filled intents by reason, and how many were refused; the tables say why."""
    filled = (intent.reason.split(":", 1)[0] for intent, fill in intents if filled_qty(fill) > 0)
    by_reason: Counter[str] = Counter(filled)
    unsent = sum(1 for _, fill in intents if fill is None)
    parts = ", ".join(f"{n} {reason}" for reason, n in sorted(by_reason.items())) or "nothing to do"
    tail = f"; {unsent} refused" if unsent else ""
    return f"{len(intents)} intent(s): {parts}{tail}"


def _write_snapshot(ctx: RunContext) -> None:
    """Step 12's file, unless this is a plan, which writes no state (ADR-022)."""
    s = ctx.settings
    pf = ctx.portfolio
    if s.plan_only:
        logger.info("PLAN ONLY – %s not written; it would hold %s", s.out_file, dict(sorted(pf.held.items())))
        logger.info("PLAN ONLY – nothing sent, nothing written. %s", plan_summary(pf.intents))
        return
    write_portfolio(s.out_file, pf.held)


def _finish(ctx: RunContext, status: str, prices: Mapping[str, float | None]) -> None:
    """The closing artifacts: the portfolio after, this run's trades, the closing numbers, the status.

    ``prices`` is what each thing held is valued at, one valuation for the
    equity and for the units the report names beside it (ADR-056).
    """
    pf = ctx.portfolio
    ctx.artifacts.write_rows("portfolio_after", sorted(pf.held.items()))
    ctx.artifacts.write_table("trades", TRADE_COLUMNS, pf.trades)
    write_orders(ctx)  # whole or not at all, like every rewrite of this table (ADR-042)
    record_parking(ctx, prices)
    ctx.artifacts.record(
        cash_after=pf.cash,
        equity_after=pf.cash + worth(pf.held, prices),
        positions_after=dict(sorted(pf.positions.items())),
    )
    ctx.artifacts.finish(status)


def run(ctx: RunContext) -> None:
    """Steps 2 to 12 of the weekly routine, against an assembled context.

    Held beside the command that writes the record of outside holdings: from
    before the record is looked for to the run's end, it does not change
    (ADR-053).
    """
    with beside_the_command(ctx.settings):
        _run(ctx)


def _run(ctx: RunContext) -> None:
    s = ctx.settings
    pf = ctx.portfolio
    art = ctx.artifacts

    # 2) What is not the strategy's, first: a record that is needed and cannot be relied on ends the run before
    # the cash flow is booked (ADR-053). Then the current portfolio and the ledgers
    ctx.outside = needed_record(ctx)
    pf.take(read_portfolio(s.portfolio_file))
    init_cash_balance(ctx)
    art.write_rows("portfolio_before", sorted(pf.held.items()))

    # 3) Preload instrument tokens once (no quote() here)
    build_token_cache(ctx)
    prices_before = held_prices(ctx)
    value_before = worth(pf.held, prices_before)
    logger.info("Portfolio value at start: %.2f", value_before)
    art.record(
        cash_before=pf.cash,
        equity_before=pf.cash + value_before,
        positions_before=dict(sorted(pf.positions.items())),
        charges=described(s),  # what this run's trades are charged, and the schedule's date and rates (ADR-040)
    )
    # What the account holds, where this run compares its ledger with the broker (ADR-042): two reads, neither
    # of which can stop the run
    account = read_account(ctx)

    # 3.5) KILL SWITCH – sell what is the strategy's and exit
    if s.kill_switch:
        # Whose each holding is, first (ADR-053): the one question here that may read NSE's list. The comparison
        # reads none on this path and goes by trading symbol alone, and no cause it finds holds back a sale
        ctx.ownership = ownership_of(ctx, account, None)
        report_account(ctx, account, None)
        ctx.parking = start_parking(ctx, account)
        liquidate_all(ctx)
        _write_snapshot(ctx)
        logger.warning("KILL SWITCH run finished. Final cash: %.2f", pf.cash)
        _finish(ctx, "completed", held_prices(ctx))  # what could not be sold is still held
        return

    # 4) The symbols the strategy may hold (NSE archives unless the context says otherwise)
    source = ctx.universe if ctx.universe is not None else NseArchives(s)
    symbols = source.symbols()
    logger.info("Universe symbols loaded: %d", len(symbols))
    art.record(universe_size=len(symbols))
    # Whose each stock in the account is, for every order from here on (ADR-053). What the list said of each symbol
    # is taken once: this and the comparison go by the same
    listings = read_listings(source)
    ctx.ownership = ownership_of(ctx, account, listings)
    # The comparison, as soon as the list is read: its ISINs say which of the broker's rows is a holding's (ADR-042).
    # What it returns holds back this run's buys and top-ups, and nothing else: every cause is settled here,
    # before the run trades
    held_back = report_account(ctx, account, listings)
    # and whether an order in a liquid fund may go out, by the same reads (ADR-056)
    ctx.parking = start_parking(ctx, account)
    if not symbols:
        logger.error("Empty universe – aborting run to avoid accidental actions")
        _finish(ctx, "aborted:empty_universe", prices_before)
        return

    # 5) Determine index regime (bull/bear), on a read that passes its checks or ends the run here (ADR-041)
    index = index_regime(ctx)
    trend, bull = index.trend, index.trend.bull
    logger.info("Index %.2f vs 200-day MA %.2f → %s", trend.last, trend.ma200, "BULL" if bull else "BEAR")
    art.record(
        regime={
            "index_close": trend.last,
            "ma200": trend.ma200,
            "bull": bull,
            "rows": index.rows,
            "last_candle": index.last_candle.isoformat(),
        }
    )

    # 6) The price bands (ADR-034): the context's, else NSE's list with its last-good copy, resolved once
    if ctx.bands is None:
        ctx.bands = NsePriceBands(s).bands()
    art.record(
        price_bands={
            "source": ctx.bands.source,
            "as_of": ctx.bands.as_of.isoformat() if ctx.bands.as_of else None,
            "names": len(ctx.bands.bands),
        }
    )
    # then one snapshot per instrument and holding, evaluate, rank
    universe = get_universe(ctx, symbols)
    ranks = rank_step(ctx, universe)
    for r in ranks[:20]:
        logger.info("Top %s: score=%.4f ann=%.2f%% R²=%.2f", r.symbol, r.score, 100 * r.annual_slope, r.r2)

    # 7) Exits (with guard against empty ranks inside prune_portfolio)
    prune_portfolio(ctx, ranks)
    if s.park_cash_in == "sell":  # and the units of a liquid fund, all of them, when asked to (ADR-056)
        sell_all(ctx, "sell")

    # 8) If withdrawals exceed available cash, raise cash by selling worst holdings
    raise_cash_if_needed(ctx, ranks)

    # 9) Size rebalance when the last one is old enough (ADR-043), cash-aware
    resize_positions(ctx, bull, ranks=ranks, held_back=held_back)
    # and, unless TRIM_ABOVE_WEIGHT is 0 or 1, a holding that is too much of the account is sold down (ADR-043)
    trim_positions(ctx)

    # 10) Cash left after re-sizing
    cash_left = pf.cash
    account_equity = cash_left + live_value(ctx, last_close=True)
    logger.info(
        "After resize → Equity: %.0f  | Cash: %.0f  | Positions: %d", account_equity, cash_left, len(pf.positions)
    )

    # 11) New buys if bull regime and cash available; every ranked name visited goes to candidates.csv
    buy_candidates(ctx, ranks, bull, account_equity, held_back=held_back)

    # What is left is parked in a liquid fund, last, when the settings name one (ADR-056). The file is written first:
    # an order in the fund that ends the run must not cost the snapshot of what was bought
    if fund_of(s.park_cash_in) is not None:
        if not s.plan_only:
            write_portfolio(s.out_file, pf.held)
        park_cash(ctx, held_back)

    # 12) Write next portfolio snapshot
    _write_snapshot(ctx)
    prices_after = held_prices(ctx, last_close=True)
    art.record(unpriced=dict(sorted(pf.unpriced.items())))  # the holdings no quote came back for, if any (ADR-042)
    logger.info(
        "Done. Final → Equity: %.0f  | Cash: %.0f  | Holdings: %d",
        pf.cash + worth(pf.held, prices_after),
        pf.cash,
        len(pf.positions),
    )
    _finish(ctx, "completed", prices_after)
