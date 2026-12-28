# ADR-035: Check the egress address before a live run

- **Status**: Implemented
- **Date**: 2026-12-20
- **Last Updated**: 2026-12-29
- **Author**: Aditya Zagade

## Context

Zerodha accepts an API order only from an address registered on the Kite
developer account. The rule comes from SEBI's retail algo framework and
NSE's operating procedures; what matters to this repository is how Zerodha
applies it (support pages checked 2026-12-20):

- "Your order may be rejected if the whitelisted IP does not exactly match
  the public IP from which your requests reach Zerodha."
- One primary address and one optional secondary. "You can make only one
  change per calendar week, and updates take effect instantly."
- "All other API endpoints (WebSocket data, order book, positions, etc.)
  remain accessible from any IP." Only the order calls are checked.
- IPv4 and IPv6 are both accepted, and an order that leaves over IPv6 while
  only an IPv4 address is registered is rejected.

The owner travels, so the Mac this strategy runs on has no fixed address.
Since 2026-12-20 the arrangement is a WireGuard tunnel from the Mac to a
small server the owner rents in Mumbai, whose static IPv4 address is the
one registered. The strategy, `.env`, the Kite session and `runs/` stay on
the Mac; the server forwards packets and holds nothing. The tunnel is
switched on for a run and off afterwards, by hand. This ADR's examples use
`203.0.113.10` for the registered address.

That leaves one manual step between the owner and a live run: activate the
tunnel and confirm with `curl` that the Mac's traffic leaves from the
registered address. Nothing in the repository knows about it. What a live
run does today when the step is forgotten, read from the code:

- **Everything up to the first order works.** Login, instruments, candles,
  quotes and the NSE files are not address-checked, so the run gathers its
  data and reaches its decisions as usual.
- **Then the broker refuses the orders**, and the run handles that in one of
  two ways, depending on a thing we do not know: whether Kite reports the
  refusal as an error from `place_order` or as an order whose status is
  `REJECTED`. Neither Zerodha page says.
  - *As an error.* `KiteBroker.call` retries only "too many requests"; any
    other exception "propagates untouched". Nothing between `_place` and
    `main()` catches it: `execution.py` has no handler at all, and the
    three in `pipeline.py` wrap the snapshots and the sizing, never
    `trade()`. `main()` ends the run as `failed:<ExceptionType>` at the
    first order.
  - *As a rejected order.* `_place` logs "nothing filled ... nothing
    booked" and returns a zero fill (ADR-019). The run goes on to the next
    intent, every order meets the same fate, and the run ends `completed`.
    Every order it sent shows as `SKIP:no_fill` in `exits.csv`,
    `sizing.csv` and `candidates.csv`, and a holding the strategy wanted
    out of stays in the portfolio for another week.
- **In both cases the resize date can be stamped.** `resize_positions`
  writes `last_resize_date` to `strategy_state.json` before it sends
  anything, "trades or not" (ADR-027). A run whose resize orders were all
  refused still pushes the next rebalance twelve days out.

ADR-019 already keeps a refused order out of the ledger, so no money moves
and no number is wrong. The cost is a week's run that did nothing, or half
of nothing, with the cause visible only to someone who reads the log and
recognises a rejection message they have never seen before.

Two facts found while setting the tunnel up shape the decision:

- `api.kite.trade`, the host `KiteConnect` sends every request to, resolves
  to both A and AAAA records. Which family an order leaves by is the
  operating system's choice. A check against a separate "what is my IP"
  service that happens to be IPv4-only does not answer the question.
- `https://api.kite.trade/cdn-cgi/trace` answers an unauthenticated GET
  with a few `key=value` lines, one of which is `ip=<the address the
  request arrived from>`. It is a feature of the Cloudflare edge in front
  of Kite, not a Kite API. From the Mac with the tunnel active, Python's
  `urllib` reached it over IPv4 in 0.2 s and was shown the registered
  address.

## Decision

A run establishes the address its Kite requests leave from, compares it
with the addresses the owner says are registered, and a live run refuses to
start on a mismatch.

**The setting.** `KITE_REGISTERED_IPS`, in the safety switches: up to two
addresses separated by a comma, IPv4 or IPv6, matching Zerodha's two slots.
Each is validated as an address when the settings load. **Empty, the
default, turns the check off**, so CI, the golden test and anyone running
this without a registered address see no change.

```sh
KITE_REGISTERED_IPS=203.0.113.10
```

**The source.** One GET to `https://api.kite.trade/cdn-cgi/trace` with the
standard library, a 5-second timeout, no credentials and no cookies; the
`ip=` line is the address. It is chosen over a third-party echo service
because it is the same host, the same name resolution and the same choice
of address family as the order call that follows. Addresses are compared as
`ipaddress` objects, so two spellings of one IPv6 address are equal.

**The check.** A new module, `egress.py`, with no state:

- `fetch_trace(url) -> str`: the GET.
- `seen_address(text) -> IPv4Address | IPv6Address | None`: the `ip=` line,
  `None` when it is absent or unreadable.
- `check_egress(registered, fetch=fetch_trace) -> EgressCheck`: a frozen
  record of the address seen and a verdict, one of `off` (nothing
  registered in the settings), `match`, `mismatch`, or `unknown` (the
  request failed or carried no address).
- `gate(check, mode) -> str | None`: the abort status for this run mode, or
  `None` to go on. The whole decision table below is this one pure
  function, so `main()` gains an `if` and nothing to test.

**What each mode does with the verdict.**

| Mode | `match` | `mismatch` | `unknown` |
| --- | --- | --- | --- |
| live | go on | abort `aborted:egress_ip` | abort `aborted:egress_unknown` |
| kill | go on | abort `aborted:egress_ip` | ERROR, go on |
| paper, plan | INFO | WARNING, go on | WARNING, go on |

- A **live** run that cannot show it is leaving from a registered address
  does not start. `unknown` is treated like `mismatch` because the probe
  goes to the host the orders go to: if it cannot be reached, the run would
  fail a minute later anyway.
- The **kill switch** is treated on the evidence. A `mismatch` is evidence
  that every sell would be refused: going on would liquidate nothing and
  spend the minutes that matter finding that out, so the run stops and says
  what will work. An `unknown` is no evidence at all, only a check that
  could not run, and it never holds a liquidation back: it is logged at
  ERROR and the broker's answer decides.
- **Paper and plan** runs send nothing, so they only report. This makes the
  plan run the rehearsal it already is for everything else (ADR-022): a
  plan with the tunnel off says that a live run from here would be refused.

**Where.** In `main()`, after the weekday guard and the run directory,
before `authenticate`. An aborted run therefore has a directory, a log and
a `run.json`, costs no browser login, and has read or written no account
state. The log line names both addresses and what to do:

```text
ERROR  Kite requests leave from 198.51.100.7, which is not a registered address (203.0.113.10).
       Activate the tunnel and run again. Nothing was sent and nothing was written.
```

A kill run adds the two other ways out, because the setting itself may be
what is wrong and the positions may not be able to wait:

```text
ERROR  KILL SWITCH not started: nothing was sold.
       If the registration changed and KITE_REGISTERED_IPS is stale, run again with it empty.
       Or sell by hand in Kite, which is not an API order and needs no registered address.
```

`run.json` records `egress: {"seen": ..., "registered": [...], "verdict":
...}` for every run with the check on. The process exits non-zero on an
abort, as it does for a failed run. Only the parsed address is logged or
recorded, never the body of the response.

**What it does not do.** It does not ask Zerodha what is registered; we
know of no Kite Connect call for that, so the check is against the owner's
own setting. It
does not look again after the start. It does not touch the `Broker`
protocol, the pipeline or the strategy.

## Consequences

### Positive

- The forgotten tunnel is caught in a second, before login, with a message
  that names the cause and the remedy, instead of somewhere inside the run
  as a refusal the code was never written to recognise.
- A run that would have ended `completed` with every order refused, and the
  resize date stamped for nothing, no longer happens in the common case.
- The address the run left from is on record in `run.json`. When an order
  is refused for its address, the first question has an answer.
- A plan run now rehearses the address as well as the decisions.

### Negative

- **It checks once, at the start.** The first order goes out after the
  data is gathered, which is minutes later. A tunnel switched off or lost
  in between is not caught here; the broker refuses those orders, as it
  does today. Option 3 is the answer to that and is not taken yet.
- **It trusts the setting.** Change the registration at Zerodha without
  changing `.env` and a live run is blocked that would have worked, or
  passed that will be refused. The weekly limit on changes makes this rare;
  it does not make it impossible.
- **The source is not a contract.** `/cdn-cgi/trace` exists because Kite
  sits behind Cloudflare. If that changes, the verdict becomes `unknown`
  and every live run aborts until `KITE_REGISTERED_IPS` is emptied or a new
  ADR picks another source.
- It shows where one request left from. A later connection could in
  principle take the other address family; with the tunnel as built, IPv6
  cannot leave the Mac at all, so this is a limit of the check, not a hole
  in the setup.
- One more setting, and one more outbound request per run.

### Neutral

- `aborted:empty_universe` returns normally and exits zero; the two new
  aborts exit non-zero. The difference is deliberate, since these need the
  operator, and is noted here so nobody tidies it away.
- The backtest and the test suite do not go through `main()` and are
  unaffected; the golden files do not move.
- No new dependency. `urllib` and `ipaddress` are in the standard library.
- The registered address is not a credential and may be logged. Rule 9
  also forbids printing the contents of a Kite response; the trace body is
  parsed for its one line and discarded. The setting lives in `.env`, which
  is not committed.

## Alternatives Considered

### Option 1: The status quo, a manual `curl` before each run

Activate the tunnel, run `curl -4` against an echo service, read the
answer, then start the run.

**Pros:**

- No code. Nothing to maintain, nothing to go stale.
- The broker enforces the rule regardless; no unsafe order can get through.

**Cons:**

- It depends on the owner remembering, once a week, often in a hotel.
- The failure it leaves behind is the quiet one described in Context: a
  completed run that did nothing and stamped the resize date.
- `curl -4` forces IPv4. It does not show which family Python picks for
  `api.kite.trade`.

### Option 2: A wrapper script outside the repository

A shell script that brings the tunnel up, checks the address, starts the
run and takes the tunnel down.

**Pros:**

- Automates the whole routine, including the two steps this ADR leaves
  manual.
- Keeps network plumbing out of a strategy repository.

**Cons:**

- The run can still be started without it: from the cockpit, from the
  console, or by typing the command. The guard has to be where the orders
  are sent from to be a guard.
- Untested, unversioned, and invisible to `run.json`.
- It can be added later on top of this decision; it does not replace it.

### Option 3: Check before every order

A `Broker` wrapper in the manner of `PaperBroker` that repeats the check
before each `place_order`, remembering the answer for a short time.

**Pros:**

- Closes the gap between the start of the run and the first order, and
  catches a tunnel lost in the middle of a run.
- Sits behind the existing protocol (ADR-008); the pipeline does not change.

**Cons:**

- A mismatch found mid-run has to raise, and a run that raises mid-way
  leaves booked trades without a `next_portfolio.csv`. Doing that well
  means deciding how a run stops halfway, which is a larger question than
  this one.
- The broker already refuses those orders. What this adds over the status
  quo is a better-named failure, and we do not yet know what the unnamed
  one looks like.
- Worth revisiting once a real refusal has been seen and recorded.

### Option 4: Recognise the broker's refusal where it happens

Leave the start alone; teach `KiteBroker` or `_place` to recognise an
address refusal and stop the run with a named reason on the first one.

**Pros:**

- Uses the only authority there is: Zerodha's own answer, against what is
  actually registered.
- Covers the whole run, not only its start.

**Cons:**

- It needs the shape of a refusal nobody here has seen, and producing one
  on purpose means sending a live order from the wrong address.
- It acts after the login and the data gathering, not before.
- Complementary to this ADR; it could follow as its own once the first
  refusal is on record.

### Option 5: A third-party echo service

Ask `checkip.amazonaws.com`, `api.ipify.org` or similar.

**Pros:**

- Purpose-built, documented, and independent of how Kite is hosted.

**Cons:**

- A different host, so a different route and possibly a different address
  family from the order call. The common ones are IPv4-only while
  `api.kite.trade` also has AAAA records.
- One more party that learns when a run starts.

## Implementation Plan

1. **The setting and the module**, one commit: `KITE_REGISTERED_IPS` on
   `Settings` with its validation; `egress.py` with `fetch_trace`,
   `seen_address`, `check_egress`, `EgressCheck` and `gate`. Tests in
   `tests/test_egress.py` against a fake fetch, no network: a match on
   either of two addresses, a mismatch, an IPv6 address in two spellings, a
   trace with no `ip=` line, a fetch that raises, the empty setting, and
   every cell of the mode table. Settings tests for a malformed address and
   for a third address.
2. **The wiring**, one commit: the call in `main()`, the `egress` record in
   `run.json`, the log lines, the two abort statuses and the exit code.
3. **Docs**, in the last commit: `.env.example` regenerated
   (`uv run python -m stocks_on_the_move.settings --example`);
   `ONBOARDING.md` gains the tunnel and the address in the live-run steps
   and the new statuses where `run.json` is described.
4. **Validation before Implemented.** Suite green, `uv run ty check` clean,
   golden files unmoved. Then by hand, with `RUNS_DIR` on a scratch
   directory: a `PLAN_ONLY=1` run with the tunnel active reports `match`;
   the same with the tunnel off reports `mismatch` and completes; a live
   run on the trading weekday with the tunnel off aborts before the login
   prompt with `aborted:egress_ip` and a non-zero exit, having sent and
   written nothing.

## References

- ADR-005 (the login this check runs ahead of), ADR-006 (the run directory
  and `run.json`), ADR-008 (the `Broker` protocol, which this leaves
  alone), ADR-019 (why a refused order never reaches the ledger), ADR-022
  (plan mode as the rehearsal), ADR-027 (the resize date written before the
  orders), ADR-034 (`NsePriceBands`, the pattern for an injected fetch)
- `src/stocks_on_the_move/momentum.py` (`main`, `run_mode`),
  `broker.py` (`KiteBroker.call`, `place_order`), `execution.py`
  (`_place`), `pipeline.py` (`resize_positions`)
- Zerodha, *Static IP*:
  <https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip>
- Zerodha, *Kite Connect API FAQs*:
  <https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/kite-connect-api-faqs>
  — the two slots, the weekly change limit, which endpoints are checked,
  IPv6. The two pages give different start dates for the rule (2025 and
  2026); the rule is in force either way.

## Implementation Status

Accepted by the owner on 2026-12-20, as written: the three questions in
Notes stand as the Decision answers them.

The code and its tests were written on 2026-12-20. Implemented on
2026-12-29, on the owner's word: an ADR whose code changes are done is
marked Implemented. That sets aside the condition of step 4 of the plan,
the by-hand validation. Of its three runs, the owner's run records in
`runs/` show this on 2026-12-29:

- **`mismatch`, and the run completes**: seen. Five plan runs from
  2026-12-21 to 2026-12-27 each recorded `mismatch` and completed.
- **`match` with the tunnel active**: no run on record.
- **A live run with the tunnel off that aborts as `aborted:egress_ip`**:
  no run on record. No live run has been made since the check was built.

The plan puts those runs in a scratch `RUNS_DIR`, so one made there is
not in these records. The two that are not on record are still worth
making before the first live run: the abort is what this ADR is for, and
it has been seen in the tests alone.

- **The setting** (`settings.py`): `KITE_REGISTERED_IPS` is a string,
  validated and kept in canonical spelling, with the parsed addresses on
  `Settings.registered_addresses`. A string because pydantic-settings reads
  a list-typed variable as JSON, and a plain comma list is what belongs in
  `.env`. The error for a malformed entry names the variable and never the
  value.
- **The check** (`egress.py`): `fetch_trace`, `seen_address`,
  `check_egress`, `EgressCheck`, `gate` and `report`. Every failure of the
  probe, of any exception type, is the verdict `unknown`. With nothing
  registered no request is made.
- **One departure from the Decision's wording.** `gate` takes
  `sends_orders` and `kill`, not the run mode. `KILL_SWITCH=1` with
  `ALLOW_KITE_EXECUTION=0` is a kill run that sends nothing, and the mode
  name alone would have stopped it; the table's rows are otherwise as
  written, and the tests cover each cell.
- **The wiring** (`momentum.main`): step 1.5, after the run directory and
  before `authenticate`; `egress` in `run.json`; exit status 1 on an abort.
- **Tests**: `tests/test_egress.py` with a fake probe and no network,
  including `main()` itself with the login and the pipeline stubbed, which
  the entry point did not have before; five more in `tests/test_settings.py`.
  The suite is 400 tests, `ty` clean, golden files unmoved.
- **Commits**: two where the plan has three. The module's tests drive
  `main()`, so the module, the setting and the wiring go in together, and
  the documents follow.

## Notes

The questions put to the owner, settled at acceptance as the Decision has
them:

1. **`unknown` on a live run: abort or warn?** The Decision aborts, on the
   reasoning that the probe and the orders share a host. The other view is
   that a check which cannot run should not stop a run the broker might
   accept.
2. **The kill switch on a `mismatch`: abort or go on?** The Decision
   aborts, with the override in the message. Going on would only help when
   the setting is stale, and that case has its own way out: run again with
   `KITE_REGISTERED_IPS` empty. The price is one extra step in an emergency
   when the setting is the thing that is wrong.
3. **Should paper and plan runs probe at all?** The Decision says yes, for
   the rehearsal. The alternative keeps those runs free of the extra
   request.

Unknown, to be recorded here when first seen: what Kite returns for an
order from an unregistered address — the exception type or the
`status_message`. That one observation decides whether Option 3 or
Option 4 is worth its own ADR.
