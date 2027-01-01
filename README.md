# Stocks on the Move (NSE)

[![CI](https://github.com/adityazagade/stocks-on-the-move-new/actions/workflows/ci.yml/badge.svg)](https://github.com/adityazagade/stocks-on-the-move-new/actions/workflows/ci.yml)

Weekly momentum-rotation portfolio for NSE equities, adapted from Andreas
Clenow's *Stocks on the Move*. The strategy ranks the NIFTY 500 by
risk-adjusted momentum, gates new entries on the index trend, sizes positions
by ATR, trades through Zerodha Kite Connect, and keeps CSV ledgers of the
portfolio, cash and trades.

> Research code, run with care. Fills are confirmed against the broker before
> they are booked (ADR-019); everything else about real-money use is on you.

## Requirements

- [uv](https://docs.astral.sh/uv/) (`brew install uv`). It provisions the pinned
  Python from `.python-version` and every dependency. Nothing else to install.
- A Zerodha Kite Connect API key and secret.
- Optional: [mprocs](https://github.com/pvolok/mprocs) (`brew install mprocs`),
  one command for the console, the browser tab and the on-demand plan,
  settings check, tests and hooks (ADR-032).

## Setup

```sh
uv sync                 # creates .venv (Python 3.13) with runtime + dev deps
cp .env.example .env    # fill in KITE_API_KEY and KITE_API_SECRET
```

PyCharm: point the project interpreter at `.venv/bin/python`.

## Running

```sh
uv run --env-file .env stocks-on-the-move
```

`uv run python -m stocks_on_the_move` is equivalent. A run only proceeds on
the configured trading weekday (`TRADING_WEEKDAY`, default Wednesday, IST) and
exits immediately otherwise. The first run of the day prints a Kite login URL,
opens it in your browser and waits for Kite to redirect to
`http://127.0.0.1:8765/`, which must be the redirect URL of your app in the
Kite developer console; if it is not, paste the request token or the
redirected URL at the prompt. The session is cached under
`~/.config/stocks-on-the-move/` until 06:00 IST, so later runs the same day
log in silently (ADR-005). Configuration comes from the environment and is
validated at startup; a bad value stops the run with the variable named
(ADR-007).

If the Zerodha account holds shares of your own beside the strategy's, put
them on record once, and again on the trading day after you buy or sell one
by hand, before the strategy runs:

```sh
uv run --env-file .env stocks-on-the-move-outside
```

It shows what it would write and asks for a `yes`; it sends no order. Under
the default, `RECONCILE=block_buys`, a live run buys nothing while the
account has a holding that is neither the strategy's nor on record (ADR-053).
What you bought by hand today may not be among the holdings a run reads, so
place no order by hand in a stock the strategy might trade that day.

Useful switches (the full list, with defaults, is in `.env.example`):

| Variable | Effect |
| --- | --- |
| `ALLOW_KITE_EXECUTION=0` | Paper mode: runs the whole pipeline and writes ledgers, sends no orders |
| `KILL_SWITCH=1` | Ignore the weekday guard and try to sell every holding of the strategy's, then exit. One that may be your own is left (ADR-053): look at what remains |
| `RISK_FACTOR=<fraction>` | Equity risked per ATR in sizing a new position, 0.002 by default. In ten-year replays it kept about four fifths of the account invested, and 0.001 about half, with smaller falls (ADR-055) |
| `HOLD_CUT_OFF_PCT=<fraction>` | Sell a holding once it ranks outside this top fraction, 0.35 by default; buys come from the top `CUT_OFF_PCT`, 0.20. 0 sells at `CUT_OFF_PCT` as well, the rule before ADR-045 |
| `RESIZE_AFTER_DAYS=<days>` | Days between position-size rebalances; 0, the default, makes none (ADR-043, ADR-055) |
| `TRIM_ABOVE_WEIGHT=<fraction>` | On every run, sell a holding above this fraction of equity down to `MAX_WEIGHT`; 0.15 by default (ADR-043, ADR-055) |
| `FORCE_RESIZE=1` | Rebalance position sizes on this run, whatever `RESIZE_AFTER_DAYS` says |
| `ENV_CASHFLOW=<amount>` | Record a deposit (+) or withdrawal (-) before trading |
| `KITE_FORGET_SESSION=1` | Discard the cached Kite session and log in afresh |
| `LOG_LEVEL=DEBUG` | Verbose console; the run's `run.log` under `runs/` is always at DEBUG |

## The console

`stocks-on-the-move-ui` (ADR-060 to ADR-064) serves a view of `runs/` on
`http://127.0.0.1:8766/`: every run with its twelve-step rail and its
tables, the account as the newest booking run left it with the two ledgers
and an equity curve, the backtests side by side, what is in hand of NSE's
daily files, and the settings a run would see with the credentials removed.
It reads the same `.env` as a run, by itself and not through uv, so that it
can also edit it:

```sh
uv run --no-env-file stocks-on-the-move-ui --env-file .env    # --port moves it off 8766
```

It binds to the loopback interface only, computes no number of its own and
imports nothing from the strategy: a figure on a page is the figure in the
file. A table shows a number with at most four decimals; point at it, or
turn on "as in the file" above the table, for the file's own text. The band
across the top says whether a booking run from this environment would be
paper or live, and where `RUNS_DIR` points.

The Today page opens with the week's three steps (the latest plan, the latest
booking run, the promote), and shows what the newest plan would sell and buy
and what it found: an address that Kite does not have, a difference between
the ledger and Kite, an order without a verdict. It starts a plan or a booking
run as a child of the console, the same command with `PLAN_ONLY` set and
nothing else; a live environment asks for the word `LIVE` first, and on
another day than the trading weekday the booking button is off. While a run
goes, the page opens with its steps, what it said last and, when Kite waits
for one, a button to the login. An order without a verdict stays on the page
after a later plan, until the next booking run. A run's own page opens with the same findings
and with its orders. The Promote page says whether the portfolio comes from a
live or a paper run, shows current against next beside that run's order
verdicts, and copies the file; the Account page records a deposit or withdrawal as
one cash-ledger row; the NSE data page brings NSE's files and the
backtest's store up to date, as `nse_history update` does in the shell. The
Settings page edits `.env`: the first press shows what would change, the
second writes it, and it is in force at once, for the console and for what it
starts. A change after which a run sends real orders, and did not before, asks
for the word `LIVE`. The credentials and the settings that name the account's
files are changed by hand, in `.env`, and after any change by hand nothing
starts until the file is read again from the console.
Those, and starting a run, are all the console does. The trades ledger is
read-only everywhere.

With mprocs installed, `mprocs` in the checkout is the one command: the
console comes up and opens the browser tab (`--open`), and a plan, the
settings check, the tests and the hooks wait in the list for `s`. There is
no paper or live row on purpose; a booking run starts from the Today page
or the shell (ADR-032).

## Files

| Path | Purpose |
| --- | --- |
| `runs/current_portfolio.csv` | Positions going into the run (`SYMBOL,QUANTITY`, no header) |
| `runs/next_portfolio.csv` | Positions after the run; promote to `current_portfolio.csv` before the next one |
| `runs/cash_ledger.csv` | Deposits and withdrawals |
| `runs/trades_ledger.csv` | Every placed or paper trade with fees and slippage |
| `runs/strategy_state.json` | The date of the last size rebalance (ADR-043), and that there is a record of outside holdings |
| `runs/outside_holdings.json` | The holdings of the account that are not the strategy's (ADR-053) |
| `.cache_candles/` | Incremental daily-candle cache per instrument token (git-ignored) |
| `runs/<date>/<time>-<mode>/` | What each run decided: ranking, exits, sizes, candidates, trades, log, `run.json`; `runs/latest` is the newest |

Nothing under `runs/` is versioned: it is the account, and you back it up (ADR-029).

## Development

```sh
uv run pytest                 # unit tests, whole runs against a fake broker, the golden test
uv run pytest --update-golden # rewrite tests/fixtures/golden/expected/ after an intended change (ADR-009)
uv run ruff check --fix .     # lint: pyflakes, isort, pyupgrade, bugbear, ...
uv run ruff format .          # format
uv run ty check               # type-check src/ and tests/ (ADR-010)
uv run pre-commit install     # run the above automatically on every commit
uv run python -m stocks_on_the_move.settings --check    # the configuration a run would see
uv run python -m stocks_on_the_move.settings --example > .env.example   # after adding a setting
```

Dependency changes go through uv so that `uv.lock` stays authoritative:

```sh
uv add <package>              # runtime dependency
uv add --dev <package>        # dev-only dependency
uv lock --upgrade && uv sync  # refresh everything within the pyproject bounds
```

Dependabot opens one grouped pull request per ecosystem every Monday
(`.github/dependabot.yml`, ADR-013); merging is by hand with CI green.

Every change beyond a typo starts with an Architecture Decision Record in
`docs/adr/`. ADR-001 describes the process.

GitHub Actions runs the same pre-commit hooks and the test suite on Python
3.12 and 3.13 for every push to `main` and every pull request
(`.github/workflows/ci.yml`, ADR-011).

## Layout

```
src/stocks_on_the_move/
  momentum.py     entry point: settings, weekday guard, egress check, login, RunContext, pipeline.run
  pipeline.py     the twelve weekly steps and run(ctx) (ADR-020)
  rules.py        regime, filter chain and ranking, exit rules, ATR sizing
  indicators.py   the pure computations on prices and the per-instrument Snapshot (ADR-021)
  params.py       StrategyParams: the code's constants and the operator's knobs
  execution.py    prices, order placement, the wait for a fill, booking (ADR-019)
  charges.py      the broker's charge schedule and what a trade does to cash (ADR-040)
  universe.py     the symbols the strategy may hold
  ledger.py       the portfolio snapshot, the two ledgers and the state file, all under runs/ (ADR-029)
  reconcile.py    the ledger set against the broker's holdings and funds (ADR-042)
  outside.py      the record of the holdings that are not the strategy's (ADR-053)
  ownership.py    whose a stock is, asked before an order goes out (ADR-053)
  confirm_outside.py  stocks-on-the-move-outside, the one writer of that record (ADR-053)
  reporting.py    the artifact tables' columns and row builders
  context.py      RunContext, Portfolio, Fill, the token cache
  backtest.py     replay the pipeline over years of candles, from the Kite cache or a store of NSE's files; warm / run / compare (ADR-023, ADR-038, ADR-039)
  nse_history.py  NSE's own daily files and the backtest store built from them; fetch / build / update / check (ADR-039, ADR-060)
  broker.py       Broker protocol, KiteBroker with pacing and backoff, PaperBroker (ADR-008, ADR-036)
  candles.py      per-instrument candle cache, read through the day before the run (ADR-008, ADR-037)
  artifacts.py    the per-run directory under runs/: tables, run.json, run.log (ADR-006)
  settings.py     every environment knob, validated once at startup (ADR-007)
  kite_auth.py    Kite login: session cache, redirect listener, paste (ADR-005)
  egress.py       the address the Kite requests leave from, checked before a run that sends orders (ADR-035)
  ui/             the operator console over runs/ and .env: FastAPI and Jinja2, htmx and uPlot vendored (ADR-060)
  __main__.py     python -m entry point
tests/            pytest suite
docs/adr/         architecture decision records
archive/          earlier iterations v0 to v3, kept for reference, not installed
```

## License

Apache 2.0. See `LICENSE`.
