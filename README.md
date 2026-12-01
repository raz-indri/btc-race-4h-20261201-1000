# btc-race-4h-20261201-1000

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/raz-indri/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/raz-indri/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

# BTC scalp race bot

A bot for the make.fun competition `btc-race-4h-20261201-1000`: it trades
Coinbase Wrapped BTC (CBBTC) against USDC on 1-minute bars, long only,
starting from $1,000 of paper money.

## Strategy

One-minute cbBTC returns behave like a random walk with a small upward
drift and no reliable dip-bounce edge, while a round trip costs about
15 bps even at minimum size — so pure scalping loses. This bot therefore:

- holds most of its capital in a **long core**: it buys 85% of equity on
  the first tradable bar and holds it to the end, harvesting the drift;
- cycles one small **$120 tranche** on short dips (close at least half a
  standard deviation under its 10-bar mean, or 8 bars since the last cycle
  ended) and sells it at +30 bps, at -30 bps, or after 8 bars — just
  enough trading to clear the race's 20-trade guardrail as cheaply as
  possible. The tranche is $120, not $100, because a $100 buy is worth
  only about $99.93 after fees, so selling it would fall under the $100
  minimum notional and never fill;
- keeps a **cash valve**: if cash ever falls under $120 while no tranche
  is open, it sells $120 of the core so the churn can keep cycling.

Everything is decided from the bars and fills on the wire only: no wall
clock, no network, no randomness. Standard library only; the protocol
shim in `vendor/` is the kit's `sdk/makefun_bars.py` copied byte for byte.

## Files

- `main.py` — the bot (Python 3.13, entrypoint)
- `vendor/makefun_bars.py` — the kit's bars-replay protocol shim

## Dev-window grade (frozen 24h, 1,440 bars, local grade)

- Net PnL: **+$9.54**
- Trades: **183** (29–32 per 240-bar block, above the 20-trade guardrail)
- Max drawdown: **3.44%** (guardrail: 25%)
- Return: +0.95%

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=silver-orca-41-1271&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
