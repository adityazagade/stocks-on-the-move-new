# ADR-058: After Market Orders for a run before the open

- **Status**: Rejected
- **Date**: 2027-01-01
- **Last Updated**: 2027-01-01
- **Author**: Aditya Zagade

## Context

The owner would like to start the weekly run on the morning of the trading
weekday, before the market opens. The code sends regular orders alone
(`KiteBroker.place_order`), and a regular order outside market hours is
accepted and then rejected (ADR-019). Zerodha has a kind of order for those
hours, the After Market Order, and Kite Connect takes it as the variety
`amo`.

What the broker's and the exchange's pages say, read on 2026-12-31:

- Zerodha takes such an order in an NSE share from 16:00 to 08:58, except
  between 01:00 and 05:30. Market and limit orders go to the exchange at
  09:00, into the pre-open auction, and orders in an ETF at 09:15.
- Since 2026-09-07 the auction takes market orders until 09:05 and closes to
  limit orders at a random moment between 09:08 and 09:10. It is matched by
  09:12, and continuous trading starts at 09:15.
- Kite's order book lasts one day.

Whether Zerodha lets a purchase sent before the open count on the money of a
sale sent beside it was found on no page.

## Decision

What was weighed: a live run started before 08:58 sends its orders with the
variety `amo` and ends, and a second run after the open reads what became of
them and books it.

**It is rejected.** The strategy decides each order on the outcome of the
one before, and these orders leave together before any of them has an
outcome:

1. **The money.** Sales come before purchases because they pay for them.
   Before the open no sale has traded.
2. **The price.** A purchase is held against its trailing stop at the live
   price (ADR-046), and one in a series without market orders against the
   spread (ADR-034). Before the open the last price is the day before's and
   the book says little, so a share that opens far below its stop would be
   bought.
3. **The sizes.** Each size follows from the equity the fill before it left,
   and is cut to the cash there is. Here every size would go by the last
   close.
4. **The ledger.** Cash and positions are booked from fills (ADR-019). They
   would be wrong from the first run to the second, and would stay wrong if
   the second were not made the same day.

The code goes on sending regular orders alone.

## Consequences

### Positive

- One run decides, sends, confirms and books, as it does now.
- No record of pending orders has to outlive a run.

### Negative

- The computer has to be on, and connected, when the orders leave.
- The opening auction's price is not to be had. It is the price a replay
  fills at (ADR-038), so the two stay some minutes apart.

### Neutral

- Nobody has measured which of the two gets the better prices. This is
  decided on what each can check and book, and not on returns.

## Alternatives Considered

### Option 1: Start the live run after the open (status quo)

**Pros:**

- Every check reads a live price, and nothing has to be built.
- A plan made before the open fills the day's candle cache, so that the live
  run after it has little left to download.

**Cons:**

- Somebody has to start it at the right time. Nothing in the code looks at
  the hour.

### Option 2: One run that waits for the open

The run is started in the morning, prepares its data, waits until some
minutes after 09:15 and then trades as it does now.

**Pros:**

- It can be started before the open, and keeps every check.

**Cons:**

- The computer has to stay awake and connected through the wait.
- The address, the session and the account have to be read again after it.

### Option 3: After Market Orders for the sales alone

The sales leave before the open and the purchases after it.

**Pros:**

- No purchase is sent on an old price.

**Cons:**

- It still takes two runs, with the sales unbooked between them, and the
  computer has to be on after the open all the same.

## Implementation Plan

None.

## References

- ADR-019, ADR-034, ADR-038, ADR-046
- [What is After Market Order (AMO) and its timings](https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/what-is-amo-and-when-can-we-place-it)
- [NSE, the pre-open session of the equity market](https://www.nseindia.com/static/products-services/equity-market-pre-open)

## Implementation Status

**Rejected by the owner on 2027-01-01**, before any code was written. The
reviewer had looked into it and advised against it as well.

## Notes

It is worth another look if the computer cannot be on after the open.

Two things came up beside it and are not decided here. Each would need an
ADR of its own: a run that waits for the open (Option 2), and a check that
no live order leaves while the market is closed.
