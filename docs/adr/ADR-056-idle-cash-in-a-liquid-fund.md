# ADR-056: Idle cash in a liquid fund

- **Status**: Implemented
- **Date**: 2026-12-31
- **Last Updated**: 2026-12-31
- **Author**: Aditya Zagade

## Context

The strategy's idle cash earns nothing. The owner asked for it to be held
in units of a liquid ETF, and named LIQUIDCASE. The owner also asked what
each purchase and sale costs, and whether the money of a sale can be used
at once.

**Cash is idle in a bear regime and almost never otherwise.** In the replay
at today's defaults (NSE's files, Wednesdays, 2016-01-06 to 2026-12-23,
Rs 1 lakh) 17% of the account was cash on average: 0.6% after the 427 runs
of a bull regime, 65% after the 146 of a bear one. The buys of a bull run
use what there is.

**What a round trip costs.** Zerodha charges a liquid ETF as it does a
share, without STT: 0.0225% of the value for the two sides, and Rs 15.34
for the first sale of a day. That is Rs 18 on Rs 10,000 and Rs 38 on
Rs 1 lakh, before the spread. A week's interest at 5% is Rs 10 and Rs 96.
Below some Rs 21,000 it does not pay for a round trip each week.

An estimate on that replay's cash, week by week, with the account held at
one size, whole units of Rs 1,140, 5% interest after the fund's expenses,
one paisa in a hundred rupees of spread a side and, as an illustration, tax
at 31.2%. In rupees a year:

| Rule | Account | Interest | Cost | After tax | Days with a sale |
| --- | --- | --- | --- | --- | --- |
| Sell all and buy back, every run | 1 lakh | 837 | 650 | -73 | 18 |
| Sell what is needed, park any whole unit | 1 lakh | 837 | 143 | 433 | 7 |
| Sell what is needed, park Rs 5,000 or more | 1 lakh | 822 | 89 | 477 | 3.5 |
| Sell what is needed, park Rs 10,000 or more | 1 lakh | 790 | 69 | 475 | 2.3 |
| Sell what is needed, park Rs 20,000 or more | 1 lakh | 742 | 56 | 455 | 1.6 |
| Sell what is needed, park Rs 10,000 or more | 10 lakh | 8,474 | 565 | 5,265 | 11 |

In units of Rs 118 the fourth row is Rs 462, and the first a loss of
Rs 327. The estimate works from the cash left after each run and assumes
every order fills. It does not reconstruct the purchases the cash was
needed for, or change the stock trades when cash is unavailable. A sale is
sized on the units' gross value, with its charges counted beside. Interest
is taken out as it accrues and taxed before trading expenses. The same-day
round trip of the first row is costed as two delivery trades, which the
broker would charge as intraday. The amounts are illustrations, not returns
of the strategy.

So the gain is about half a per cent of the account a year, and more in a
year like 2026, when the regime was mostly bear. The minimum matters
little between Rs 5,000 and Rs 20,000. The cash the estimate is made on
comes from the package's replay, which goes with this note:

> Rests on assumptions: NSE's daily files, each run date ranking the
> companies that traded in the five sessions before it. A holding's share
> count follows a split, a consolidation and a bonus, and it is paid in cash
> what a rights issue or a demerger took out of its price. A share that
> stops trading is written down and then written off at a recovery that is
> an assumption, not a measurement. The summary counts the holdings held
> through an action that NSE's records did not establish, and events.csv
> lists them. A company that traded in none of those five sessions is not
> bought and, if held, is asked to leave, a rule the weekly run does not
> have. Quote a figure of this summary only with this note. Fills at the run
> date's open; an order on a one-price day that moved against it is refused,
> which is an assumption; slippage by turnover tier, a guess, times 1; the
> broker's charges as read on 2026-12-25, on every date.

**The money of a sale can be used the same day, in full.** Since
2024-10-07 Zerodha gives 100% of the sale of settled holdings for other
trades on that day; it was 80%. That is its rule for shares, and it
publishes no other for a fund. The exception is what was bought on the
trading day before and is not delivered yet: its money comes a day later.
No extra cash is needed for the old 20%. That a fund's sale is credited
within minutes is a reading until a live run has shown it.

**Idle cash does not stay at the broker.** Under SEBI's rule a broker sends
unused funds back to the bank once a quarter, or once a month. Zerodha
does it at the end of 2027-01-01 for this quarter, and money added shortly
before goes too. The ledger knows nothing of it. The next run then finds
less at the broker than the ledger has, and holds back its buys
(ADR-042). Units are not cash and stay. On 11 of the replay's 43 first
Fridays of a quarter more than a tenth of the account was idle.

**The code cannot hold units today.** Among the positions they would be
sold as unranked, counted against `MAX_POSITIONS`, trimmed above 15%, and
refused at the purchase for want of a trailing stop. `charges.py` would
book STT that nobody charges. NSE's list of shares has no ISIN for a fund,
so ownership (ADR-053) could not tell it from the owner's own holdings.

## Decision

**1. Two settings, off by default.** `PARK_CASH_IN` is one of three things:

- `none`, the default: the run buys no units. Units the portfolio has stay,
  and go for purchases and withdrawals as below until they are used up.
- a fund's symbol: idle cash is parked in it.
- `sell`: after the exits of step 7 the run sells the units there are. It
  buys none.

A missing setting does not tell the run to sell the fund. `PARK_MIN_VALUE`
is the least worth buying: the value of the whole units the cash affords
after the costs of buying them. It is Rs 10,000, finite and not negative.

**2. A table of funds in the code**, four at first: LIQUIDCASE, LIQUID1,
LIQUIDADD and LIQUIDPLUS. Each has its symbol, ISIN, tick, lot, the date
they were read and the page. All four pay no dividend and gather their
income in the NAV, and have no STT. The token is Kite's of the day. A fund
is changed or added like any rule, and none is ever taken out, for a
portfolio may still hold it. A fund whose ISIN or symbol the broker gives
otherwise is not traded, and never followed to another symbol. One fund at a
time: another is bought only when no units of the first are left.

**3. The fund must be the strategy's alone.** Units are one row at the
broker, whoever bought them. Where the account or the record of outside
holdings has the fund and the ledger does not, ADR-053 refuses the buy as
it does a share's. The run says so once and the cash stays cash. It picks
no other fund itself: the owner names one.

**4. Units are cash that earns, and no position.** The portfolio carries
them beside the positions. They are a row of the same two files,
`current_portfolio.csv` and `next_portfolio.csv`, so one promotion moves
both. A row with a symbol of the table is units whatever the setting says.
They count once in every figure of the account's equity: the start, the
sizes, the trim's denominator, the end, the kill switch, a run that ends
early. They are valued at the last price. The run reads the fund's own
daily candles for the last close, which stands in for a missing price
(ADR-042). With neither, `run.json` says so and nothing is trimmed
(ADR-043). No stock rule sees units: the ranking, the exits, the rebalance,
the trim, the stop and `MAX_POSITIONS`. The comparison with the broker, the
outside command and the question of whose a holding is do see them, by the
table's ISIN.

**5. No order in the fund goes out on a doubt.** Buying or selling, for
whatever reason, the kill switch's among them, a live run trades units only
when:

- it has read the account's holdings, before it trades, and the units it
  has are the broker's quantity, settled and T+1 together, whatever
  `RECONCILE` says of stocks;
- no claim of the owner's is on them (ADR-053), and none are pledged, which
  is a `collateral_quantity` above nought;
- no earlier live run of the day left an order that filled or may have
  filled, of any stock. That is ADR-042's count;
- no order of its own, in the fund or in a stock, is without a verdict: a
  status that is not final, or a filled quantity nobody gave.

The agreement is found once, at the start. What the run may sell starts at
the settled quantity found then, and each confirmed sale takes off what
filled. A purchase never adds to it on that date.

With `RECONCILE=off` nothing is compared. A fund's name or `sell` is then
refused at the start. Under `none` the units are valued and stay.

**6. A run sells units only for a purchase that would otherwise go out.**
Steps 9 and 11 judge what they can afford by the cash and what the units it
may sell would bring, after their charges. Then, for one purchase at a
time:

- every other test comes first, the executor's among them. A purchase held
  back or refused by then sells nothing.
- it sells the fewest whole units that cover what is missing, with the DP
  charge on the first sale of the day. Several sales on a day pay one.
- only confirmed money counts. From the run's first sale of units on, the
  account's funds are read again before each purchase, one the cash alone
  would pay for too, for as long as a fill is waited for, until
  `live_balance` covers it. A read that fails or gives no figure covers
  nothing.
- the stock is priced and tested again. A new position is cut to the
  confirmed cash and must still pass `MIN_POSITION_FRACTION` (ADR-026). An
  increase of the rebalance goes whole or not at all, as today. A new
  price never makes the purchase larger than what was covered.

**Where the credit is not shown, the run buys nothing more**, stock or
units. The purchase reads `SKIP:not_credited` and so does each after it.
Sales go on and the portfolio is written. The proceeds of `sell` and of a
withdrawal's sale are under the same rule before they pay for a stock. The
broker's figure is a ceiling and never adds to the ledger's cash.

**7. A withdrawal takes cash first, then units, then stocks.** It is a row
in the cash ledger, as today, and step 8 raises what the ledger is short
of. What the units did not bring, confirmed, the worst-placed stocks do. If
an order in the fund has no verdict, no stock is sold on top of it, and the
run says what is short. The money can go to the bank once the sale has
settled.

**8. What is left is parked last.** After step 11, cash of at least
`PARK_MIN_VALUE` buys whole units, in a bull or a bear regime. Not where a
cause holds back the run's buys, not where the ledger is short, and not
where point 5 finds a doubt: a stock order without a verdict may still take
the cash.

**9. One direction a day**, across its runs: no units are bought on a date
with a sale of them, and none sold on a date with a purchase. ADR-048 stays
the rule for stocks.

**10. Every order is a LIMIT order**, a purchase at the best ask and a sale
at the best bid. The run asks for the quote right before.

- A purchase of units, and a sale that pays for a stock, need both prices,
  finite, above nought and the bid not above the ask, and a spread of 0.05%
  at the most. The spread is the ask less the bid over their mean.
- A withdrawal's sale, `sell` and the kill switch need a bid that is finite
  and above nought, and no more. They may sell at a discount.
- None falls back to the last price.

Neither the size of the book nor the quote's age is read. A part that does
not fill is cancelled and the rest booked, as for any order (ADR-019,
ADR-042).

**11. Units have an order purpose of their own**, `park` and `unpark`. The
stop is not asked of them. ADR-046 asks it of every stock as before.

**12. A fund has its own charges**: Zerodha's schedule for a share with
STT at nought. The ledger, the affordability tests, the quantity to raise
and the fee written in a row all ask by symbol. `CHARGE_MODEL=flat` stays
flat for both, and is no estimate of a fund's cost.

**13. The kill switch sells units after the stocks**, under points 5 and
10. What it cannot sell it names. It buys none.

**14. Plans, paper runs and replays.** A plan of a live run reads the
account and takes a sale of units as filled and credited at once. A paper
run compares nothing: units it bought on an earlier date count as settled
and its own. A replay does not park. One asked to keeps the request in its
record, says that it is not supported and simulates without. In every other
replay the two settings are two more lines of `params.json`, and all else
is what it was.

**15. A run reports it**: `parking.csv` with what was sold, for which
purchase, and what was bought or why not, and `parked` in `run.json`. The
console shows the units beside the cash.

## Consequences

### Positive

- Cash that waits out a bear regime earns the fund's return, less what the
  trades cost.
- Most of it no longer goes back to the bank each quarter behind the
  ledger's back.
- With the setting off nothing changes, and a replay is what it was.

### Negative

- The gain is small: some Rs 470 a year on Rs 1 lakh. It takes new code in
  the steps that spend cash, which is where a mistake costs money.
- A purchase after a bear regime needs two orders, two confirmations and
  a read of the funds. Where the credit is late or shows in another figure
  than the one the run reads, every purchase after it waits a week, also
  one the cash alone would have paid for.
- A doubt about the units holds back the purchases they would have paid
  for.
- Gains are taxed at the owner's slab, whatever the holding period.
- What is not parked, under Rs 10,000 or on a day of a sale, still earns
  nothing and still goes back to the bank.

### Neutral

- The fund's price moves by about 0.015% a day. It can trade away from its
  value; on the 21 sessions of December 2026 each of the four closed
  within 0.05% of it. The spread in the morning is not measured.
- Units bought by hand can go unseen until the next day. Then they read as
  a difference: under `block_buys` nothing is bought, and under any setting
  the run leaves the fund alone.

## Alternatives Considered

### Option 1: Cash stays cash (status quo)

**Pros:**

- No code and no new failure in the steps that spend money.

**Cons:**

- Nothing earned in a bear regime, 146 of the replay's 573 runs, and cash
  that goes back to the bank unseen.

### Option 2: Park by hand

Kite has a button that puts withdrawable funds into LIQUIDCASE. The owner
would use it in a bear regime and book a withdrawal and a deposit.

**Pros:**

- No code, and much of the gain, since the cash mostly waits for weeks.

**Cons:**

- The account the sizes are taken of shrinks by what is parked.
- Two cash-flow rows and a sale to remember on the first bull run, which
  otherwise buys little.

### Option 3: Sell everything at the start, buy back at the end

**Pros:**

- The steps between see cash alone, and need no change.

**Cons:**

- Loses money on Rs 1 lakh in the estimate above, and is a round trip of
  one day, which the broker charges as intraday.

### Option 4: Units as an ordinary position with exceptions

**Pros:**

- No new field on the portfolio.

**Cons:**

- Every rule that walks the positions needs an exception, and one that is
  forgotten sells the units or refuses a stock.

### Option 5: One sale of units for the whole run

A dry walk of the candidates would say what the purchases need, and one
sale would raise it.

**Pros:**

- One order in the fund instead of several on the first bull run.

**Cons:**

- It must predict what the run will buy, and sells for a purchase that is
  then refused. The several sales pay one DP charge all the same.

### Option 6: On by default

**Pros:**

- A default needs no line in `.env`.

**Cons:**

- Nobody has seen the broker credit a fund's sale to a purchase minutes
  later, nor a contract note for one. The checks below come first. And the
  fund depends on what the account holds already.

## Implementation Plan

1. The table, the charges by symbol, the settings and their checks.
2. The units beside the positions: the files, every figure of equity, the
   comparison, whose they are, the outside command. Nothing trades them.
3. The sales: a purchase's with the credit read, a withdrawal's, `sell`,
   the kill switch.
4. The purchase at the end of the run, `parking.csv`, the console.
5. A test of many runs in a row, on a fake broker and the real pipeline,
   against a ledger worked out by hand: whole units, a turn from bear to
   bull, a withdrawal, two sales of units in one run, one that fills in
   part, one that has no verdict, a credit that does not come before a
   purchase the cash would cover, one that covers the first purchase and
   not the second, a bid that is infinite, a stock order that is rejected,
   one without a verdict before the parking, a restart, promotions between.
6. The documents, and Implemented. With the setting off the golden files
   do not move, nor a replay but for the two lines of `params.json`.

The owner turns it on after that. The first live uses then show the
following. What each finds is written into this ADR's Implementation
Status:

- the comparison matches the units, on the day after a purchase too. This
  does not stand in for the checks of ADR-054;
- a sale of settled units pays for a share bought minutes later, and
  `live_balance` shows it. If it does not, parking is suspended until an
  ADR settles it. The owner runs with `sell`, and keeps it there, until all
  units are sold and the snapshot without them is promoted. Only then does
  the setting go to `none`, which would sell what is left for purchases;
- the contract note has no STT, and the funds statement one DP charge;
- the spread at the hour of the run.

## Implementation Status

Accepted on 2026-12-31. The owner left it to the reviewer: "Get it reviewed
by the same codex agent. Address the feedbacks. Once codex approves, mark it
accepted. Then go ahead and implement it." The reviewer, after four rounds:
"I accept ADR-056 as committed at `38604b5` on 31 December 2026, with
parking off by default and the live checks retained as written."

**Implemented on 2026-12-31**, in the steps of the plan, and off by default.
`funds.py` has the table and `parking.py` every order in a fund.

The reviewer read the whole at `1896c3c` and asked for corrections, made in
`a498a2f`, then for two more, made in `16db1ff`: "Both blockers are resolved."
It approved the code there. The readings the code goes by, all agreed with
it:

- One direction a day (point 9) holds across the funds: a sale of one parks
  nothing in another that day.
- Point 7 covers an earlier live run of the day, whatever this run is set
  to. An earlier table of orders that cannot be read counts as an open one.
- A fill of units is booked only when it can be one: a whole number, and no
  more than was asked. Any other is an order without a verdict.
- The purchase of units keeps `SLIPPAGE_PCT` in its expected cost, as a
  stock's does.
- `CLAUDE.md` needs no line for the pledge and the second read of the
  balance, as long as only their verdicts are written down.

**What holds with parking off too**, for the runs that come first:

- An answer on an order that has a quantity or an average nobody can read
  no longer ends the run. The quantity is not known and its cell in
  `orders.csv` stays blank, which is ADR-042's rule, and the price the order
  was made at stands in for the average, which is ADR-019's.
- `next_portfolio.csv` is replaced whole or not at all.
- With a withdrawal to raise, a second live run of a day sells no stock when
  the orders of the first cannot be read.

**The validation.** The suite of 2,895 tests passes on Python 3.13 and 3.12,
with the hooks, and notices 109 wrong versions of the new code. The test of
step 5 is `test_parking_diary.py`, sixteen weeks of one account. With the
setting off no golden file moved, and thirteen kinds of live, paper and plan
runs over the fake broker make the same calls and write the same files as
before. Two replays do too, but for the two lines of `params.json`:

| Replay | Run dates | Trades | Ranking rows |
| --- | --- | --- | --- |
| NSE's files, 2016-01-06 to 2026-12-23 | 573 | 1,841 | 359,904 |
| Kite's candles, 2025-12-24 to 2026-12-23 | 53 | 76 | 51,005 |

The reviewer agreed to this status once both had matched. The first ran on
the code before the last correction, which is in two functions no replay
calls.

**Still by hand, once the owner turns it on**, and no condition of the
status: the four checks at the end of the plan. And one more, at the first
live comparison: that the row of the units has a `collateral_quantity`.
Kite's documents show it in their examples and do not promise it. Where it
is absent the run reads `pledged` and trades no units.

**Left for an ADR of its own:** a stock's fill that cannot be one, two and a
half shares or more than was asked, is booked as ADR-019 always did.

## References

- ADR-019, ADR-038, ADR-040, ADR-042, ADR-046, ADR-048, ADR-053, ADR-054
- `pipeline.py` (`raise_cash_if_needed`, `resize_positions`,
  `buy_candidates`), `execution.py` (`sendable`), `charges.py`
- Read on 2026-12-31: [sale credit][credit], [charges of liquid
  ETFs][charges], [NSE's transaction charge][nse], [the January
  settlement][settlement], [NSE's list of ETFs][etfs]

[credit]: https://support.zerodha.com/category/trading-and-markets/margins/margin-leverage-and-product-and-order-types/articles/sell-holdings-credit
[charges]: https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/what-are-the-charges-for-trading-in-liquidbees
[nse]: https://nsearchives.nseindia.com/content/circulars/FA73061.pdf
[settlement]: https://zerodha.com/marketintel/bulletin/466781/quarterly-settlement-of-funds-january-2027
[etfs]: https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv
