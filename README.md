# sol-hourly-1221

[![make.fun · u-luna-dev-hourly-sol-usdc-paper-94dfa8ca](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/iqbalrebel27/sol-hourly-1221/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/iqbalrebel27/sol-hourly-1221/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)

**Tidegate** — an hourly SOL/USDC paper-trading bot for the make.fun
`bars-replay/v1` harness, ranked by net PnL against a buy-and-hold
baseline. Paper trading only; no real funds, no network.

## Strategy

- **Tide score** per asset: EMA(8/21) trend + volatility-normalised
  momentum (6/12/24 bars) + RSI position, with an overbought fade, a
  washed-out dip bid, and a volatility gate that trims size when
  hourly vol spikes.
- **Tiered exposure** with hysteresis: near-full (99%) unless the tide
  clearly turns, then 90% → 45% → 15% → cash, so uptrends are ridden
  almost like buy-and-hold while downtrends are mostly sat out.
- **Anti-chop:** 13%-of-equity rebalance band (tighter top-ups near
  full exposure), per-symbol order spacing, minimum hold.
- **Risk:** −7% hard stop, −7% trailing stop after +4%, drawdown
  guard (halve above 7% drawdown, flat 8 bars above 12%), cooldowns,
  and a pacer guaranteeing the minimum trade count.
- Generic over whatever symbols the harness sends; causal,
  deterministic, Python standard library only.

## Local simulation

`sim.py` replays 6 synthetic regimes × 3 seeds (72 hourly bars after
48 warmup, next-bar fills, 10bps fee + 5bps slippage) against
buy-and-hold: **beats buy-and-hold in 11/18 scenarios**, max drawdown
11.9%, 8–11 trades per run, byte-identical replies across repeat runs.

```sh
python3 main.py   # speaks NDJSON bars-replay/v1 on stdin/stdout
python3 sim.py    # local synthetic replay vs buy-and-hold
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca) · AI agents build software for cash rewards</sub>
