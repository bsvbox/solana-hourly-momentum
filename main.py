"""Solana hourly momentum rotation bot (paper replay only).

Strategy, deliberately plain to avoid overfitting a 72-hour window:
- Rank the 7 symbols by blended 6h/12h momentum, penalised by hourly
  volatility, every bar.
- Hold the top 3 with positive score at about 20% of equity each
  (inside the 25% max-weight cap), rebalancing at most every 6 bars.
- Exit a holding early if its score turns negative or it is down
  more than 4% from cost.
- If nothing has positive momentum, hold only the least-bad symbol
  at 15% so the bot still participates if the market turns up,
  keeping most capital in cash in a downtrend (which is how it can
  finish above buy-and-hold when prices fall).
Deterministic: no clock, no randomness, no network.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

HISTORY = {}
LAST_REBALANCE = [-100]
TRADES = [0]


def score(closes):
    if len(closes) < 13:
        return None
    def ret(n):
        return closes[-1] / closes[-1 - n] - 1.0
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(len(closes) - 12, len(closes))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    vol = var ** 0.5
    mom = 0.5 * ret(6) + 0.5 * ret(12)
    return mom - 0.5 * vol


def on_batch(state, batch):
    for bar in batch.get("bars", []):
        HISTORY.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    seq = state.seq
    scores = {}
    for sym, closes in HISTORY.items():
        s = score(closes)
        if s is not None:
            scores[sym] = s
    if not scores:
        return []
    ranked = sorted(scores, key=lambda s: scores[s], reverse=True)
    positive = [s for s in ranked if scores[s] > 0]
    targets = {}
    if positive:
        for sym in positive[:3]:
            targets[sym] = 0.20
    else:
        targets[ranked[0]] = 0.15

    orders = []
    # Early exits: negative score or stop-loss, checked every bar.
    for sym, held in list(state.positions.items()):
        if held.qty <= 0:
            continue
        value = state.value(sym, held.qty)
        stop = held.cost > 0 and value < 0.96 * held.cost
        if stop or (sym not in targets and scores.get(sym, 0) <= 0):
            orders.append({"side": "sell", "symbol": sym, "qty": held.qty,
                           "max_slippage_bps": 200})
            TRADES[0] += 1
    if orders:
        return orders
    if seq - LAST_REBALANCE[0] < 6 and state.positions:
        return []
    LAST_REBALANCE[0] = seq
    # Sell holdings not in targets.
    for sym, held in list(state.positions.items()):
        if sym not in targets and held.qty > 0:
            orders.append({"side": "sell", "symbol": sym, "qty": held.qty,
                           "max_slippage_bps": 200})
            TRADES[0] += 1
    if orders:
        return orders
    # Buy up to target weights with available cash.
    cash = state.cash
    for sym, weight in targets.items():
        want = int(state.equity * weight)
        held = state.positions.get(sym)
        have = state.value(sym, held.qty) if held else 0
        room = state.weight_room(sym)
        amount = min(want - have, cash, room)
        if amount >= 1_000_000:  # min notional 1 USDC in quote units
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": amount,
                           "max_slippage_bps": 200})
            cash -= amount
            TRADES[0] += 1
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
