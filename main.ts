// Solana hourly momentum rotation bot (paper replay only).
// Rank 7 symbols by blended 6h/12h momentum penalised by volatility;
// hold top 3 positive scorers at ~20% each, rebalance every 6 bars,
// exit on negative score or 4% stop; mostly cash in a downtrend.
// Deterministic: no clock, no randomness, no network.
import { runBars } from './vendor/makefun-bars.ts';

const history = new Map<string, number[]>();
let lastRebalance = -100;

function score(closes: number[]): number | null {
  if (closes.length < 13) return null;
  const ret = (n: number) => closes[closes.length - 1] / closes[closes.length - 1 - n] - 1;
  const rets: number[] = [];
  for (let i = closes.length - 12; i < closes.length; i++) rets.push(closes[i] / closes[i - 1] - 1);
  const mean = rets.reduce((a, b) => a + b, 0) / rets.length;
  const vol = Math.sqrt(rets.reduce((a, r) => a + (r - mean) ** 2, 0) / rets.length);
  return 0.5 * ret(6) + 0.5 * ret(12) - 0.5 * vol;
}

await runBars({
  onBatch(state, batch) {
    for (const bar of batch.bars) {
      const arr = history.get(bar.symbol) ?? [];
      arr.push(Number(bar.c));
      history.set(bar.symbol, arr);
    }
    if (state.warmingUp) return [];
    const scores = new Map<string, number>();
    for (const [sym, closes] of history) {
      const s = score(closes);
      if (s !== null) scores.set(sym, s);
    }
    if (scores.size === 0) return [];
    const ranked = [...scores.keys()].sort((a, b) => (scores.get(b) ?? 0) - (scores.get(a) ?? 0));
    const positive = ranked.filter((s) => (scores.get(s) ?? 0) > 0);
    const targets = new Map<string, number>();
    if (positive.length > 0) {
      for (const sym of positive.slice(0, 3)) targets.set(sym, 0.20);
    } else {
      targets.set(ranked[0], 0.15);
    }
    const orders: any[] = [];
    for (const [sym, held] of state.positions) {
      if (held.qty <= 0n) continue;
      const value = state.value(sym, held.qty);
      const stop = held.cost > 0n && value * 100n < held.cost * 96n;
      if (stop || (!targets.has(sym) && (scores.get(sym) ?? 0) <= 0)) {
        orders.push({ side: 'sell', symbol: sym, qty: held.qty, max_slippage_bps: 200 });
      }
    }
    if (orders.length > 0) return orders;
    if (state.seq - lastRebalance < 6 && state.positions.size > 0) return [];
    lastRebalance = state.seq;
    for (const [sym, held] of state.positions) {
      if (!targets.has(sym) && held.qty > 0n) {
        orders.push({ side: 'sell', symbol: sym, qty: held.qty, max_slippage_bps: 200 });
      }
    }
    if (orders.length > 0) return orders;
    let cash = state.cash;
    for (const [sym, weight] of targets) {
      const want = BigInt(Math.floor(Number(state.equity) * weight));
      const held = state.positions.get(sym);
      const have = held ? state.value(sym, held.qty) : 0n;
      const room = state.weightRoom(sym);
      let amount = want - have;
      if (amount > cash) amount = cash;
      if (amount > room) amount = room;
      if (amount >= 1_000_000n) {
        orders.push({ side: 'buy', symbol: sym, notional_quote_units: amount, max_slippage_bps: 200 });
        cash -= amount;
      }
    }
    return orders;
  },
});
