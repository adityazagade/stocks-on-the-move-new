# ADR-044: A most-traded universe mode

- **Status**: Proposed
- **Date**: 2026-12-24
- **Last Updated**: 2026-12-24
- **Author**: Aditya Zagade

## Context

`USE_FULL_NIFTY_UNIVERSE` chooses the list the strategy ranks: the
NIFTY 500 constituents, or every NSE equity. The owner runs the second.
The plan of 2026-12-23 ranked 2,355 names, so `CUT_OFF_PCT=0.20` meant
the top 471.

The only liquidity rule is `MIN_VOLUME`, 10,000 shares a day on average.
It counts shares, not rupees: 2,164 of 2,632 names pass it today, 629 of
those trade under Rs 1 crore a day, and MRF, which trades Rs 54 crore a
day in 4,154 shares, fails it. ADR-034's Notes asked for a turnover rule
in rupees and left it to an ADR of its own. In the owner's saved replay
26% of buys were in names trading under Rs 1 crore a day.

What the wide list has cost, replayed outside the repository with
realistic fills (ADR-038) on NSE's own price files, delisted companies
included (ADR-039). After tax, Rs 1 lakh / Rs 10 lakh, worst fall in
brackets, mean of five weekdays:

| Today's rules | 500 most traded | Every NSE equity |
| --- | --- | --- |
| 2016-2026, `RISK_FACTOR=0.001` | 6.4% / 9.0% (-34%) | 1.7% / 4.6% (-49%) |
| 2016-2026, `RISK_FACTOR=0.002` | 14.1% / 15.5% (-45%) | 7.1% / 9.5% (-66%) |
| 2011-2015, `RISK_FACTOR=0.001` | 1.1% / 4.7% (-27%) | 2.1% / 5.9% (-24%) |
| 2011-2015, `RISK_FACTOR=0.002` | 7.1% / 11.0% (-33%) | 7.7% / 10.9% (-36%) |

Under today's rules the whole exchange lost to the 500 in 2016-2026 and
was level with it in 2011-2015. The cause is cost: on Rs 1 lakh, trading
costs are 6.5% of the account a year on the whole exchange and 3.9% on
the 500 (those two on Kite's candles).

**The live run may already have part of this.** No replay has the live
price-band rule (ADR-034), which refuses a name in a 2% band. A stand-in
for it lifted the whole-exchange result on Kite's candles from 4.9% to
6.4% a year on Rs 1 lakh and from 7.2% to 8.8% on Rs 10 lakh. The 500
most traded made 6.9% and 9.4% on the same candles. The stand-in was not
run on NSE's files, and its cost and its worst fall were not recorded.

It is not a finding that small names are worse. With the size rebalance
off (ADR-043) and the account fully invested, the whole exchange
returned as much as the 500 or more over 2016-2026, 16.9% / 18.5%
against 16.4% / 16.7%, at a worst fall of 61% against 39% and with one
holding reaching 34% of the account against 15%. That comparison is one
late run with no slippage stress, in the names where slippage matters
most.

So the narrower list is a decision about risk, cost and what can be
measured. It is not a claim of more return, and none of the 2016-2026
rows beats a momentum index fund at equal volatility.

## Decision

A mode that ranks only the most traded names of the list the owner
already chose. It is off by default.

- **`UNIVERSE_MOST_TRADED`**, a new setting, default 0, which is off.
  The value tried is 500, with `USE_FULL_NIFTY_UNIVERSE=1` as the list
  it narrows.
- **Turnover** is the median, over the last 126 sessions through the day
  before the run, of close times volume. `Snapshot` gains it as
  `median_turnover`; a name with fewer than 126 sessions has none.
- **The buyable set**: the `UNIVERSE_MOST_TRADED` names with the highest
  turnover, less any whose last close is under `UNIVERSE_MIN_PRICE`
  (default Rs 10).
- **The ranking is taken over that set and nothing else** (ADR-033).
  `CUT_OFF_PCT` then divides at most 500 names: the top fifth is 100,
  not 471. The narrowing happens in the rank step. A turnover test
  inside `disqualification()` would leave every illiquid name in the
  ranking and the cut-off as wide as it is.
- **A holding that drops out is not sold for that alone.** While it
  stays inside `UNIVERSE_HOLD_RANK` by turnover (default one and a half
  times the first setting, 750), it is judged by the usual exits, at the
  percentile its score would have in the ranking. It is never topped
  up. Beyond that rank, or with no turnover figure, it is sold as
  `unranked:turnover`.
- **The tables say so.** `universe.csv` gains `turnover` and
  `turnover_rank` for every name, and reads `excluded` with the reason
  `turnover` or `price` for a name outside the set. `ranking.csv` lists
  a kept holding after the ranked names, with its score, its percentile
  and `qualified` false.
- **`MIN_VOLUME` is left as it is.** Inside the 500 it excludes MRF and
  nothing else.

**This ADR does not touch `RISK_FACTOR`**, which is the owner's line in
`.env`. The second row of the table is why it should not be raised on
the whole exchange under today's rules: 7.1% and 9.5% with a 66% fall.

**The first run after the switch** sells, in one run, every holding
beyond rank 750 by turnover, and judges the rest against a cut-off of
100 names where it was 471. For a portfolio built on the whole exchange
that can be most of it. The account holds nothing today, so the first
such run would open positions only. It is read as a `PLAN_ONLY=1` run
either way.

## Consequences

### Positive

- The cut-off means the same number of names every week, and they are
  names an order of the owner's size can trade: today the 500th trades
  Rs 21.8 crore a day, the 750th Rs 9.8 crore, the 1,000th Rs 4.8 crore.
- Under today's rules the replay's cost falls from 6.5% to 3.9% of a
  Rs 1 lakh account a year (Kite's candles) and its worst fall from 49%
  to 34% (NSE's files).
- The universe is chosen with past data only, inside the pipeline, so
  the harness replays it without hindsight. Today's NIFTY 500 list
  applied to the past cannot be.
- A liquidity rule in rupees, as ADR-034's Notes asked for.

### Negative

- It gives up whatever the small names offer. Over 2011-2015 they were
  worth about 4.5 points a year to the fully invested variant.
- Five hundred is a round number, not a tuned one. An earlier run of
  today's rules put 300, 500, 750 and 1,000 names within about two
  points of each other and 100 names well below. Fully invested, 200
  names were seven points behind 500.
- The run still reads every name's candles: the ranking by turnover
  needs them. The first run of a day is no shorter (ADR-036).
- A recent listing cannot be bought for 126 sessions, about six months.
  Today it needs 127 candles, the same wait.
- Three settings, one more snapshot field, and two more columns in
  `universe.csv`.

### Neutral

- With the default no decision changes. The golden files move by the two
  new columns of `universe.csv` and nothing else; regenerated once, the
  diff reviewed (ADR-009).
- The NIFTY 500 list stays available. It is ranked by market value, not
  turnover: 393 names are in both today.
- ETFs are not in question. The all-NSE list is NSE's `EQUITY_L.csv`,
  which holds none, and the replay left them out as well.

## Alternatives Considered

### Option 1: Status quo, every NSE equity above 10,000 shares a day

**Pros:**

- The widest field; nothing to build.

**Cons:**

- The first two rows of the table, and a cut-off of 471 names of which
  hundreds trade under Rs 1 crore a day.

### Option 2: `USE_FULL_NIFTY_UNIVERSE=0`, the NIFTY 500 list

**Pros:**

- Exists today. NSE maintains it.

**Cons:**

- It cannot be tested without hindsight: Kite has no index membership of
  the past. Today's list applied to 2016-2026 showed today's rules 4.5
  to 4.8 points a year better than a list chosen with past data alone.
  That is an upper bound on the hindsight, because the two lists are
  also built differently. Over June 2024 to December 2026 a fully
  invested variant made 0.3% a year on the turnover list and 8.4% on
  today's NIFTY 500 list, and how much of that is hindsight is not
  known.

### Option 3: A rupee turnover floor as one more entry filter

In `disqualification()`, beside `MIN_VOLUME`.

**Pros:**

- A few lines; the ADR-034 shape.

**Cons:**

- Every illiquid name stays in the ranking, so the cut-off stays at 471
  names and a holding is kept while it is anywhere in them. That is a
  different strategy from the one replayed, and it was not tested.

### Option 4: A count other than 500

**Cons:**

- Nothing in the evidence separates 300 from 1,000. The setting takes
  any count; 500 is the one with the most runs behind it.

## Implementation Plan

1. **Prerequisite**: ADR-038, and ADR-039 for any figure before 2022.
2. **The snapshot field and the columns**, one commit:
   `median_turnover`, `turnover` and `turnover_rank` in `universe.csv`,
   the golden files regenerated for the two columns alone.
3. **The mode**, one commit: the three settings, the buyable set in the
   rank step, the kept holding's percentile, `unranked:turnover`, the
   tail of `ranking.csv`. Tests: off changes nothing; a name ranked 501
   by turnover is not in the ranking and is not bought; a holding at 600
   is judged by the usual exits and not topped up; a holding at 800 is
   sold; a name under the price floor is not buyable; fewer than 126
   sessions gives no rank.
4. **Docs**: `ONBOARDING.md` sections 1 and 3, `.env.example`.
5. **Validation before Implemented.** Suite green, `uv run ty check`
   clean. A replay with the mode on, over a range the cache holds for
   the whole list, agrees with the outside engine's run of the same rule
   under the same fills and charges, to rounding. Of the cache's 3,200
   candle files about 430 reach back to 2021 and about 1,600 start in
   December 2024, so that range is the last year and a half unless the
   whole list is warmed further back or ADR-039's source is used. Then
   the owner's `PLAN_ONLY=1` run with the mode on: `universe.csv` shows
   500 names or fewer as rankable, and the 500th name's turnover is near
   the figure above.

## References

- ADR-020 (the universe source), ADR-033 (rank the universe, qualify for
  entry), ADR-034 (its Notes on a rupee turnover rule), ADR-036 (the
  download), ADR-038 and ADR-039 (what the table was replayed with),
  ADR-043 (the size rebalance)
- `src/stocks_on_the_move/universe.py` (`nse_universe_symbols`,
  `get_universe`), `pipeline.py` (`rank_step`, `decide_exits`),
  `indicators.py` (`Snapshot`), `rules.py` (`evaluate`, `rank`),
  `settings.py` (`use_full_nifty_universe`, `min_volume`)
- The research kit beside this checkout,
  `../stocks-on-the-move-research/`: `REPORT.md` sections 3, 7 and 12.3;
  `research/exp_lib.py` (`universe`) and `rs_store.py`
  (`liquidity_rank`) for the rule as it was replayed

## Notes

What we do not know:

- **Whether 126 sessions and the median are the best measure.** They
  were chosen before the runs and not varied.
- **How much of the gap the live price-band rule already closes**
  (ADR-034). The paragraph in Context is one run with a stand-in, not
  the rule itself.

Put to the owner:

1. **The list it narrows.** The Decision leaves `USE_FULL_NIFTY_UNIVERSE`
   in charge of the list and adds the count on top. The alternative is
   one setting with three values.
2. **`MIN_VOLUME` once the mode is on.** It could go to 0, which lets
   MRF in. Not changed here.
