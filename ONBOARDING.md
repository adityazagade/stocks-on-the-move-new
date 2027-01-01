# Developer Onboarding

This guide is for someone about to change the code. It explains how the
strategy runs, the decisions baked into the module, the workflow we follow,
and the things that catch newcomers. Setup and day-to-day commands are in
[README.md](README.md); every environment variable is listed in
[.env.example](.env.example).

## 1. What you are working on

A weekly momentum-rotation strategy for NSE equities, after Andreas Clenow's
*Stocks on the Move*. Once a week it:

1. checks whether the market is in a bull regime (NIFTY 50 above its 200-day moving average),
2. ranks the NIFTY 500 by a momentum score, or every NSE equity with
   `USE_FULL_NIFTY_UNIVERSE=1`; `UNIVERSE_MOST_TRADED`, 500 by default,
   narrows either to its 500 most traded names by rupees (ADR-052),
3. sells holdings that fell out of the top 35% of the ranking
   (`HOLD_CUT_OFF_PCT`, ADR-045), dropped below their 100-day moving average,
   or hit a trailing stop,
4. rebalances what is left toward an ATR-based risk target when that is due
   (`RESIZE_AFTER_DAYS`, off by default) or forced, and then sells down a
   holding above 15% of the account (`TRIM_ABOVE_WEIGHT`) to 10% of it
   (ADR-043, ADR-055),
5. if bullish and there is cash, buys down the top 20% of the ranking
   (`CUT_OFF_PCT`) until it runs out of cash or slots, and buys nothing that
   is below its own trailing stop (ADR-046),
6. if asked to, puts the cash that is left in a liquid fund, whose units a
   later run sells when it needs the money (`PARK_CASH_IN`, off by default,
   ADR-056).

Orders go through Zerodha Kite Connect. State lives in six files at the root
of `runs/` (`RUNS_DIR`): four CSVs and two JSON files, outside version control
(ADR-029, ADR-053). There is no database and no scheduler; the console under
`ui/` (ADR-031) is a reader over `runs/`, not a part of the run. The code is
one module per job under `src/stocks_on_the_move/` (ADR-020):

| Module | Job |
| --- | --- |
| `momentum.py` | the entry point: settings, weekday guard, login, `RunContext`, then `pipeline.run` |
| `pipeline.py` | the twelve steps and `run(ctx)` |
| `rules.py` | regime, filter chain and ranking, exit rules, ATR sizing: pure functions of a snapshot and the parameters (ADR-021) |
| `indicators.py` | the pure computations on prices and the `Snapshot` built once per instrument |
| `params.py` | `StrategyParams`: the code's constants and the operator's knobs in one frozen value |
| `execution.py` | prices, order placement, the wait for a fill, booking |
| `charges.py` | the broker's charge schedule and what a trade does to cash under `CHARGE_MODEL` (ADR-040) |
| `funds.py`, `parking.py` | the liquid funds idle cash may go into, and every order in one: the sale for a purchase, for a withdrawal or of all, and the purchase at the end of a run (ADR-056) |
| `universe.py` | the symbols the strategy may hold, and the price bands that say which may be opened (ADR-034) |
| `ledger.py` | the portfolio snapshot, the two ledgers and the state file |
| `reconcile.py` | the ledger set against the broker's holdings and funds, before the run decides (ADR-042) |
| `outside.py`, `ownership.py` | the record of the holdings that are not the strategy's, and the question every order passes: whose the stock is (ADR-053) |
| `confirm_outside.py` | `stocks-on-the-move-outside`, the one writer of that record; never part of a run (ADR-053) |
| `reporting.py` | the artifact tables' columns and row builders |
| `context.py` | `RunContext`, `Portfolio`, `Fill`, the token cache |
| `backtest.py` | the replay of the pipeline over years of candles, from the Kite cache or from a store of NSE's daily files, with the live rules (ADR-023), fills an order could get (ADR-038) and, over a store, the account between two runs (ADR-039) |
| `nse_history.py` | NSE's own daily files: `fetch` keeps them whole, `build` reads them into the store a replay uses, `update` does both, and `Store` reads that back as of a date; never part of a run (ADR-039, ADR-060) |
| `broker.py`, `candles.py` | the broker boundary and the candle cache (ADR-008) |
| `artifacts.py`, `settings.py`, `kite_auth.py`, `logging_setup.py` | the run directory (ADR-006), every knob (ADR-007), the Kite login (ADR-005), logging (ADR-015) |
| `egress.py` | the address the Kite requests leave from, and the run that does not start from an unregistered one (ADR-035) |
| `ui/` | the operator console: pages over `runs/`, the account files, the backtests, NSE's files and the settings, which it edits in `.env`; served on loopback; imports none of the above but the column lists and the readers (ADR-060, ADR-061) |

Where this port deviates from the book, or did, and it matters when you read
the code:

- The live ranking score is the annualised slope of a 90-day log-linear
  regression multiplied by its R², the default since `4d5c7ab`. A backtest
  with `--set score=blend` uses the sum of the 21, 63 and 126-day returns
  at equal weights, without R², since `e5fe55e`.
- The book brings every position back to its target size every second week.
  Here none is by default, and a trim limits what one holding may become
  (ADR-055).
- The ADRs have not caught up with that default: ADR-028, which proposed
  it, is Rejected, and ADR-030 is Proposed. Changing the score or a
  lookback again is a strategy ADR with the golden test as its evidence
  (ADR-016).

## 2. Your first hour

```sh
uv sync                      # Python 3.13 + all deps into .venv
uv run pytest                # the whole suite, a few seconds
uv run pre-commit install    # hooks: ruff, uv-lock, whitespace
cp .env.example .env         # add KITE_API_KEY / KITE_API_SECRET
```

Then look at what a run would do. `PLAN_ONLY=1` logs in, gathers the data,
decides every step and sends nothing: no order, no ledger row, no
`next_portfolio.csv`. The plan is in `runs/latest/` (every table, with
`orders.csv` all `PLANNED`) and on the console, one line per intent and a
closing summary by reason (ADR-022). It skips the weekday guard, so it works
any evening, and it wins over `ALLOW_KITE_EXECUTION`:

```sh
PLAN_ONLY=1 uv run --env-file .env stocks-on-the-move
```

A plan assumes every intent fills in full at the price it would be sent at,
so it is an upper bound on what the real run does when a limit order on a
`BE` name does not fill.

The plan, and every run before it, is also a page. The console (ADR-060)
reads the run directories, the ledgers and the backtests, and
shows the settings with the credentials removed; it computes nothing, so a
number on a page is the number in the file, in a table with at most four
decimals (ADR-062: point at it, or turn on "as in the file", for the rest):

```sh
uv run --no-env-file stocks-on-the-move-ui --env-file .env    # http://127.0.0.1:8766/
```

The band across the top says which mode a booking run from this `.env`
would be and where `RUNS_DIR` points, which is the paper-mode trap below
made visible. A run whose `run.json` still says `running` while its log has
been silent for ten minutes is shown as abandoned; the file is left alone.

The Today page opens with the week's three steps: the latest plan, the latest
booking run and the promote, and where each stands by the files. Below them is
the newest plan: what it would sell and buy, and what it found (ADR-064). A
run that says "completed" can have found something, so the two checks, the
address it left from and the ledger against Kite, always stand there, and a
check that was not made, or is not on record, is said to be so and never shown
as passed. A finding is that run's, at its time; the log has the figures, and
the page names none of them. A run's own page opens with the same.

Today starts a run too: a plan with one button, a booking run with another,
and a live environment asks you to type `LIVE` first. Enter in that field
starts nothing. On another day than `TRADING_WEEKDAY` the booking button is
off, since such a run ends at once. The console starts the same command as a
child process and sets `PLAN_ONLY` alone, so whether the booking run is paper
or live is the `.env` that the console goes by; `KILL_SWITCH=1` gets no
booking button at all. While the child goes, the page opens with its twelve
steps, its last line and its output, and with a button to the Kite login for
as long as it waits for one. The run a start made is known by the line `Run
artifacts → <path>` that it prints, so that line has to stay. It is printed at
INFO: under `LOG_LEVEL=WARNING` a run can send its orders and not be known,
and the page then says "run not identified", never that there was none. A
booking run that was started elsewhere is named and linked, and is to be waited for.

The Settings page edits that `.env` (ADR-061). The `--env-file` at the end of
the command is the console's own: it reads the file, and `--no-env-file` keeps
uv from reading one as well. What the shell had set before wins over the file,
as it does with uv; the page marks such a name and offers no edit. Started as
a run is, with `uv run --env-file .env stocks-on-the-move-ui`, the console
does all the rest and the page is read-only.

- *Two presses.* The first writes nothing and shows each change, what follows
  from it and what a booking run would be. The second writes. Where a run would
  send real orders and did not before, whatever the cause, you type `LIVE`.
  That goes for `KILL_SWITCH=1` too, which sells on paper or for real by
  `ALLOW_KITE_EXECUTION`, and for a `PLAN_ONLY=1` taken out, which is what
  kept a run from the shell a plan.
- *In force at once*, for the console and the next run it starts. Tabs that
  were open before have to be opened again; their buttons are refused.
- *By hand*, in `.env`, you change the two credentials and the settings that
  say where the account's six files, the session file and the two caches are.
  This is about where the files are and never about what is in them. After a
  change by hand every page says that `.env` was changed, and nothing starts
  until you press "Reload the settings".
- *Refused lines.* The console takes only lines that it and uv are sure to
  read alike (ADR-063) and refuses the whole file otherwise, by the line's
  number. The one you may meet: a comment behind a value with a quote mark in
  it, as in `RISK_FACTOR=0.002  # owner's`. Put it on a line of its own. uv
  can lose every setting below such a line, `ALLOW_KITE_EXECUTION=0` among
  them, and starts the run all the same.
- A setting's name is in capitals, in the file and in the shell: the console
  does not start with a `plan_only` beside `PLAN_ONLY`.

`mprocs` in the checkout (ADR-032, `brew install mprocs`) does the starting
for you: the console comes up with the browser tab, and `plan`, `check`,
`tests` and `hooks` wait in the list for `s`; `x` stops the selected one
and `q` quits everything. There is no booking row: a paper or live run
starts from the Today page or the shell.

When you want a paper run that books, two things to know before you press
enter:

- **The weekday guard.** `main()` exits immediately unless today, in IST, is
  `TRADING_WEEKDAY` (default 2, Wednesday), the run is a plan, or the kill
  switch is on. Override it to today.
- **Paper mode still writes the ledgers.** `ALLOW_KITE_EXECUTION=0` skips
  `place_order` but still appends to the trades ledger and rewrites
  `next_portfolio.csv`. Point `RUNS_DIR` at a scratch directory or you will
  corrupt the cash reconstruction for the real account (see section 4).

Create `.env.paper` with overrides and layer it over `.env`:

```sh
cat > .env.paper <<'ENV'
ALLOW_KITE_EXECUTION=0
RUNS_DIR=/tmp/sotm
ENV
TRADING_WEEKDAY=$(( $(TZ=Asia/Kolkata date +%u) - 1 )) \
  uv run --env-file .env --env-file .env.paper stocks-on-the-move
```

The run creates the directory, its two ledgers with headers and its state
file, starts from `STARTING_CASH` with no positions, and leaves its
artifacts there too (ADR-029).

To see that account on the console, give the layer to uv and the file to the
console. What the layer sets wins, and the page does not edit it:

```sh
uv run --env-file .env.paper stocks-on-the-move-ui --env-file .env --port 8767
```

Two things to know about it. A save from this console goes into the one `.env`
that the live console and the live command read too. So the review says what a
run is by that file alone as well, it asks for `LIVE` where that becomes real,
and the live console then asks for a Reload. And
`RUNS_DIR` moves only the files that follow it: where `.env` names one of the
six by a setting of its own, such as `TRADES_LEDGER_FILE`, a paper run with
this layer writes to that one. Name it in `.env.paper` as well.

Leave `CACHE_DIR` alone: the candle cache is plain market data, sharing it
saves a few thousand API calls, and the code repairs it if it is stale.

The first run of the day logs in to Kite (ADR-005). It prints the login URL,
opens it in your browser, and listens on `http://127.0.0.1:8765/` for the
redirect that Kite sends after you approve. For that to land, the redirect
URL of your app in the Kite developer console must be exactly that address.
If it is something else, paste the request token, or the whole redirected
URL, at the prompt instead; both work. The access token is then cached in
`~/.config/stocks-on-the-move/kite_session.json` (mode 0600) and reused
until it dies at 06:00 IST, so a retry or a second paper run the same day
needs no login. `KITE_FORGET_SESSION=1` discards the cache; the knobs are in
`.env.example`. Paper mode still needs this login because it pulls live
prices and history.

A live run has one more precondition, and it is outside the repository.
Zerodha accepts an API order only from an address registered on the Kite
developer account, and nothing else is address-checked: a plan or a paper
run works from anywhere. The owner's Mac has no fixed address, so live
orders leave through a WireGuard tunnel to a server whose static address is
the registered one. Activate the tunnel before a live run and deactivate it
after. Put the registered address in `.env` and the run checks it for you
(ADR-035):

```sh
KITE_REGISTERED_IPS=203.0.113.10    # yours, as registered; a second after a comma
```

Before the login, the run asks Kite's own host which address it sees. A run
that would send orders does not start from any other address, or when the
address cannot be established; it ends `aborted:egress_ip` or
`aborted:egress_unknown` with the remedy in the log, having sent and
written nothing. The kill switch stops on a wrong address too, since every
sell would be refused, but never because the check could not run. Paper
and plan runs only report, so a plan with the tunnel off tells you a live
run from there would not start. Empty, the default, turns the check off.
It checks once, at the start: a tunnel lost later in the run is still the
broker's to refuse.

A run takes a while, and nearly all of it is the candle download: one
request per name, paced at `KITE_HISTORICAL_RPS` (default 2.75 a second,
under the 3 Kite allows). At that pace the whole NSE universe, about 2,650
names, should take some 16 minutes and the NIFTY 500 about three; a slow
connection makes it longer (ADR-036). The download logs how far it has got
once a minute, which is also what keeps the console from calling a quiet
run abandoned.

That is the first run of a day. Each name is checked against Kite once per
IST date, so a second run the same day, a live run after the morning's plan
for one, makes no candle requests, takes a minute or two, and decides on
exactly the candles the first one read (ADR-037). `REFRESH_CANDLES=1` makes
a run download again all the same.

## 3. The pipeline, step by step

`main()` is numbered in comments. This is the same list with the functions
behind each step.

| # | Step | Functions | Notes |
| --- | --- | --- | --- |
| 1 | Weekday guard, log in | `main`, `authenticate` | In `main()`, before the login, so a non-trading day costs nothing. `authenticate` returns a `KiteBroker`; paper mode wraps it in `PaperBroker` |
| 1.5 | Egress address | `egress.check_egress`, `gate`, `report` | Between the guard and the login, when `KITE_REGISTERED_IPS` is set. A run that would send orders aborts from an unregistered address; the others report (ADR-035) |
| 2 | Load state | `outside.needed`, `read_portfolio`, `init_cash_balance` | First step of `run(ctx)`. Before anything else, a live run and a plan of one read the record of outside holdings, and end here if there was one and it cannot be relied on (ADR-053). Cash is reconstructed from ledgers, never stored |
| 3 | Token cache | `build_token_cache` | One `instruments("NSE")` call into `ctx.tokens`, then everything is a dict lookup |
| 3.2 | Account | `reconcile.read_account` | Where the run compares, a live run and a plan of one unless `RECONCILE=off`: the account's holdings and funds, two reads through the `Broker` protocol. A read that fails is an ERROR, and the comparison's entry in `run.json` then has the status `failed` and names the read. It never stops the run, which goes on and can still end well (ADR-042) |
| 3.5 | Kill switch | `liquidate_all` | Tries to sell every holding of the ledger, writes `OUT_FILE` with what remains, returns; with `PLAN_ONLY=1` it plans the liquidation and sells nothing. It compares first, by trading symbol alone since it has read no list, and no cause holds a sale back (ADR-042). Units of a liquid fund go last, and stay where section 4 says no order in a fund goes out: a doubt holds this run back too (ADR-056). A holding that is on the record of outside holdings, or cannot be told from what is, is not sold and stays in `OUT_FILE`; NSE's list is read for that alone, where the broker's rows leave a holding without an ISIN (ADR-053) |
| 4 | Universe | `NseArchives.symbols`, or the `UniverseSource` on the context | Public CSVs from NSE archives, no auth, with a last-good copy under `CACHE_DIR` for the day NSE is down (ADR-020); tests inject a `StaticUniverse`. Empty universe aborts the run |
| 4.5 | Compare | `reconcile.report` (`compare`, `unsettled_orders`) | The ledger against the broker, as soon as the list is read: each holding's quantity, matched by the ISIN NSE's list gives it, the cash, the day's booked trades and the orders of the day's earlier live runs. It writes `reconcile.csv`, an entry in `run.json` and one WARNING per difference, and corrects nothing. Under `RECONCILE=block_buys`, the default, a run that finds a difference, or cannot look, sends no buy and no top-up. The comparison holds back no sale (ADR-042; section 4); whose the holding is gets asked of every order all the same (ADR-053). What is on record as the owner's own is counted apart and is no difference (ADR-053) |
| 5 | Regime | `index_regime` (`index_snapshot`, `regime`) | Index close vs its 200-day simple moving average (ADR-024). Only gates buys, never sells. The read asks for 260 candles and is believed only when it is answered, enough, complete and recent; a read that fails a check ends the run here as `failed:RegimeReadError`, before anything is ranked or sold (ADR-041) |
| 6 | Bands, rank | `NsePriceBands.bands`, `get_universe`, `rank_step` (`gather_snapshots`, `evaluate`, `rank`) | The price bands first: NSE's daily list with a last-good copy, or the lookup on the context (ADR-034); then one candle read per instrument and holding into `ctx.snapshots`; scores, then qualifies; places every name by its rupee turnover and, with `UNIVERSE_MOST_TRADED` set, ranks only the first of them (`by_turnover`, `most_traded`, ADR-044); writes `universe.csv` and `ranking.csv`; see section 4 |
| 7 | Exits | `prune_portfolio` (`decide_exits`, then `trade`) | Runs every week, bull or bear. What sells a holding is below, under "Exit rules". A holding below `MIN_PRICE_BAND_PCT` is held and named: a WARNING, the `band` column, `stranded` in `run.json` (ADR-034). A holding that has left the most-traded names is judged at its own percentile while it is within the hold rank, and sold as `unranked:turnover` beyond it (ADR-044). With `PARK_CASH_IN=sell` every unit of a liquid fund is sold after them, `sell_all` (ADR-056) |
| 8 | Raise cash | `raise_cash_if_needed` | Only when a withdrawal drove cash negative. Units of a liquid fund first (ADR-056), then the worst-ranked holding first; no stock while an order of the day in a fund has no verdict, one kept outside the most-traded names at its own percentile (ADR-044); each sale is sized on the whole sale, at the price its order goes out at, with the DP charge counted once (ADR-040) |
| 9 | Resize | `resize_positions`, `size` | Off by default: with `RESIZE_AFTER_DAYS=0` only `FORCE_RESIZE=1` makes a rebalance (ADR-043, ADR-055). Above 0, when `strategy_state.json` records none or one that many days ago or more. It saves the date first, and makes none it cannot save (ADR-053). An increase into a disqualified name is skipped, a decrease is not held back for it (ADR-034). An increase at a price below the trailing stop is not sent, `SKIP:below_stop`, and a holding the ranking does not hold is asked here about its stop at the last close (ADR-046). With `UNIVERSE_MOST_TRADED` set, a holding the ranking does not hold is never increased, whatever keeps it out, and is decreased like any other: the refused increase reads `SKIP:disqualified:turnover`, `:price`, `:history` and so on (ADR-044). A holding this run tried to exit is not increased either, whether the exit's order was refused, went unfilled or filled in part: `SKIP:exit_wanted` in `sizing.csv` (ADR-047). Nor is one with a sale booked on the run's date, the withdrawal sale of step 8 for one: `SKIP:sold_today` (ADR-048). Nor is a ranked one beyond `CUT_OFF_PCT`, which the run keeps and would not buy: `SKIP:beyond_cutoff` (ADR-045). And no holding is increased when the comparison holds back the buys: `SKIP:reconcile` (ADR-042). An increase the cash does not cover is paid with units of a liquid fund, whole or not at all (ADR-056) |
| 9.5 | Trim | `trim_positions` | On every run that gets here, unless `TRIM_ABOVE_WEIGHT` is 0 or 1. A holding worth more than that fraction of equity, 0.15 by default (ADR-055), is sold down to `MAX_WEIGHT` of it, in any regime and with an empty ranking; every holding has a row in `trims.csv`. What it leaves alone is in section 3 (ADR-043) |
| 10 | Mark to market | `live_value` | Batched `ltp()` |
| 11 | Buys | `buy_candidates`, `size`, `trade` | Bull regime and cash > 0 only. Nothing beyond `CUT_OFF_PCT` of the ranking is bought: `SKIP:beyond_cutoff`, which a holding kept there reads too (ADR-045). Every order waits for the broker's verdict (`await_fill`, ADR-019) and books what filled. A limit BUY whose ask is over `MAX_ENTRY_SLIPPAGE_PCT` above the last, or into an empty book, is not sent (ADR-034), and neither is any BUY at a price below the name's trailing stop: `SKIP:below_stop` (ADR-046). A name sold this run is passed over, `SKIP:sold_this_run`, and so is one an earlier run of the day sold, read from the ledger's rows of that date: `SKIP:sold_today` (ADR-048). A candidate every other rule let through reads `SKIP:reconcile` when the comparison holds back the buys (ADR-042). Units of a liquid fund count as cash here and are sold for one purchase at a time; one whose money the account does not show reads `SKIP:not_credited`, and so does every one after it (ADR-056) |
| 11.5 | Park | `parking.park_cash` | Only with `PARK_CASH_IN` naming a fund: what is left buys its units, in any regime. `OUT_FILE` is written before that order and again in step 12. `parking.csv` says what was bought or why not (ADR-056; section 4) |
| 12 | Snapshot | `write_portfolio` | Writes `OUT_FILE`; the human promotes it to `PORTFOLIO_FILE`. A plan logs what it would hold instead |

### Filters and scoring (step 6)

Two questions, not one (ADR-033). First, **can the name be scored at all?**
It needs to be listed by Kite as `instrument_type == "EQ"` in segment `NSE`
with its base symbol in the list the run ranks (the NIFTY 500, or every NSE
equity with `USE_FULL_NIFTY_UNIVERSE=1`), to have
`max(MA_FILTER_100, LOOKBACK_LONG + 1, REG_LOOKBACK + 1)` daily candles, and
to come back with a score that is not `nan`. That is 127 candles; unless
`UNIVERSE_MOST_TRADED` is 0 it is never fewer than the 126 the turnover is
taken over, whatever a backtest does to the lookbacks. A name that fails any
of these has no momentum to place it by: it is **excluded**, it takes no
rank, and a holding in that state exits as `unranked:<cause>`. In `ranking.csv` it is
listed at the end with its rank, `pct_rank` and `score` left blank — blank
and not zero, because a zero would be a position in the ranking that was
assigned rather than measured, and zero is the middle of a list whose scores
go negative.

Second, **may the name be bought?** These are the entry filters, in order,
and the first one that fails names the verdict. The first two ask whether
the exchange will trade the name at all (ADR-034); the rest ask about the
price series.

1. Not a `BZ` or `SZ` series, an issuer that failed its listing obligations
   — `non_compliant`. `BE`, trade-to-trade under surveillance, is *not*
   refused: a weekly delivery rotation never sells intraday, and the
   limit-order path handles the series.
2. Daily price band at least `MIN_PRICE_BAND_PCT` (default 5 %) —
   `price_band`. A 2 % band is ESM Stage II, which trades only in periodic
   call auctions that no order from here can reach; 5 excludes that and
   nothing else, 10 also excludes every 5 % surveillance band. `No Band`
   passes, `0` disables. When neither NSE's list nor its copy could be had,
   the series stands in and every trade-to-trade name reads
   `price_band:fallback`.
3. Last close above the 100-day simple moving average (ADR-024) — `below_ma100`.
4. ATR(20) no more than `MAX_ATR_PCT` of price — `atr_pct`.
5. No single-day close-to-close move of `MAX_GAP_PCT` (default 15 %) or more
   in the last 90 trading days (ADR-025), `1` disables the rule — `gap`.
6. Last close not below the trailing stop the exit reads — `trailing_stop` —
   and there is a stop at all — `no_stop`. On the same candles the exit
   would sell a holding below it (ADR-046). Only settings that reach further
   back than a name's candles, such as `ATR_PERIOD=70`, leave one that has a
   score without a stop. There is no setting that switches this off.

None of them asks how much a name trades. That is the next rule's question,
and it asks it in rupees. Until ADR-052 a floor of 10,000 shares a day,
`MIN_VOLUME`, stood here as `volume`, a reason that run directories of
before still hold. It counted shares, so among the most-traded names it fell
mostly on expensive ones. `avg_vol_20` in `universe.csv` is the figure it
read, and no rule reads it now.

A name that fails one of these is **disqualified**, not dropped: it is still
scored and still takes the place its momentum earns it. Steps 9 and 11 read
the flag: a holding is not increased and a new position is not opened, each
with `SKIP:disqualified:<reason>`. What the filters read ends at the last
close; an order goes out at a later price, and that price is asked about the
stop once more when the buy is about to be sent (section 4). Which of the
two lists the ranking actually holds is `rank_scope` in `StrategyParams`:
`universe`, the live default, ranks every scoreable name with its
qualification beside it, so a name's place is its momentum and nothing else;
`qualified` is the opt-out that ranks only the buyable names, as the strategy
did before ADR-033. Note what the default means for `CUT_OFF_PCT` and
`HOLD_CUT_OFF_PCT`: they now divide every scoreable name of the list, or of
the most-traded names when that rule is on, and not the names that happened
to pass the filters. Their width no longer moves with market breadth — and
the same percentage covers many more names than it used to.

**The most-traded names** (ADR-044, on by default since ADR-052) are a
question between the two: `UNIVERSE_MOST_TRADED` is 500, and 0 turns the rule
off. With 0 on the whole exchange nothing keeps out a name that hardly trades,
and a live run, or a plan of one, logs a WARNING that says so. A name's
turnover is the median of close times volume over its own last 126 candles,
and `turnover_rank` is its place by it among the names of the list. Both are
the last two columns of `universe.csv` on every run, the mode on or off. With
it on, a name with a score is ranked only when its place is within the count
and its last close is at least `UNIVERSE_MIN_PRICE` (default Rs 10). Any other
reads `excluded`, `turnover` or `price`, and takes no place, so the two
cut-offs divide the names that are left: of 500, the first 100 may be bought
and the first 175 held. A name with fewer than 126 candles, or a median that
is not above zero, has no turnover and no place.

A holding that has left those names, by its turnover or by a close under the
floor, is **kept** on two conditions: it has a score, and its
`turnover_rank` is within `UNIVERSE_HOLD_RANK`, by default one and a half
times the count. A holding under the floor is held to that rank like any
other. A kept holding is not in the ranking or its count. `ranking.csv`
lists it after the ranked names, with its score, the percentile that score
would have and no rank. The run's log has one line with the size of the set,
the turnover of its last name and the holdings kept outside it.

**Before the first run with the mode on, or with a smaller count, make a
`PLAN_ONLY=1` run** and read that run's `exits.csv`. Unless its ranking is
empty, the first run with the mode on tries to sell, in one go, every holding
beyond the hold rank, and judges the rest against a cut-off of
`HOLD_CUT_OFF_PCT` of the count, 175 names of 500 at the default 35%. For a
portfolio built on the whole exchange that can be most of it.

Every instrument's verdict — `ranked`, `disqualified` or `excluded`, with the
rule that stopped it (`history`, `non_compliant`, `price_band`, `below_ma100`,
`atr_pct`, `gap`, `trailing_stop`, `no_stop`, `insufficient_data`,
`error:<type>`, `turnover`, `price`) and every metric measured whatever
failed — is a row in the run's `universe.csv` (ADR-006), so a symbol
disappearing from the ranking is a file open, not a re-run at DEBUG.

### Exit rules (step 7)

A holding is sold when any of these hold:

- it is not in the ranking at all — there was no score to place it by, or it
  left the index; `exits.csv` says which as `unranked:<reason>` (ADR-025).
  With `UNIVERSE_MOST_TRADED` set, one whose place by turnover is beyond
  the hold rank is `unranked:turnover`, and so is one that has a score and
  no turnover figure: one bad volume among its last 126 candles is enough.
  One within the rank is judged by the rules below at its own percentile
  (ADR-044),
- its percentile rank is worse than `HOLD_CUT_OFF_PCT` (default top 35 %),
  over whatever `rank_scope` put in the list; `rank_cutoff` in `exits.csv`,
- its close is at or below its 100-day moving average,
- a single-day close-to-close move of `MAX_GAP_PCT` or more in the last 90
  trading days (ADR-025).
- trailing stop: close is more than `EXIT_MULTIPLE` ATRs below the 40-day
  rolling maximum close. `stop_level` in `rules.py` is that level for the
  exit and for the two tests of a buy (ADR-046). A fall since the last close
  sells nothing here: it stops a buy, and the exit waits for the close.

**A name is bought in the top 20% and held in the top 35%** (ADR-045).
Between the two a holding is kept and not added to, and a name that is not
held is not bought. `HOLD_CUT_OFF_PCT=0` is one cut-off for both, the rule
of before: the next run whose ranking is not empty then asks for the sale of
every holding between the two, so read a `PLAN_ONLY=1` run first. 1 never
sells on rank. A hold cut-off tighter than `CUT_OFF_PCT` would sell what the
run may buy, and the run refuses to start with one. A leader gives back more
before it is sold than it did under one cut-off; the ADR has how much, and
why the wider one is the default all the same.

The ATR ceiling is deliberately **not** here. It was chosen to keep a name
out of a new position, not as a reason to close a working one; before ADR-033
it was an exit only because failing it dropped a name out of the ranking
(ADR-033). Nor are the two tradability rules
(ADR-034). A holding whose band has fallen below `MIN_PRICE_BAND_PCT` trades
only in periodic call auctions, which no order from here can reach, so it is
held and named for you — a WARNING, the `band` column of `exits.csv`,
`stranded` in `run.json` — and its exit is by hand.

Sold symbols go into `ctx.portfolio.sold` and are not bought back in the
same run. A holding that should be sold but cannot be priced (no quote, no
last price) stays exactly as it was, with a WARNING and a `SKIP:no_price`
row in `exits.csv`: a position changes only when a trade was placed, in
every path (ADR-017). If the ranking is empty the prune step is skipped
entirely, as a guard against liquidating everything on a bad data day.

### Sizing (steps 9, 9.5 and 11)

`target_shares` = `account_equity * RISK_FACTOR / ATR`, capped so no
position exceeds `MAX_WEIGHT` of equity. Equity is cash plus mark-to-market
value and is recomputed after every buy. When the cash covers less than
`MIN_POSITION_FRACTION` (default one half) of a candidate's target, the name
is passed over with `SKIP:below_min_fraction` and the next candidate is tried;
above it, the code buys as many shares as the cash covers (ADR-026). `1` is
the book's rule, full positions only; `0` buys any fragment.

**What limits a holding after it is bought** is one of two rules (ADR-043).
The trim looks on every run for a holding above `TRIM_ABOVE_WEIGHT` of
equity, 0.15 by default, and sells it down to `MAX_WEIGHT`. The line must be
above `MAX_WEIGHT`. The size rebalance, off by default, moves every holding
back to its target when the last one is `RESIZE_AFTER_DAYS` old. With the
rebalance off and no trim the run refuses to start; `TRIM_ABOVE_WEIGHT=1` is
how you say that you want no limit. Changing either one changes what the
next run trades: read a `PLAN_ONLY=1` run first.

**The three defaults go together** (ADR-055). At `RISK_FACTOR` 0.002 the
account was about four fifths invested over the ten years replayed, where
the 0.001 of before left about half in cash, and its falls were deeper.
Without a rebalance a holding keeps the shares it was bought with: a new
`RISK_FACTOR` sizes new positions alone, and `FORCE_RESIZE=1` on one run
asks for the old ones to be brought to it. The strategy of before ADR-055 is
`RISK_FACTOR=0.001`, `RESIZE_AFTER_DAYS=12` and `TRIM_ABOVE_WEIGHT=0`, all
three.

The trim sells on a valuation, so it is careful with it. One batch of quotes
gives every weight; a holding with no quote counts at its last close and is
not sold. When a holding has neither, or the equity is not above nought,
nothing is trimmed (`SKIP:unvalued`, `SKIP:no_equity`). Unlike the
rebalance it has no date to keep it from going twice, so it leaves a holding
where a sale may have gone out without being booked: an earlier live run of
the day left an order that may have filled, of any stock
(`SKIP:orders_today`), or the comparison with the broker did not bear out
the ledger's count, or the instrument list no longer names the holding
(`SKIP:unconfirmed`). Do not soften those two: a run that dies between a
fill and its booking would sell the same shares again. A
holding sold or tried today is left too (`SKIP:sold_today`,
`SKIP:sale_tried`). With `RECONCILE=off` a sale never booked can still be
repeated on a later day.

## 4. Design decisions you should not undo

**Every broker call goes through the `Broker` protocol** in `broker.py`
(ADR-008). `KiteBroker` paces each kind of call by its own rule (ADR-036):
candle downloads at `KITE_HISTORICAL_RPS` and outside every other gap;
quote and last-price calls at `KITE_QUOTE_RPS`; and every call but a candle
download at `KITE_RPS` after the one before it, which is the gap between an
order and the poll that follows. It retries HTTP 429 with exponential
backoff and raises `BrokerError` when the retries run out. A read that
loses its connection is tried three times; **an order or a cancel never
is**, because the first attempt may have reached the exchange. For the
same reason **an order or a cancel is tried again only on a 429 by its
status**, which says the request was turned away: a read is also tried
again on Kite's words for a rate limit under any status, and a send never
is (ADR-049). Do not add
a pause of your own around a broker call. Never touch `KiteConnect` outside
that adapter; no module but `broker.py` and `kite_auth.py` imports
`kiteconnect`.

**The universe list has a last-good copy.** `NseArchives` writes every
successful fetch to `CACHE_DIR/universe-<name>.txt` and reads it back, with a
WARNING naming its age, on the day NSE archives are unreachable (ADR-020). An
empty universe still aborts the run; the copy only stands in for an outage,
never for a missing list.

**The price-band list has one too, and a floor under it.** `NsePriceBands`
walks back from the run date to the last published `sec_list_DDMMYYYY.csv`
(the run date's own appears only after the day), keeps it at
`CACHE_DIR/price-bands.csv` dated with the file's date, warns on the copy's
age and again past ten days, and with no copy at all returns the fallback
rung, where the series stands in for the band (ADR-034). It is fetched with
`urllib`, a browser agent and a timeout: NSE's archive holds a connection
from Python's default agent open indefinitely. A `RunContext` with
`bands=None` reaches this live source; tests, the golden run and the
backtest inject `NO_BANDS`, the permissive lookup, as they inject
`StaticUniverse`.

**Rules are pure functions of a snapshot and the parameters** (ADR-021).
`take_snapshot` in `context.py` is the one place the candle store is read, and
`gather_snapshots` in `pipeline.py` calls it for a run: one frame per
instrument and per holding, turned into a `Snapshot` with every derived value
a rule needs. `evaluate`, `rank`, `exit_check`, `trailing_stop`,
`size` and `regime` in `rules.py` take a snapshot and a `StrategyParams` and
nothing else, which is what lets a backtest call them. Do not give a rule the
context, the broker or the settings back.

**The most-traded rule narrows the ranking; it is not an entry filter**
(ADR-044). `most_traded` takes a name out before `rank` sees it. The same
test inside `disqualification()` would leave every illiquid name in the
ranking and the cut-off as wide as the exchange. What the rank step finds
of the holdings the ranking does not hold goes to `ctx.unplaced`, and steps
7, 8 and 9 read it there. Step 9 works out for itself which holdings those
are and increases none of them, so do not give it a list to trust. The
turnover can cost a name its place, and must never fail its snapshot: a
failed snapshot sells the holding. The same goes for the average of the last
20 volumes, which costs a name nothing (ADR-052).

**Instrument tokens come from one `instruments()` download per run.**
`token_of` is a lookup in `ctx.tokens` with a single fallback scan, and
`KiteBroker` memoises `instruments()` per exchange. Do not reintroduce
`quote()` for token resolution; it was the main source of rate-limit errors.

**A run decides on candles dated before its own date** (ADR-037). A run on
Wednesday ranks, exits, sizes and reads the regime on candles through
Tuesday, whatever hour it starts: `CandleStore.get` ends its window the day
before the run's IST date, never asks Kite for the run day's candle, and
drops one that an older cache file still holds. In market hours that candle
is part of a day, and the same evening Kite has not finished it. The
backtest reads the same way. Order prices, limits and the portfolio's value
stay live, and so does one test, of a buy's price against the trailing stop
at the last close (ADR-046); it can stop a buy and decides nothing else. The
run's date is the date it started on, so a download that crosses midnight
does not change what the later names are decided on. Do not move the
window's end back to the run date.

**Candles are cached per instrument token in `CACHE_DIR/<token>.csv`.**
`CandleStore.get` (`candles.py`) fetches incrementally and, on every update, re-downloads a
30-day overlap and compares the first overlapping close with the cache. A
mismatch means a split or bonus rewrote history, so the cache file is
deleted and the full history re-fetched. If you change the CSV schema, delete
the cache directory.

**A name is checked against Kite once per IST date** (ADR-037). After a file
has been fetched and validated the store appends its token to
`CACHE_DIR/checked-YYYY-MM-DD.txt`; a token on today's checklist is served
from its file with no request, and other dates' checklists are deleted when
today's is first written. A file counts as current because it was checked
today, never because of the date of its last row: a cache restored from a
backup, or fetched the evening before a split, would pass the second test
and fail the first. A file that is missing is fetched whatever the checklist
says. What Kite corrects after the day's check is not seen until the date
changes, unless the run is given `REFRESH_CANDLES=1`, which throws today's
checklist away and builds it again.

**The regime's index read is checked before it is believed** (ADR-041). It
is the first candle read of a run, and nothing is ranked or sold until it
passes four checks. *Answered*: the index is read with `must_answer`, so a
cached file Kite gave no rows for today is refused, where a stock's is
served, and its token stays off the checklist so the next run asks again.
*Enough*: 200 candles; the read asks for 260 (`regime_history_days`), a
390-day window, because the 300-day one held fewer than 200 sessions in
years of many holidays. *Complete*: each of the last 200 closes is a
number; the average skips a missing one without a word. *Recent*: the last
candle is no more than 7 days before the run's date. A failed check raises
`RegimeReadError` after one ERROR line naming the check, and the run ends
`failed:RegimeReadError` with nothing decided. `run.json` records `rows`
and `last_candle` beside the regime. Running again the same day asks Kite
again only after an unanswered read. After the other three Kite did answer,
the index is on the day's checklist, and a second run reads the same file
with no request: give it `REFRESH_CANDLES=1`. Do not turn a failed read
into a bear regime or a run that only sells: on a data fault the exits
misfire too. The stock reads have none of these checks yet.

**Cash is reconstructed, not stored.** On every run,
`ctx.portfolio.cash = STARTING_CASH + sum(cash_ledger.amount) + sum(trades_ledger.cash_delta)`.
The two ledgers are the source of truth for cash, which means:

- never hand-edit `runs/trades_ledger.csv`,
- to deposit or withdraw, append a row to `runs/cash_ledger.csv`, record it
  on the console's Account page, which appends the same row (ADR-031), or
  set `ENV_CASHFLOW` for exactly one run. It appends a dated row every time
  the process starts with it set, so never leave it in `.env`,
- if you change `STARTING_CASH` you change the meaning of every historical row.

**A step decides, the executor trades, the portfolio applies** (ADR-022).
A step turns its decisions into `TradeIntent`s and hands each to
`execution.trade`, which runs it through the context's executor and books
what filled. `BrokerExecutor` sends the order and waits for its verdict;
`PlanExecutor` sends nothing and reports a full fill at the price the order
would have gone out at. `Portfolio.apply` is the one place a position
changes, by what filled and never by what was asked; do not put position
arithmetic back into a step.

**A trade is booked only after the broker confirms the fill** (ADR-019).
`_place` sends the order, keeps the id, and `await_fill` polls the status
until it is `COMPLETE`, `REJECTED` or `CANCELLED`, cancelling at the timeout.
What reaches the ledger and the portfolio is the filled quantity at the
broker's average price, never the requested quantity at the price seen. A
`Fill` with zero filled means the order was sent and came to nothing; `None`
from `trade`, `safe_buy` or `safe_sell` means nothing was sent at all. An
answer with a quantity or an average that cannot be read does not end the
run: the quantity is not known, its cell in `orders.csv` stays blank, and an
average that is no price is replaced by the price the order was made at.

**Charges and slippage are booked at trade time** (ADR-040).
`record_trade` books what the broker charges on an NSE delivery trade,
from the schedule in `charges.py`: 0.1187% of a buy's value, and 0.1037%
of a sale's plus a DP charge of Rs 15.34 on a stock's first sale of the
day. Slippage is booked beside it: `SLIPPAGE_PCT` for a paper fill and
zero for a live one, whose average price already contains it.

- **`CHARGE_MODEL=flat`** books `FEES_PCT` on every trade, as every row
  was booked before. `FEES_PCT` is read under `flat` only.
- **`fees_pct` in the ledger is the row's own figure**: its charges over
  its value, to ten decimals under the schedule. A Rs 2,000 sale reads
  0.87%. `cash_delta` is the authority; cash is its sum.
- **The DP charge is booked once for a stock and a date**, counting the
  ledger's rows of that date, so a second run of the day does not pay it
  twice.
- **Planning asks the same functions.** `gross_cost_for_buy` and
  `net_proceeds_for_sell` add `SLIPPAGE_PCT` as a cushion, so what a step
  expects a trade to cost is what the ledger then books.
- **The schedule knows delivery trades only.** A stock bought and sold
  on one day is charged intraday brokerage by Zerodha. The ledger books
  delivery charges and logs a WARNING naming the stock. The broker also
  takes a second DP charge for a sale in the auction market, and on a
  settlement holiday. Account-level debits, the annual maintenance
  charge for one, go into the cash ledger by hand.
- **A rate that changes** is changed in `charges.py` with its date and
  the table in `tests/test_charges.py`, in a commit that names ADR-040.

The ledger is the model of the account, not a broker statement.

**Order type depends on the NSE series.** Plain `EQ` names use market orders
priced from a batched `ltp()`. Each goes out with Zerodha's own market
protection, `market_protection=-1`, without which Zerodha rejects it
(ADR-057). Zerodha measures the range, 0.5% to 2% by the share's price, from
its own price when it places the order. What does not fill stays open as a
limit order. The run asks for it to be cancelled after
`FILL_TIMEOUT_SECONDS` and checks the result; an order without a final
status is to be looked up in Kite's order book. Series in `NO_MARKET_SERIES`
(`BE`, `BZ`, `BT`, ...) trade in a no-market-order segment, so they get
limit orders at the best bid or ask from a `quote()` depth call. `series_of`
and `base_symbol` do the
parsing; both are unit tested. A limit BUY is not sent when the ask sits more
than `MAX_ENTRY_SLIPPAGE_PCT` above the last price or the book is empty; a
SELL is never held back for its price, because an exit that does not go out
leaves the risk on (ADR-034). What does hold one back is that the holding may
be the owner's (ADR-053, below). A BUY of either type is not sent when the
price it would go out at, the last price or the best ask, is below the name's
trailing stop at the last close, or when the name has none (ADR-046).
`sendable` asks this before the cash, of every buy a step makes, with no
further call to the broker, and a replay asks it of the date's fill price. The
reason an intent was not sent is on `portfolio.refusals` and in the tables as
`SKIP:spread`, `SKIP:empty_book`, `SKIP:no_price`, `SKIP:below_stop`,
`SKIP:no_stop`, `SKIP:no_cash`.

**All scheduling is IST.** The weekday check and the rebalance cadence use
`ist_now()`, the candle window ends the day before the run's IST date
(ADR-018, ADR-037), and candle dates are timezone-aware IST.

**Run artifacts are diagnostics, not state.** Every run past the weekday guard
writes `runs/<date>/<time>-<mode>/` (ADR-006): the universe verdicts, the
ranking, the exit reasons, the target sizes, the buy candidates, the portfolio
before and after, this run's trades, the log, and `run.json` with the settings
(credentials removed), the regime and the closing numbers, under `egress` the
address the run left from when the check is on (ADR-035), and under
`kite_calls` what the broker asked of Kite: requests, 429s, connection retries
and seconds, per kind of call (ADR-036). `runs/latest` points at the newest. A
run reads what other runs left for one thing only: the comparison and the trim
look at the `orders.csv`, and the settings in `run.json`, of the day's earlier
runs (ADR-042, below; ADR-043). `stocks-on-the-move-outside` looks at the same
two files of every live run on disk (ADR-053). The tree is git-ignored, and a
failed write is a WARNING, never an abort, with one exception: a live order
whose row cannot be written to `orders.csv` is not sent. Since ADR-029 the
same tree holds, at its root, the six state files the strategy does read;
nothing under `runs/` is versioned, and the owner backs it up (section 5).

**The ledger is set against the broker before the run decides** (ADR-042).
The ledger is a model, and until this nothing checked it: a snapshot that was
not promoted, a fill that was never booked or a share the exchange moved to
another series went unseen. A live run, and a plan of one, now reads the
account's holdings and funds at step 3 and compares at step 4. A holding is
matched by the ISIN NSE's list gives its base symbol, under whatever symbol
and exchange Kite reports the row, and by trading symbol where the list has
none. `RECONCILE` says what a difference does:

- `warn`: report it and hold nothing back. A holding the exchange moved is
  still followed (below), so the run can trade under a new symbol.
- `block_buys`, the default: the same, and a run with a cause sends no buy and
  no top-up. No cause holds back an exit or a decrease; whether the holding
  may be the owner's is asked of those too (ADR-053, below). The causes, each
  named in `run.json`: a read that failed, a cash figure Kite did not give, a
  cash shortfall beyond `RECONCILE_CASH_TOLERANCE`, a quantity that differs, a
  holding at the broker that neither the ledger nor the record of outside
  holdings has (below), a holding of the ledger that is on that record or
  cannot be told from it, a holding the instrument list no longer names that
  could not be followed, a trade booked today by an earlier run, and an order
  of an earlier live run today whose row does not say finally that nothing
  filled.
- `off`: neither read is made, but for one of the holdings where there is a
  record of outside holdings (ADR-053).

`block_buys` is the default since ADR-051. ADR-042 had it wait for one run:
the owner's plan on a quiet day, which sets the quantities Kite reports
against what the ledger holds. ADR-051 set the default before that run, and
the check is made by the first run that can make it; ADR-054 keeps it, and the
check of the cash, open. So the reading it tests, that Kite's settled and T+1
quantities together are the shares owned, is untested until a run has compared
every holding of the ledger and found each to agree. One holding that agrees
is not the portfolio, and a run in which no holding had T+1 shares has tested
the settled quantity alone. Until then a quantity that differs may be the
reading's fault and not the ledger's. It holds back the buys either way: look
at Kite's holdings page. If a holding that was compared reads `fewer` or
`more` while that page has the ledger's quantity, the reading is wrong: follow
ADR-054, and run under `RECONCILE=off` until the default and the switch for
moved holdings are set back. A paper run never compares, since its ledger
records trades that were never sent, and a replay sets `RECONCILE=off`. A kill
switch compares and holds no sale back but one of a holding the record speaks
against. What may be logged of the account is what rule 9 lists and nothing
else: a holding the ledger does not have is counted, never named.

**What in the account is not the strategy's is on record** (ADR-053). An
account may hold shares of the owner's own beside the strategy's. Nothing Kite
reports of a holding says who bought it: a tag is on an order, and the order
book lasts a day. So the owner says it once for each such holding, with

```sh
uv run --env-file .env stocks-on-the-move-outside
```

It logs in, reads the holdings, NSE's list and the strategy's own files,
prints the symbols it would put on record and those it would take off, and
writes `runs/outside_holdings.json` when `yes` is typed. It sends no order.
Use it again on the trading day after you buy or sell something by hand. Once
Kite reports a purchase, a holding that neither the ledger nor the record has
counts as `broker_only`, and a run buys nothing under `block_buys`. Where a
snapshot that was not promoted leaves that stock in the ledger, the strategy
may take your shares for its own and sell them: settle the portfolio file
first. `--remove SYMBOL` takes one off that is still there. A stock the
strategy's own records have a purchase of is not offered, since its shares may
belong in the portfolio file; `--mine SYMBOL` offers it all the same.

- Take one off with `--remove` only when it is to be protected no longer.
- Use `--mine` only once you know that the purchase on record does not account
  for these shares. Look up each order it asks about before you answer.
- What you buy by hand today may not be among the holdings a run reads, and
  nothing then keeps the strategy from the same stock. Place no order by
  hand in a stock it might trade that day, and use the command on the next
  trading day, before the strategy runs.

What a run then does, in `execution.sendable`, which every order passes
before its price is asked:

- **It opens no position in a stock the account or the record has**, whatever
  the setting of `RECONCILE` that reads the holdings:
  `SKIP:outside_portfolio`, or `SKIP:no_isin` where the two cannot be told
  apart. The buy goes to the next name in the ranking.
- **It neither sells nor increases a holding of the ledger that is on the
  record too** (`SKIP:ownership_conflict`), nor, once the record has an
  entry, one whose ISIN it cannot tell (`SKIP:ownership_unresolved`), a kill
  switch's sale included. That holding stays, with a WARNING, and is a cause
  under `block_buys`. Settle `current_portfolio.csv` first: the command takes
  nothing off the record that may be a holding of the ledger.
- **A holding on the record that the ledger does not have is counted**,
  `outside` under `reconcile` in `run.json`, without its quantity, and is no
  cause. Its symbol can stand in the candidates' table, beside
  `SKIP:outside_portfolio`, where the strategy would have bought it.

Which security a symbol is, `Ownership.same_as` says from NSE's list and the
broker's rows together, so a changed symbol, series or ISIN is followed as far
as either ties it. The record belongs to one account, by its client id. Once
it was made, `strategy_state.json` says so (`outside_record`), and a live run,
a plan of one or a kill switch that finds it gone, unreadable or of another
account ends at step 2 and sends nothing. There is no setting that overrides
this. Look first at which account you are logged in to, and put that account's
record back from a backup if there is one. The command writes over no record
it cannot read and over none of another account. A record that is lost it
makes again: it shows the ledger's holdings and asks whether all of them are
the strategy's, so settle the portfolio file before you say so. Leave
`strategy_state.json` and its mark as they are: without the mark a lost record
looks like one there never was, and a run goes on without it. The command and
a run that is not a plan hold one lock, `outside_holdings.json.lock`, so the
record never changes under a run.

**Every live order leaves a row before it leaves** (ADR-042). `_place`
writes the order's row to `orders.csv` as `SENDING` and only then sends it.
The row becomes `PLACED` with the broker's id and then the broker's verdict;
it becomes `REFUSED` when the send ended on a 4xx of Kite's, and stays
`SENDING` when the send got no answer that says what became of it. One 4xx
is no refusal: a 429 is a rate limit and is tried again, and a send that got
nothing but 429s through every attempt stays `SENDING` (ADR-049).
An order whose row cannot be written is not sent and the run ends
(`OrderNotRecorded`), under every setting of `RECONCILE` and for a kill
switch's sale too: a live run with no run directory sends nothing. Every
rewrite of the table goes to a new file that is flushed and renamed over the
old one. This is what lets a later run of the day know that an earlier one
may have bought: a row that is not final with nothing filled holds back its
buys under `block_buys`.

**A holding the exchange moved to another series is followed** (ADR-042).
All of this must hold: Kite's instrument list no
longer has `XYZ`; exactly one NSE instrument shares that base symbol,
`XYZ-BE` say; that one is a share in `EQ`, `BE` or `BZ`, as the holding's own
symbol is; and the broker has a holding with the ISIN NSE's list gives
`XYZ`. Where the portfolio has more than one position of that base symbol,
the one already under `XYZ-BE` among them, they must together be the
broker's quantity, and are then carried as one. Anything short of that is
`unresolved`, is left as it is, and is a cause under `block_buys`.

The run carries the holding as `XYZ-BE` once the comparison is made, and a
comparison that fails leaves every position as it was. A run whose read of
the holdings or of the funds failed follows nothing. A trade booked today
under `XYZ` counts as a trade of `XYZ-BE`: the day's sale still holds back a
buy and has paid the DP charge. A run under `warn` follows as one under
`block_buys` does, so `warn` is no longer a run that trades exactly as it
did before there was a comparison.

`FOLLOWS_MOVED_HOLDINGS` in `reconcile.py` switches the lookup; it was set
with the default (ADR-051, ADR-054) and is not a setting. `RECONCILE=off` is
the one setting under which nothing is followed.

**Units of a liquid fund are cash that earns, and no position** (ADR-056).
A row of `current_portfolio.csv` whose symbol is in the table of `funds.py`
goes to `ctx.portfolio.units`, whatever the settings say. So:

- **Every figure of the account counts them, and no stock rule sees them.**
  `ctx.portfolio.held` is positions and units together: the portfolio
  files, the equity, the comparison with the broker and the question of
  whose a holding is read that. The ranking, the exits, the sizes, the
  trim, the stop and `MAX_POSITIONS` read `positions`. A new reader of the
  portfolio has to choose one of the two.
- **`parking.py` alone trades them.** `execution.sendable` refuses a fund's
  symbol to anyone else (`liquid_fund`), for a fund's order is always a
  LIMIT order at the best ask or bid, and never goes by the last price.
- **No order in a fund goes out on a doubt.** `parking.start` looks once,
  after the comparison. The units must be the broker's quantity, nobody
  else's and unpledged, and no earlier run of the day may have an order that
  filled or may have. The doubt it finds is a WARNING and stands under
  `parked` in `run.json`. From then on an order of the run's own without a
  verdict stops every further one. This holds for the kill switch too: it
  names the units it leaves, and they are yours to sell in Kite.
- **A fund's fill is booked only when it can be one.** A filled quantity that
  is no whole number, or is more than was asked, books nothing and leaves the
  order without a verdict. A stock's is booked as ADR-019 and ADR-042 say.
- **After a sale of units a stock is bought only with money the account
  shows.** A live run sells the fewest units that cover a purchase, once
  every other test has let it through. It then reads the account's funds
  until `live_balance` shows the money, for as long as it waits for a fill,
  and prices and tests the stock again. Where the money does not show it
  buys nothing more in that run. A plan and a paper run take the money as
  there at once.
- **Units are bought and sold on different days**, whichever fund they are
  of. A day with a sale parks nothing: what is left over waits for the next
  run, and so does a change to another fund.
- **Without a last price units count at the fund's last close**, at the start
  and on the kill switch's path too, where a stock counts for nothing. The
  equity a run ends with and `value_after` under `parked` are one valuation.
- **The fund must be the strategy's alone.** One you hold yourself in the
  same account is on the record of outside holdings, and the run then buys
  none of it (`SKIP:outside_portfolio`). Name another of the table.

To turn it on, put `PARK_CASH_IN=<symbol>` in `.env` and make a plan first:
`parking.csv` in its directory has the order it would send. To stop buying,
set `none`: the units stay, and go for later purchases. To be rid of them set
`sell`, and leave it there until a snapshot without them is promoted, since
under `none` what is left would again be sold for purchases. Take no fund out
of the table: a portfolio may still have it.

**Configuration is one validated object.** `settings.Settings` (ADR-007) holds
every environment knob with its type, default and, where a wrong value is
dangerous, its range. `main()` loads it once with `Settings.from_env()` and
puts it on the `RunContext`; importing the module reads nothing and
creates nothing. A bad value refuses to start with the variable named;
`uv run --env-file .env python -m stocks_on_the_move.settings --check` shows
what a run would see. Tests build one with `Settings.from_values(...)`; see
`tests/conftest.py`.

**No module-level mutable state.** Everything a run mutates lives on the
`RunContext` (ADR-008): `ctx.portfolio` holds positions, the units of a
liquid fund, cash and the names sold this run; `ctx.tokens` the instrument
tokens. `run(ctx)` can be called as often as you like with fresh contexts,
which is how the pipeline tests work.

**The store of NSE's files belongs to the backtest, and knows nothing of a
later day** (ADR-039). Four things hold it together:

- **The import boundary.** `nse_history.py` imports the settings, the
  logging and `files.py`, for its lock (ADR-060), and nothing else of the
  package. Only `backtest.py` imports it.
  Nothing the weekly run or the console imports brings in either of the
  two, and `tests/test_nse_history.py` holds each of these.
- **Prices as of the date.** A replay asks the store for a run date and is
  given the companies, their names and their candles as that date had
  them, on that date's share basis. A split of a later day is not in an
  earlier price. Do not carry a factor back over a whole candle file: a
  decision of the past would then know of a later action.
- **Nothing is adjusted without a record.** A fall with no record of NSE's
  stays in the price, as a real loss does. What NSE's records miss or give
  late goes into `docs/nse-overrides.csv`, one row a fact, and every row
  names a source the owner has checked. Add no row without one.
- **A result names its store.** `manifest.json` digests every file of a
  build, and a summary carries that digest. A store that has changed
  since it was built stops a replay: build again, and edit no file in it.
- **A replay stops where it cannot say what is held.** Four cases end it:
  two companies of one date under one symbol; a symbol that ends as a
  series does, such as `ACME-BE`; a holding that no instrument of its run
  date names; and a link that joins a holding to a company which has had
  an action since the holding last traded, so that its share count or the
  cash it was due is uncertain. The owner chose each stop over a holding
  misvalued in silence. Do not soften one into a warning.

## 5. Files and their lifecycle

| File | Written by | Read by | Notes |
| --- | --- | --- | --- |
| `runs/current_portfolio.csv` | you | step 2 | `SYMBOL,QUANTITY`, no header. The units of a liquid fund are a row like any other (ADR-056) |
| `runs/next_portfolio.csv` | step 12 | you | Copy over `current_portfolio.csv`, by hand or from the console's Promote page (ADR-031); it already holds the fills the broker confirmed (ADR-019) |
| `runs/cash_ledger.csv` | you, or `ENV_CASHFLOW` | step 2 | `date,amount,note` |
| `runs/trades_ledger.csv` | every confirmed fill | step 2 | Append-only; filled quantity and the broker's average price (ADR-019) |
| `runs/strategy_state.json` | step 9, before a rebalance is made; `stocks-on-the-move-outside`, once | step 2, step 9 | `last_resize_date` (ADR-043) and `outside_record`, that there is a record of outside holdings (ADR-053). Git-ignored like the ledgers and never written by hand. A live run that needs it and cannot read it ends at step 2; a rebalance whose date cannot be saved is not made |
| `runs/outside_holdings.json` | `stocks-on-the-move-outside`, once `yes` is typed | step 2, and each order | The holdings of the account that are not the strategy's: the client id and, for each, its ISIN, its symbols and the date, no quantity (ADR-053). Never written by a run or by hand. Back it up with the rest: without it, once it was made, a live run ends at step 2. Beside it `outside_holdings.json.lock`, empty |
| `.env` | you, and the console's Settings page (ADR-061) | every command, through uv; the console by itself | The two credentials and the settings. Ignored by git, as is the empty `.env.lock` beside it, which keeps two consoles from saving at once |
| `.cache_candles/<token>.csv` | `CandleStore` | `CandleStore` | `date,open,high,low,close,volume`, never a row for the day it was written (ADR-037); git-ignored, safe to delete |
| `.cache_candles/checked-<date>.txt` | `CandleStore`, after each file it has checked against Kite | `CandleStore`, on the same IST date | One token a line: the files already checked that date, served without a request (ADR-037); git-ignored, safe to delete, which makes the next run download again |
| `.cache_candles/universe-<name>.txt` | `NseArchives`, on every successful fetch | `NseArchives`, when NSE is unreachable | The last-good constituents list, dated on its first line (ADR-020); git-ignored, safe to delete |
| `.cache_candles/price-bands.csv` | `NsePriceBands`, on every successful fetch, plan runs included | `NsePriceBands`, when NSE is unreachable | The last-good price-band list, dated with the file's own date on its first line (ADR-034); git-ignored, safe to delete |
| `runs/<date>/<time>-<mode>/` | every step, as it completes | you | Eleven files per run (ADR-006; `orders.csv` since ADR-019), `reconcile.csv` where the run compares (ADR-042), `trims.csv` where it trims (ADR-043) and `parking.csv` where it trades a liquid fund or says why not (ADR-056); git-ignored; `runs/latest` is a symlink to the newest. A `-plan` run writes this and nothing else (ADR-022) |
| `runs/backtests/<from>_<to>-<label>/` | `backtest run` | you, `backtest compare`, the console's Research page | One directory per replay (ADR-023, ADR-038): `equity.csv`, `equity_daily.csv`, `weekly.csv`, `trades.csv`, `refusals.csv`, `params.json`, `summary.json`, and a `state/` folder the replay carries its positions in. A replay of a store adds `events.csv`, what a holding received or was left with at a corporate action, and `closures.csv`, the holdings written down and written off (ADR-039). A `--weekdays` run adds one more directory, under the plain label, with the combined `summary.json` alone. Git-ignored with the rest of `runs/`, safe to delete |
| `.cache_nse/prices/`, `.cache_nse/bundles/` | `nse_history fetch`, `nse_history update` | `nse_history build` | NSE's daily price files and PR bundles, each zip kept whole as the archive served it (ADR-039). Beside them `fetch_log.csv`, what the archive answered for each file, and `symbol-changes.csv`, NSE's list of renames. `NSE_FILES_DIR`; git-ignored, about 2 GB, safe to delete at the price of fetching again |
| `.cache_nse/store/` | `nse_history build`, `nse_history update` | `backtest run --source nse`; the console's NSE data page reads its calendar and its manifest | The store (ADR-039): `coverage.csv`, the calendar; `index.csv`, the NIFTY 50 as NSE printed it; `companies.csv`, `links.csv` and `factors.csv`; `candles/`, one unadjusted file a company; what a build leaves for the owner to read, `link-notes.csv`, `record-notes.csv` and `records-waiting.csv`; and `manifest.json`, whose digest a summary names. Written whole and then renamed, so it is one build's files. A build that refuses leaves `coverage-refused.csv` beside it. Git-ignored; edit no file in it |
| `.cache_nse/check/` | `nse_history check` | the owner | What the last `check` came to (ADR-039): `checks.csv`, one row for each check, with its outcome, and for each list; and a file for each with what it found, but for a list that was not made. Written again on each run. Beside the store and never in it, so the store's manifest stays a build's. Git-ignored |
| `docs/nse-overrides.csv`, `docs/nse-funds-before-isin.csv` | the owner, each row with its source | `nse_history build` | In git. What NSE's records do not settle, as `link`, `no_link`, `index`, `paid` and `record` rows, and the 32 symbols that are funds before the files carry an ISIN (ADR-039). A changed row changes the store's digest |
| `docs/adr-039-differing-trades.csv` | step 8 of ADR-039 | nothing | In git. The 1,068 trades that differ between the two sources' replays from December 2021, on the store with the owner's rows of 2026-12-29, each with the cause it was put down to. A record of that check and no input |

The gap between step 12 and the next run's step 2 is deliberate: promoting
the snapshot is a human act. Since ADR-019 the snapshot records what the
broker confirmed filled, at the broker's average price, so comparing it with
the Kite positions page is a check, not a correction. `orders.csv` in the run
directory has every order id and its verdict if the two disagree. The
console's Promote page puts the diff, those orders and the copy on one
screen, says whether the run was a live or a simulated one, and offers the copy only for the file the newest completed booking
run wrote, with no booking run going (ADR-031).

Since ADR-029 nothing under `runs/` is in git: the six files at its root
are the account's only copy, and cash is reconstructed from them. A live
run sets the result against the broker and reports what differs (ADR-042);
it never corrects a file. Keep the checkout, or `RUNS_DIR`, somewhere Time
Machine or a sync client covers; to keep a per-run diff and `git revert`,
`git init` inside `runs/` with a private remote and commit the six root
files after each run. The outer repository ignores `runs/` whole, so a
nested repository is invisible to it.

**When the comparison finds a difference**, the run has said so in a
WARNING, in `reconcile.csv` and under `reconcile` in `run.json`, and it has
changed nothing. Look first, with a plan: `PLAN_ONLY=1` with
`ALLOW_KITE_EXECUTION=1` makes the same reads and the same comparison and
sends nothing. Then correct the ledger where the ledger is wrong.

**Only the strategy's own holdings and cash belong in it.** Where the account
has yours too, take your shares, your trades and your cash out of Kite's
figures first, and never copy the account's quantity or its cash balance
into the strategy's files: a share of yours that is in the portfolio file is
one the strategy may sell.

- **A holding the ledger does not have.** If it is yours and not the
  strategy's, `stocks-on-the-move-outside` puts it on record (ADR-053). If it
  is the strategy's, its line is missing from the portfolio file.
- **A quantity.** `runs/current_portfolio.csv` is yours to write. Set the
  holding's quantity to what the strategy has in the account, or add the
  line the file lacks. The usual cause is a snapshot that was not promoted.
- **Cash.** A dated row in `runs/cash_ledger.csv` for what of the difference
  is the strategy's, with a note that says what it is.
- **A fill that was never booked.** Both: its shares in the portfolio file,
  added for a purchase and taken off for a sale, and its cash as one dated
  row in the cash ledger. The amount is what the trade moved, charges
  included: negative for a purchase, its value plus its charges; positive
  for a sale, its value less its charges. Two papers give the charges. The
  contract note has the trade's own, and not the DP charge of a sale:
  Zerodha posts that to the funds statement by itself. Take from each only
  what the ledger has not booked already: the DP charge is booked once for a
  stock and a date, so a sale of that stock booked the same day has paid it.
  Never a row in `runs/trades_ledger.csv` (rule 7).
- **A trade or an order of today.** A fill of today is not in Kite's holdings
  until the next trading day, so a second run that day cannot check it. You
  can. Take the strategy's orders from Kite's order book, by the order ids in
  each run's `orders.csv` (below for an order without one), group those
  executed by stock and side, adding their executed quantities and values, and
  set those totals beside the totals of the rows of `runs/trades_ledger.csv`
  for the same stock, side and date. A row there does not prove the whole fill
  is booked: an order still open when the run stopped waiting is booked for
  what had filled by then, and may have filled more since. Where the totals
  agree there is nothing to correct. Where they differ, look into it, and
  correct only the amount you have confirmed was never booked, as above. A row
  left `SENDING` or `PLACED` in an earlier run's `orders.csv` is the place to
  start. An order whose send got no answer has no id there: set its stock,
  side and quantity, and the time in that run's `run.log`, against Kite's
  orders. Where you cannot say which order was the strategy's, leave the
  ledger as it is and do not run again under `warn`.

Run under `RECONCILE=warn` when the difference is one you have looked into and
the comparison cannot settle: a second run on a day when you have read the
order book yourself, or a holding NSE's list does not have. Account for every
difference first. A holding of yours needs no `warn`: put it on record. Under
`warn` no cause holds back a buy, so what the run then buys rests on the
ledger. It still buys nothing the account is seen to hold, and sells nothing
that may be yours by the record; but without a record, a read of the holdings
that fails leaves it without any knowledge of your shares. It still follows a
holding the exchange moved. `RECONCILE=warn` in `.env` or in the shell stands
over the default: take it out to run under `block_buys`.

## 6. How we work

**Tooling.** uv owns the environment; `uv.lock` is committed and the
`uv-lock` pre-commit hook fails the commit if `pyproject.toml` and the lock
disagree. Use `uv add` / `uv add --dev` / `uv remove`, never `pip`.
`uv lock --upgrade && uv sync` refreshes within the bounds in
`pyproject.toml`. pandas is held below 3.0 on purpose: 3.x changes
copy-on-write and string-dtype defaults and the strategy math has not been
re-validated against it. Dependabot (ADR-013) proposes the refresh for you:
every Monday one grouped pull request per ecosystem (`uv`, `github-actions`,
`pre-commit`), commit subjects prefixed `ADR-013:`. Merge by hand, only with
CI green and the pandas and kiteconnect changelogs read; never auto-merge. The
ty hook `rev` must equal the `ty` pin in the dev group and the ruff `rev`
should track the ruff dev dependency, so merge the `uv` and `pre-commit` pull
requests together when both touch those.

**Lint and format.** ruff, configured in `pyproject.toml`, 120-column lines,
rule sets E/W/F/I/UP/B/C4/SIM. `archive/` is excluded and must stay that way.

**Secret scanning.** gitleaks runs on every commit and in CI (ADR-012) with the
default rules plus `.gitleaks.toml`, which names this project's credentials:
a `KITE_API_KEY` or `KITE_API_SECRET` with a value, or an `access_token` in a
session file. Findings are redacted. `.env.example`, `docs/adr/` and this file
are the only allowlisted paths; a false positive on test data gets a
fingerprint in `.gitleaksignore` with a comment, never a wider allowlist.
`detect-private-key` runs alongside. A secret pasted into a chat or a log is
outside what scanning can catch: rotate it.

**Type checking.** ty (ADR-010), pinned exactly in the dev group and at the
same version in `.pre-commit-config.yaml`; `uv run ty check` checks `src/` and
`tests/` against Python 3.12, the lowest version the project promises. The
hook blocks a commit on any diagnostic. Suppress only where the checker is
wrong, on one line, naming the rule with a reason:
`# ty: ignore[rule-name]  (why)`. ty is beta and its diagnostics can change
between versions, so version bumps are deliberate; if two bumps in a row
cost fix-ups for churn alone, ADR-010 names pyright as the replacement.
The pre-commit hooks run ruff on every commit; `uv run pre-commit run
--all-files` runs them by hand. GitHub Actions runs those same hooks, plus
the test suite on Python 3.12 and 3.13, on every push to `main` and every
pull request (`.github/workflows/ci.yml`, ADR-011). Anything added to
`.pre-commit-config.yaml` is in CI by construction. There is no branch
protection: a red run on `main` is a signal to fix, not a block.

**Logging.** Configured in `main()`, never at import, on the
`stocks_on_the_move` logger only (ADR-015): the console shows `LOG_LEVEL`
(default `INFO`) and the run's `run.log` under `runs/` gets everything at
DEBUG with the logger name and source line. So "why did that not print" is
usually "it is in the file". Level policy: WARNING for anything skipped or
swallowed that a person should look at (a symbol dropped from the ranking by
an exception, a sizing error, a rate-limit backoff); INFO for decisions and
totals; DEBUG for per-call detail; never a token, a secret or a Kite response
body. `LOG_LEVEL=DEBUG` gives a verbose console for a live investigation.

**An error's text is logged only where it is ours** (ADR-050). Kite's client
puts Kite's sentence into the error it raises, and the whole body of an
answer it could not read; Python quotes the value it could not read when an
answer is parsed. So a line that may be logging such an error names it
through `describe` in `broker.py`:

- an error of a class this package defines by its type and its text;
- an error of Kite's client by its type and its code, as in
  `PermissionException (code 403)`. The code is the HTTP status where the
  client read the answer as an error of Kite's, and 502 for a body that would
  not parse, whatever the status was;
- any other error by its type alone.

The run's last line, `Run failed: ...`, keeps a traceback built from the
frames (`traced`), with each error of the chain named the same way, and the
replay's `warm` ends an error the same way. The reason Kite gave is
therefore not in the log. Make a read again by hand to see it. **Never send
an order or a cancel again to learn why one failed**: look at Kite's order
book first. Four rules keep this true when you add code:

- an error class of the package never takes another error's text into its
  own, only words of ours and `describe(cause)`;
- an error raised in our own words under a type of Python's loses them in
  these lines, so give it a class of the package when its words matter, as
  `LoginError` and `SizingError` have;
- a command's last `except` only keeps the error, and reports it after the
  block. Whatever is raised while an error is being handled, an interrupt or
  a full disk, carries that error with it, and Python prints the two
  together, text and all;
- a log handler comes from `logging_setup.py`. One of ours that cannot write
  a line says so once, by the type of the write's error; Python's own prints
  the error that was being handled when the line was logged.

**Fills are confirmed, not assumed** (ADR-019). Every order waits, inside
`safe_buy` or `safe_sell`, until the broker reports it `COMPLETE`, `REJECTED`
or `CANCELLED`, polling every `FILL_POLL_SECONDS` for up to
`FILL_TIMEOUT_SECONDS` (default two minutes); past that the order is
cancelled and whatever filled is booked. The ledger row carries the filled
quantity and the broker's average price, with `slippage_pct` zero for a live
fill because the average already contains it; paper rows keep the configured
estimate. A partial fill moves the position by what filled and shows as
`SELL:partial` or `BUY:partial` in the run's tables; a rejection books
nothing and shows as `SKIP:no_fill`, with its status and its order id in
`orders.csv`. Kite's sentence on why is not read (ADR-050): it is in Kite's
order book, under that id. The `status_message` column holds only what the
run writes itself, the type of the error on a `REFUSED` row. A live run with
a few limit orders on `BE` names can therefore take minutes longer than a
paper run, which waits for nothing.

**Backtesting** (ADR-023, ADR-038). `python -m stocks_on_the_move.backtest warm`
logs in once and fetches five years of daily candles for the universe and the
index, through the day before it runs (ADR-037), into the same cache the live
run reads, plus the instrument list; after that everything is offline.
`warm --index NIFTY200MOMENTM30` also fetches that index, for a benchmark.
`warm --index-only` fetches the regime index and each `--index`, and no
share (ADR-039). It does not read NSE's list, and it leaves the instrument
list, the saved universe and every share's candles as they are; where the
cache holds no instrument list it writes one. Every index it is asked for
must come: it ends with status 1 when Kite's list lacks one, before
anything is written, or when Kite gave no candle for one. An index
that reaches further back than the shares changes two things. `run` over
the cache no longer moves an early `--from` forward to where the index
begins, so its first run dates can fall where the shares have few candles.
And a weekly run that finds Kite's candle of the index changed fetches its
own window again, and the longer history goes.

`run --from 2021-01-06 --to 2026-09-09 --label baseline --cash 100000`
replays every trading Wednesday (`TRADING_WEEKDAY`). The pipeline sees candles
strictly before the run date, as a live run does. Each order then fills in
full at that date's open, or is refused:

| Refusal | When |
| --- | --- |
| `locked` | the day had one price, above the previous close for a buy or below it for a sell |
| `no_price` | the name has no candle that day; a holding keeps its last close in the mark |
| `below_stop`, `no_stop` | a buy whose price is below the name's trailing stop at the last close, or of a name that has none (ADR-046) |
| `no_cash` | the cash does not cover the buy once its slippage is counted |

A refused order is a row of `refusals.csv`. The holding or the cash stays,
and the next run decides again. Slippage is booked beside the charge at a
rate that follows the name's 20-day mean turnover, from 0.05% a side at
Rs 50 crore a day to 1% below Rs 50 lakh. Charges are the broker's
schedule as a live run books it (ADR-040), today's rates on every date
of the replay; `CHARGE_MODEL=flat` books `FEES_PCT`. The summary's
`charges` row reads `flat` or `schedule` with the day the rates were
read, and `compare` says when two results differ in it. A replay needs
cash to start with, from `--cash` or `STARTING_CASH`, and stops without
it.

The result lands under `runs/backtests/<from>_<to>-<label>/`: `equity.csv`
and `weekly.csv` at the close of each run date, `equity_daily.csv` at the
close of every session, `trades.csv`, `refusals.csv`, `params.json` and
`summary.json`. The summary measures the return and the falls from the
starting cash, so the first day counts, and it names the conventions it was
made with.

| Option of `run` | What it does |
| --- | --- |
| `--set lookback_short=21` | overrides a `StrategyParams` field for a variant; `--set score=blend` ranks by the trailing-return blend the score was before it was the book's slope (ADR-028's comparison); `--set rank_scope=universe` ranks every scoreable name with its qualification beside it (ADR-033's comparison, where it pairs with `--set cut_off_pct=...` because the denominator changes). `cut_off_pct` is where the replay stops buying and `hold_cut_off_pct` where it sells on rank; before ADR-045 the first moved the sale and not the buys, so a replay saved then with it is another strategy |
| `--fill close --locked fill --slippage flat` | the conventions every replay had before ADR-038, one flag each, kept so that the size of each assumption can be measured |
| `--slippage-scale 2` | doubles the slippage table, for a stress run |
| `--weekdays 0,1,2,3,4` | replays each weekday under `<label>-mon` to `<label>-fri` and writes a combined summary under the plain label: the mean, the worst and the best return, the deepest daily fall, the largest holding |
| `--benchmark "NIFTY 50"` | adds that index's return, volatility and deepest daily fall over the same dates; a price index, so without the dividends a fund tracking it receives |

`compare baseline long` prints the summaries side by side with how each was
made, and says so in a line of its own when they were not made the same way.
Read those rows before the numbers. The five weekdays differed by 1.5 to 5
points a year under the same rules when ADR-038 measured them, so judge a
variant on all five. Over the cache the universe is today's constituents
over the whole range. On either source the slippage table is a guess with no
live fill behind it, and a daily candle cannot say when a lock held: the
harness compares variants; it does not predict live returns.

**Backtesting on NSE's own files** (ADR-039). The cache knows today's
constituents and no company that has since left the exchange. A store built
from the files NSE published each day holds every share of the main board
on the days it traded, in the `EQ`, `BE` and `BZ` series, under the name it
had that day. Funds and ETFs, the SME platform, debt and rights
entitlements are left out. It takes three commands, none of which logs in
to Kite or reads the candle cache:

```sh
uv run --env-file .env python -m stocks_on_the_move.nse_history fetch --from 2010-01-01
uv run --env-file .env python -m stocks_on_the_move.nse_history build
uv run --env-file .env python -m stocks_on_the_move.backtest run --source nse \
    --from 2011-01-05 --to 2026-12-23 --label nse-baseline --cash 1000000
```

- **`fetch`** asks NSE's archive for every calendar day of the range, one
  request at a time, and keeps each zip whole under `NSE_FILES_DIR`. It
  asks for nothing it holds, so the same command picks up where it
  stopped. Run it by hand, never on the morning of a run, and with the
  tunnel of ADR-035 off. `--again` asks once more for the files of a
  range that are not in hand. It ends with status 1 while a request of
  its range has failed or was not made: run it again. A "no such file"
  for a day of the last seven does not stand yet, since a file can be
  published late. `fetch` warns of those days, and a fetch a week later
  settles them.
- **`build`** reads the files into `NSE_FILES_DIR/store/` and logs the
  digest of its manifest, which names the store. Left to itself it ends
  before the first day that no fetch has settled yet, and says when one
  will. It refuses a range that holds a day that is neither a session nor
  a holiday: the store stays as it was, the calendar it read is left in
  `coverage-refused.csv` beside it, and the message names the `--to` up
  to which the range is whole. `--allow-gaps` builds over such days.
- **`update`** is the two in one, to bring files that are there up to date
  (ADR-060): `fetch` from the first day ever asked for to yesterday, and,
  if that came whole, `build` with no argument. Otherwise it ends with
  status 1 and the store is as it was. It never allows a gap, and it asks
  for nothing where nothing was fetched before. One of `fetch`, `build`,
  `update` and `check` works on the files at a time: each holds
  `NSE_FILES_DIR/nse.lock`, and a second one waits ten seconds at most and
  then ends with status 1, having done nothing. A replay takes no lock,
  and one that needs a file of a store that is being replaced stops; make
  it again. The console's NSE data page has a button that starts the same
  command, and shows what was asked for and what the store holds. It
  refuses while a run is going, and never holds one back. The two
  conditions of `fetch` are yours to keep: the page shows them and sees
  only the weekday.
- **`run --source nse`** replays the store, with no `warm` before it. Each
  run date ranks the companies that traded in the five sessions before
  it, and the regime is judged on NSE's own NIFTY 50. A range starts once
  the index has 200 candles before a run date: in October 2010 for a
  store that begins in January 2010.
- **What `run` refuses**: a range with a day that is neither a session nor
  a holiday, unless `--allow-gaps` says to go ahead; an `INDEX_SYMBOL`
  other than `NIFTY 50`; a `--benchmark` other than the store's own
  index; and, under `--source kite`, each of a store's five options,
  `--scheme-fall`, `--allow-gaps`, `--stopped-recovery`,
  `--write-down-after` and `--write-off-after`. On either source it
  refuses a directory that holds a result of the other. A store that is
  missing, built by another version of the builder, or changed since it
  was built ends the command with status 1.
- **All three load the settings**, so the two Kite fields must be set
  though nothing is asked of Kite: that is what `--env-file .env` is for.
  Without them a command stops at once with `Configuration error in the
  environment` and the names of the fields it lacks.
- **`check`** is what to read before trusting a store (the ADR's step
  8). `python -m stocks_on_the_move.nse_history check` holds two
  checks: the store's calendar, and its NIFTY 50 beside the candles of
  the index in the Kite cache, `CACHE_DIR`. It reads the cache's files
  and asks Kite for nothing. It is the one command here that reads the
  candle cache, and it loads the settings as the others do, so the two
  Kite fields must be set. Its first line names the store it read, by
  the digest of its manifest.
  - Each check ends as `passed`, `differs` or `not run`, and the last
    line counts each. The command ends with status 0 only when every
    check ran and passed.
  - A check with nothing to compare with is `not run`, and so is one
    that could compare only a part of the store's range. Neither has
    passed. A cache that holds the index for some of the store's years
    validates none of it.
  - A close of Kite's within six paise of the store's passes, and is
    listed all the same, as `close_allowed`. Further apart it is a
    `close`, and the check differs.
  - The regime is read on both. A session on which the close is above
    the average of the 200 closes that end with it in one and not in
    the other is listed as `regime`, and the check differs, however
    near the two closes are. Where a session is in one of the two
    alone, the regime is not compared, and the line says so.
  - A list to read has a count and no verdict, and does not move the
    status. Eight are made of the store's own tables:
    - `holiday-runs`: the runs of three or more weekday holidays;
    - `factors`: every action that was established, beside the move
      from its last close to its open, what a replay applies of it and
      what is left of the move;
    - `unresolved`: every action of which nothing is applied, and a
      rights issue with no face value at a face value of Rs 1 and of
      Rs 10;
    - `record-notes` and `waiting`: the records that made no action,
      and those still waiting when the store ends, each with why;
    - `link-notes`: what the links left open, and the links by kind;
    - `no-isin`: the symbols that stopped trading before the files
      carried an ISIN, each with its company's last session;
    - `first-sessions`: each company with its first session.
  - Two more lists read beyond the store:
    - `unexplained`: every open with no action that lies further from
      the last close than the widest daily band and a tick allow, 20%
      and Rs 0.05. Beside each are the store's notes of records under
      the symbol and Kite's move from the cache's candles, where it
      holds them. A move Kite does not show is one Kite has adjusted
      and the store has no record of;
    - `wordings`: every wording in a bundle's record file that carries
      a ratio or a pair of values and says nothing of a share's
      capital. It reads the bundles in `NSE_FILES_DIR/bundles/`.
  - A list whose source is missing is `not made`: its line and
    `checks.csv` say why, the closing line counts it, and it has no
    file. It is never given as an empty list.
  - The reports are written again on each run in `NSE_FILES_DIR/check/`:
    `checks.csv`, and a file for each check and each list with what it
    found.
  - Kite's index for the store's whole range comes from a warm of the
    index alone, which logs in to Kite and fetches no share:
    `python -m stocks_on_the_move.backtest warm --index-only
    --history-days 6400`, or as many days as reach the store's first
    day. Run `check` after it. Should a weekly run cut
    the index's file back to its own window, `check` says how many
    sessions it could not compare, and the warm is run again.

Between two run dates a store's replay walks every session, which the
cache's does not:

- **A split, a consolidation and a bonus** change a holding's share count
  at the open of the session they take effect, and the part of a new
  share is paid in cash.
- **A rights issue and a demerger** are paid in cash, for what each took
  out of the price. That cash counts in the equity of its session and can
  be spent from the next: a purchase that needs it sooner is refused as
  `unsettled`. `--scheme-fall` (default 10, or `off`) says how far an open
  must fall for a scheme to be paid for.
- **A holding whose company stops trading** is written down at the close
  of its 60th session without a trade, to its last close times
  `--stopped-recovery` (default 0.5), and written off at the close of the
  250th, when that value enters cash. `--write-down-after` and
  `--write-off-after` move the two. The recovery is an assumption, which
  0 and 1 bound. A holding that trades again on or before the 250th
  session is marked at the market from that open.
- **`events.csv`** lists each change of count and each payment, and
  `closures.csv` each write-down, return and write-off.
- **The summary counts what the records left in a price**: the holdings
  held through an action that NSE's records did not establish
  (`held_through_unresolved`, `held_through_late`, `held_through_unread`),
  which `events.csv` lists too, and the sales that sold the new shares of
  a split or a bonus within seven sessions of it (`sold_before_credit`).
- **The replay's list is not the weekly run's.** A company that traded in
  none of the five sessions before a run date is not bought and, if held,
  is asked to leave as `unranked`. The weekly run has no such rule. A
  sale as `unranked:history` is not that rule's mark: the weekly run
  makes it too.

**Quoting a figure of a store's replay.** Its summary's note begins "Rests
on assumptions" and names them: the recovery of a share that stops trading,
the actions NSE's records did not establish, the five-session rule the
weekly run does not have. The owner's rule (ADR-039):

- every reported performance figure goes with its summary's note;
- a replay made before ADR-039's step 8 was done, on 2026-12-29, carries a
  note that begins "Not validated yet". Its figures keep the label they
  were given, preliminary and unvalidated. The label is retired for a
  replay made since.

**One label a source.** A result's directory is named by its range and its
label, and by nothing of its source. A `run` whose directory holds a result
of the other source is refused before it writes anything, on either source,
and says to pass another `--label` (ADR-039). Under `--weekdays` every
directory is looked at first, the combined summary's among them. A replay
of the same source replaces what is there, as it always has, and a summary
that names no source is the cache's. `compare` finds a result by its label
and takes the newest, whatever its dates and its source: one label over
other dates on the other source is not refused, so give a store's replays
labels of their own.

**Tests.** `tests/test_settings.py` covers parsing, ranges and the generated
`.env.example`. `tests/test_kite_auth.py` covers the login module against a
fake client. `tests/test_momentum.py` covers the pure helpers: symbol parsing,
portfolio CSV round-trips, fee arithmetic and the ATR. `tests/test_rules.py`
covers the rules over snapshots built from synthetic candles: the
parameters, the snapshot's fields, the score, the regime, every exclusion and
exit reason, and sizing (ADR-021).
`tests/test_broker.py` covers the Kite adapter's mapping and backoff and the
paper wrapper; `tests/test_fills.py` the wait for a fill, the booking rules and
the five places a position follows a fill (ADR-019); `tests/test_candles.py` the cache paths, the day-before rule and the once-a-day check (ADR-037); `tests/test_artifacts.py`
the run directory; `tests/test_backtest.py` the replay over the golden
fixtures (ADR-023), its fills, costs and marks, and its pinned output under
`tests/fixtures/backtest/` (ADR-038); `tests/test_nse_history.py` the fetch
against a fake archive, the build over small files made in the test, the
store read back as of each of its dates, and `check` over a store and a
Kite cache made to order, and `tests/test_backtest_nse.py` the
replay of a store and its account between two runs (ADR-039), neither going
to the network; `tests/test_golden.py` is the golden-file regression test
(below); `tests/test_pipeline.py`
everything above the helpers, including whole `run(ctx)` calls in bull, bear
and kill-switch markets; `tests/test_ui.py` the console (ADR-060; its `.env` is in
`tests/test_ui_env.py` and `tests/test_envfile.py`): its import
boundary, the vendored files' digests, and every page against a fixture
tree assembled from the golden tables, a table by the file's own text, which
a cell keeps in its title where it shows less (ADR-062), and
`tests/test_ui_findings.py` what a page says of a run, with the console's copy
of the run's words held to the run's (ADR-064); `tests/test_outside.py`,
`tests/test_outside_run.py` and `tests/test_confirm_outside.py` the record of
outside holdings, what a run does with it and the command that writes it
(ADR-053); `tests/test_parking_*.py` the liquid funds (ADR-056), over
`parking_kit.Bank`, an account that moves with the orders, and in
`test_parking_diary.py` sixteen weeks of it. To test a strategy function, take the `ctx` fixture
(a `RunContext` over `fakes.FakeBroker` with the clock frozen on a Wednesday,
the three sizes of before ADR-055 and no rebalance on record, so one is due;
`make_context(shipped=True)` has the defaults), add instruments with `broker.add_equity(...)` and
prices with `broker.ltps[...]`, then assert on `broker.orders` and
`ctx.portfolio`.

**The golden test.** `tests/test_golden.py` (ADR-009) runs the whole pipeline
against the frozen, synthetic inputs in `tests/fixtures/golden/` three times:
with a rebalance every twelve days, the last one fourteen days back and then
seven, and as it ships, with no rebalance and the trim (ADR-055). It
compares the ADR-006 tables (`universe`, `ranking`, `exits`, `sizing`,
`candidates`, `trades`, `portfolio_after`, and `trims` in the third) with the
committed files under `expected/`. It is the answer to "did the ranking,
the exits or the sizes change" for a strategy edit, a pandas upgrade (ADR-003)
or a Python bump. When a change is meant to alter them, run
`uv run pytest --update-golden`, read the diff of `expected/`, and explain it
in the commit body; a silently regenerated golden is no test at all. The
same flag rewrites `tests/fixtures/backtest/`, the pinned output of a replay
under the conventions it had before ADR-038; read that diff the same way. The
fixtures are seeded random walks, not market data, because the repository is
public; `make_fixtures.py` documents the role each instrument plays and is
re-run only deliberately, followed by `--update-golden`.

**The assistant contract.** `CLAUDE.md` at the repository root is the
eighty-line summary of the rules a coding assistant must follow here
(ADR-014); Claude Code reads it at the start of every session. It is a
summary, not the source: any ADR that changes a listed rule updates it in
the same commit.

**Decisions.** Every change beyond a typo starts with an Architecture
Decision Record in `docs/adr/`. Draft it as Proposed, commit it on its own,
wait for it to be Accepted, then implement, naming the ADR in every commit.
ADR-001 defines the process and the threshold; `docs/adr/README.md` is the
index.

**Commits.** Small, one concern each, imperative subject, body says why.
Look at `git log` for the house style. Do not create `momentum_v5.py`; the
`archive/` folder exists because that used to be how versions were tracked,
and git now does that job.

**Changing strategy parameters.** Anything a user should be able to tune is a
field on `Settings` in `settings.py`, with a description and, where a wrong
value is dangerous, a range. List it in `EXAMPLE_SECTIONS` and regenerate
`.env.example` with the command printed at the top of that file; a test
fails if the two drift. Fixed strategy constants (lookbacks, moving-average lengths)
are the defaults of `StrategyParams` in `params.py`, which also carries the
settings knobs a rule reads (ADR-021). Anything that changes the meaning of past
ledger rows (fees, starting cash) deserves a note in the commit body.

## 7. Known rough edges

Things we know about and have not fixed. Each one needs an ADR before the
fix; see `docs/adr/`. One is open:

1. **A stock's candle read is trusted as it comes.** When Kite answers a
   stock's refresh with no rows, the store serves its cached candles, stale
   by as long as the file is old. And a holding whose frame is short or
   whose read failed is sold as `unranked:<cause>` whenever one other name
   can be ranked (ADR-033). ADR-041 closed both for the regime's index and
   left the stocks; its Notes say why. No ADR is drafted yet.

The six items this list carried in September 2026 are closed by ADR-005,
006, 008, 015, 016, 017, 018 and 019, which still refer to them by their old
numbers; the last to close, "limit-order fills are assumed", went with
ADR-019's broker-confirmed fills.

## 8. Glossary

- **ATR** Average True Range, here a simple 20-day mean of the true range. Used for sizing and the trailing stop.
- **Trailing stop** `EXIT_MULTIPLE` (5) ATRs below the highest close of 40 days, both read through the last close. A holding that closes below it is sold; nothing is bought below it (ADR-046).
- **Cut-offs** `CUT_OFF_PCT`, the top fraction of the ranking a run buys from, 0.20; `HOLD_CUT_OFF_PCT`, the one outside which a holding is sold, 0.35 (ADR-045).
- **MA** Simple moving average: the mean of the last N closes (ADR-024; EMAs until then).
- **Resize cadence** `RESIZE_AFTER_DAYS` or more days since `last_resize_date` in `runs/strategy_state.json`; 0, the default, is off (ADR-043, ADR-055).
- **Trim** Selling a holding above `TRIM_ABOVE_WEIGHT` of equity, 0.15 by default, down to `MAX_WEIGHT` of it, on any run (ADR-043, ADR-055).
- **Units** Shares of a liquid fund the strategy keeps idle cash in; cash that earns, and no position (ADR-056).
- **LTP** Last traded price, from Kite's batched `ltp()` endpoint.
- **Series** The NSE suffix on a tradingsymbol (`-BE`, `-BZ`). `EQ` is the normal rolling-settlement series and has no suffix.
- **tradingsymbol / instrument_token** Kite's human-readable name and numeric id for an instrument. Candles are keyed by token, orders by tradingsymbol.
- **CNC** Kite's cash-and-carry (delivery) product type. All orders here are CNC.
- **Session** A day the exchange traded, as the store's `coverage.csv` has it (ADR-039). Some fall on a weekend.
- **Store** What `nse_history build` makes of NSE's daily files under `NSE_FILES_DIR/store/`, and what `backtest run --source nse` replays (ADR-039).
