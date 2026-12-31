# ADR-057: Market orders with the broker's protection

- **Status**: Implemented
- **Date**: 2026-12-31
- **Last Updated**: 2026-12-31
- **Author**: Aditya Zagade

## Context

**The run sends orders that Zerodha says it rejects.** Its Kite Connect FAQ
answers "Are market orders blocked via API?" with: "Yes. You must place
market orders with market protection. Orders with a market protection value
of 0 are treated as unprotected market orders and will be rejected." The
rule holds since 2026-04-01, when the exchanges' rules for orders through an
API came in.

`KiteBroker.place_order` sends a MARKET order without the field. That is
every order in a share of series EQ: the entries, the exits, the trims, the
sales for a withdrawal and the kill switch's. Only BE, BZ and the other
series without market orders get a LIMIT order. Nothing in this program has
met the refusal yet. The next live run would.

**What a refusal does** depends on where it comes:

- Kite answers the send with an error of the 4xx kind. The row reads
  `REFUSED`, nothing is booked for the order and the run ends (ADR-042,
  ADR-049). What it booked before stays booked.
- Kite takes the order and it is rejected afterwards. The row reads
  `REJECTED`, nothing is booked and the run goes on to the next (ADR-019).
- The send gets no answer that says. The row stays `SENDING` and the run
  ends. Kite's order book has the truth.

Which of the first two an order without protection meets we do not know.
Either way no share of series EQ is bought or sold, by a kill switch
neither.

**What the protection is.** The order trades at the best price there is,
within a range around the last price as Kite has it when it places the
order: 2% for a share under Rs 100, 1% from Rs 100 to Rs 500 and 0.5%
above, by Zerodha's page. What cannot trade within the range stays open as
a LIMIT order at its end. That price is not the one the run saw, which was
read a moment before. The API takes the field `market_protection`: a
percentage above 0 up to 100, or -1 for the broker's own figure. Kite's
Python client has it since 5.1.0. The lock file has 5.2.1, and the bound in
`pyproject.toml` still lets 5.0.1 in, which does not have it.

## Decision

**1. Every MARKET order carries `market_protection=-1`**, the broker's own
figure, and `validity=DAY`. `KiteBroker.place_order` adds both, for a
purchase and a sale alike, the kill switch's among them. A LIMIT order
carries no protection and is sent as it is today.

**2. Nothing else of the run knows of it.** The strategy decides, prices
and records a MARKET order as before. It is the broker's word for how such
an order is sent, and words of that kind live in the adapter (ADR-008).
There is no setting.

**3. What does not fill is dealt with as today.** The run waits
`FILL_TIMEOUT_SECONDS`, asks for the rest to be cancelled, asks again what
became of the order and books what filled (ADR-019). A holding that did not
sell stays and is judged again on the next run. An order that has no final
status even then is to be looked up in Kite's order book, for it may still
fill. The warning says so already, and a later run of the day takes it that
it may have (ADR-042).

**4. The bound becomes `kiteconnect>=5.1.0,<6`**, through uv. A test asks
the real client, with its transport replaced, for what goes over the wire.

## Consequences

### Positive

- Entries, exits and the kill switch can be sent again.
- An order no longer trades at any price a thin book has, but within the
  broker's range.

### Negative

- An exit can be left unfilled where the price falls through the range in
  the seconds of the order: 0.5% for a share above Rs 500. The holding then
  stays a week, or until the owner runs again.
- A purchase can still cost more than the run reckoned. It allows
  `SLIPPAGE_PCT`, 0.05%, and the range is 0.5% to 2%.
- It cannot be tried without a real order: Kite has no sandbox. The first
  live run is the proof.

### Neutral

- Plans, paper runs and replays send nothing to Kite and are as they were.
  A plan cannot show whether Kite would take the order.
- Kite's order book may show such an order as LIMIT. The run does not read
  the type back.

## Alternatives Considered

### Option 1: As it is (status quo)

**Pros:**

- None, if the broker does what it says.

**Cons:**

- The next live run buys and sells no share of series EQ.

### Option 2: A percentage of our own, or a setting

A wider one, 3% say, would let an exit follow a fast fall.

**Pros:**

- An exit is less likely to be left open.

**Cons:**

- A price beyond the day's band may be refused by the exchange, and nobody
  here has measured what is enough. The broker's figure is made for this
  and moves with its rules.

### Option 3: LIMIT orders at the best ask and bid for every share

**Pros:**

- One kind of order, and a price the run chose.

**Cons:**

- A depth quote for each order, and a price that moves a tick leaves the
  order open, for exits too. It changes how every order is priced, days
  before a live run.

### Option 4: Try again without the field, or as LIMIT, after a refusal

**Pros:**

- A run goes on where our reading of the rule is wrong.

**Cons:**

- A second order for one decision is what ADR-036 and ADR-042 keep the run
  from sending.

## Implementation Plan

1. The two fields, the bound and the lock, `ONBOARDING.md`. Tests of what
   the installed client sends, over a transport of ours: a MARKET purchase
   and sale with -1 and DAY, a LIMIT purchase and sale without the field and
   with the price they had.
2. Implemented when that is on `main`. By hand, at the first live run:
   whether Kite took the first MARKET order, and its status and fill after
   that, from `orders.csv` and Kite's order book. That page need not show
   the -1. If the order is refused, nothing is booked for it, and Kite's
   order book or the type of the error in the log says of what kind it was.

## References

- ADR-003, ADR-008, ADR-019, ADR-034, ADR-036, ADR-042, ADR-049, ADR-050
- `broker.py` (`KiteBroker.place_order`), `pyproject.toml`
- Read on 2026-12-31: [Kite Connect's FAQ][faq], [market protection and
  its percentages][mpp], [the client's 5.1.0][client], and by the reviewer
  [the orders of the API][orders]

[faq]: https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/kite-connect-api-faqs
[mpp]: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/market-price-protection-on-the-order-window
[orders]: https://kite.trade/docs/connect/v3/orders/
[client]: https://github.com/zerodha/pykiteconnect/releases/tag/v5.1.0

## Implementation Status

Accepted on 2026-12-31 on the reviewer's word, after one round of
corrections: "I accept ADR-057 as revised on 31 December 2026, with
ADR-049's existing exception for HTTP 429 retries unchanged." The owner had
left an acceptance to the reviewer in words meant for ADR-056. Told that
they had been taken for this one, the owner wrote: "Okay, but let's work on
ADR-057 first."

**Implemented on 2026-12-31.** `KiteBroker.place_order` sends -1 and DAY on
a MARKET order, and the bound is raised; the lock file keeps 5.2.1. The
tests read the form the installed client would post, for both sides of both
kinds of order, and notice eight wrong versions of the new lines. The suite
of 2,543 tests passes on Python 3.13 and 3.12, with the hooks. The reviewer
approved the code, and corrected one sentence of `ONBOARDING.md`.

Still to be done by hand, at the first live run: step 2 of the plan.

## Notes

The review looked for other rules that could refuse an order, and found
none that every order meets. Two things are left for an ADR of their own:

- A sale in BE or BZ without a bid goes out at the last price, which
  nothing holds against the share's tick.
- `NO_MARKET_SERIES` has no SZ. A holding NSE moves there would be sent as
  a MARKET order.
