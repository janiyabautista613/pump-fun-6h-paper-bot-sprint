"""Launch Sniper + Rider: a deterministic paper-trading bot for the pump.fun 6h replay.

Design, from measuring the dev window (24h, 1222 coins) rather than from hope:

* After the replay's 2-slot fill lag, every momentum trigger tested has a
  NEGATIVE mean forward return: buying a coin that already ran 20% means
  buying the crowd's exit. Dip-buying loses too. The only entries that come
  close to breakeven are launch entries: buying in the first few slots after
  a coin is created, while its real reserves are already >= 1 SOL, so the
  1%-of-reserves size cap still allows a counting (>= 0.01 SOL) buy.
* Even launch entries lose about 1 mSOL per coin on average, and that loss
  is almost entirely friction (1.25% curve fees each way + 105k lamports tx
  per order). So the core must be cheap and fast: one small buy per coin in
  its first 3 slots, once its real reserves reach 0.3 SOL, sell everything
  at +15%, cut at -12%, never hold past 10 slots, and leave at once when the
  creator sells (a creator dump is the classic rug tell). The buy takes
  whatever fill the launch gives it: refusing a fill that jumped in the
  2-slot latency only rejects the hottest coins, which are the trade.
* The way to beat zero is positive skew, not a better average. About 4% of
  coins run 10x from creation and 3% complete the curve (~15x). An earlier
  version let the 30% left after the first take-profit RIDE with a trailing
  stop, and it did catch one +0.107 SOL runner — but the ride's extra order
  and its downside on the other riders cost more than that win, so this
  version sells everything at +15% and banks the pop. (The ride code stays
  in place, switched off by TAKE_PROFIT_SHARE = 1.00, for a later A/B.)
* Anti-rug filters, all cheap: skip a launch whose creator already sold,
  skip one bundled by more than 5 distinct non-creator buyers in its first
  slots, and never chase a coin whose price already faded 10% off its young
  peak.

Deterministic: no clock, no environment, no randomness. Every decision is a
pure function of the batches the harness has delivered so far, in order.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL

# --- tuning knobs ------------------------------------------------------------
STAKE_LAMPORTS = 100_000_000          # 0.10 SOL per launch
MIN_BUY_LAMPORTS = 10_000_000         # 0.01 SOL: a round trip below this does not count
MIN_RQ_LAMPORTS = 300_000_000         # need real reserves >= 0.3 SOL to consider a launch
MAX_AGE_SLOTS = 3                     # buy only in a coin's first 3 slots: the pop is the trade
MAX_BUYERS = 5                        # more distinct early buyers smells like a bundle
FADE_FROM_PEAK = 0.90                 # skip a launch already 10% off its young peak
TAKE_PROFIT_MULT = 1.15               # sell everything here (+15%)
TAKE_PROFIT_SHARE = 1.00
STOP_LOSS_MULT = 0.88                 # sell everything here (-12%)
MAX_HOLD_SLOTS = 10                   # never hold the core past 10 slots
RIDE_TRAIL = 0.75                     # rider exits 25% below its peak
RIDE_TRAIL_WIDE = 0.65                # ... 35% once real reserves pass 40 SOL (completion chase)
RIDE_RQ_LAMPORTS = 40_000_000_000     # 40 SOL of real reserves: ~46% of such coins complete
BUY_SLIPPAGE_BPS = 10000              # accept the fill: on a launch the pop IS the trade;
                                      # refusing it only rejects the hottest coins
SELL_SLIPPAGE_BPS = 10000             # exits must go through even in a fast dump
CASH_RESERVE_LAMPORTS = 200_000_000   # keep 0.20 SOL cash untouched


def price_of(curve):
    """Marginal price in lamports per token, from virtual reserves."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


class MintBook:
    """Everything tracked about one mint, in first-seen order."""

    __slots__ = ("p0", "create_slot", "creator", "trades", "peak",
                 "decided", "dev_sold", "buyers", "rq")

    def __init__(self, p0, slot, creator):
        self.p0 = p0
        self.create_slot = slot
        self.creator = creator
        self.trades = 0
        self.peak = p0
        self.decided = False
        self.dev_sold = False
        self.buyers = set()  # distinct non-creator buyers, while undecided
        self.rq = 0


class PositionBook:
    """Everything tracked about one open position."""

    __slots__ = ("entry_px", "peak", "tp_taken", "riding", "opened_slot",
                 "tokens", "exiting", "decided_slot")

    def __init__(self, entry_px, slot, tokens, decided_slot):
        self.entry_px = entry_px
        self.peak = entry_px
        self.tp_taken = False
        self.riding = False
        self.opened_slot = slot
        self.tokens = tokens
        self.exiting = False
        self.decided_slot = decided_slot


mints = {}       # mint -> MintBook (insertion ordered, never iterated for orders)
positions = {}   # mint -> PositionBook, mirrors state.positions


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots_open = caps["max_open_positions"] - state.committed_position_count()
    orders = []
    # Orders already in flight: never double-order the same mint while one
    # is unresolved (a fill lands 2 slots after the decision).
    pending_buys = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "buy"}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}
    now_slot = batch["slot"]

    # --- 1. fold this batch's fills into our books -------------------------
    for f in batch["fills"]:
        mint = f["mint"]
        if f["client_id"].startswith("_"):
            # A harness close (complete / flatten / write-off): position is gone.
            positions.pop(mint, None)
            continue
        if f["status"] != "filled":
            continue
        if f["side"] == "buy":
            tokens = int(f["token_amount"])
            quote = int(f["quote_lamports"])
            if tokens <= 0:
                continue
            fill_px = quote / tokens
            book = positions.get(mint)
            if book is None:
                book = positions[mint] = PositionBook(
                    fill_px, f["slot"], tokens, f["decided_slot"])
            else:
                total_tokens = book.tokens + tokens
                book.entry_px = ((book.entry_px * book.tokens) + fill_px * tokens) / total_tokens
                book.tokens = total_tokens
                book.peak = max(book.peak, fill_px)
        else:  # a sell fill: only the fill may shrink the tracked position
            book = positions.get(mint)
            if book is not None:
                book.tokens -= int(f["token_amount"])
                book.exiting = False
                if book.tokens <= 0:
                    positions.pop(mint, None)

    # Drop book entries for positions the harness no longer reports.
    for mint in list(positions):
        if mint not in state.positions:
            positions.pop(mint, None)

    # --- 2. fold this batch's events into the mint books --------------------
    traded = []
    dev_sold_now = set()
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in mints:
                p0 = (int(e["virtual_quote_reserves"])
                      / int(e["virtual_token_reserves"]))
                mints[mint] = MintBook(p0, e["slot"], e.get("creator"))
            continue
        if kind == "CompleteEvent":
            book = mints.get(mint)
            if book is not None:
                book.decided = True
            positions.pop(mint, None)
            continue
        # TradeEvent
        book = mints.get(mint)
        if book is None:
            px = (int(e["virtual_quote_reserves"])
                  / int(e["virtual_token_reserves"]))
            book = mints[mint] = MintBook(px, e["slot"], e.get("creator"))
        px = (int(e["virtual_quote_reserves"])
              / int(e["virtual_token_reserves"]))
        book.trades += 1
        book.rq = int(e["real_quote_reserves"])
        if px > book.peak:
            book.peak = px
        if e["is_buy"]:
            user = e.get("user")
            if user is not None and user != book.creator and book.buyers is not None:
                book.buyers.add(user)
        else:
            if e.get("user") is not None and e.get("user") == book.creator:
                book.dev_sold = True
                dev_sold_now.add(mint)
        traded.append(mint)

    # --- 3. exits first: they free a slot and lock in gains -----------------
    for mint, holding in list(state.positions.items()):
        if mint in pending_sells:
            continue  # a sell is already in flight for this mint
        book = positions.get(mint)
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        px = price_of(curve)
        if px <= 0:
            continue
        if book is None:
            tokens = holding.token_amount
            entry = (holding.cost_lamports / tokens) if tokens else px
            book = positions[mint] = PositionBook(
                entry, now_slot, tokens, now_slot)
        if book.exiting:
            continue
        if px > book.peak:
            book.peak = px
        entry = book.entry_px
        tokens = holding.token_amount
        sell_tokens = 0
        if mint in dev_sold_now:
            sell_tokens = tokens  # the creator just dumped: leave at once
        elif book.riding:
            trail = RIDE_TRAIL_WIDE if curve.real_quote_reserves >= RIDE_RQ_LAMPORTS else RIDE_TRAIL
            if px <= book.peak * trail:
                sell_tokens = tokens
        elif px <= entry * STOP_LOSS_MULT:
            sell_tokens = tokens
        elif px >= entry * TAKE_PROFIT_MULT:
            sell_tokens = int(tokens * TAKE_PROFIT_SHARE)
            book.tp_taken = True
            book.riding = True
        elif now_slot - book.opened_slot > MAX_HOLD_SLOTS:
            sell_tokens = tokens
        if sell_tokens > 0:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": sell_tokens,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            if sell_tokens >= tokens:
                # Keep the book until the fill lands: re-creating it would
                # lose tp_taken / riding and could re-buy into an exit.
                book.exiting = True

    sold_mints = {o["mint"] for o in orders}

    # --- 4. entries: launches in their first slots, with real money in -----
    for mint in traded:
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        if mint in sold_mints or mint in pending_buys or mint in pending_sells:
            continue
        if mint in state.positions or mint in positions:
            continue  # one buy per coin: no pyramiding, no re-entry
        book = mints.get(mint)
        if book is None or book.decided:
            continue
        age = now_slot - book.create_slot
        if age > MAX_AGE_SLOTS:
            book.decided = True
            book.buyers = None
            continue
        if book.dev_sold:
            book.decided = True
            book.buyers = None
            continue
        if book.buyers is not None and len(book.buyers) > MAX_BUYERS:
            continue  # bundled launch: wait for the dump, do not join it
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            book.decided = True
            continue
        if curve.real_quote_reserves < MIN_RQ_LAMPORTS:
            continue  # not enough real money yet for a counting buy
        px = price_of(curve)
        if px <= 0 or book.p0 <= 0:
            continue
        if px < book.peak * FADE_FROM_PEAK:
            continue  # already fading off its young peak
        cap = state.max_buy_lamports(mint)
        if cap < MIN_BUY_LAMPORTS or slots_open <= 0:
            continue
        amount = min(cap, STAKE_LAMPORTS)
        if free < amount + tx + CASH_RESERVE_LAMPORTS:
            continue
        book.decided = True
        book.buyers = None
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        slots_open -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
