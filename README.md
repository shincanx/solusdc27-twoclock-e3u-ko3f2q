# Two-Clock Washout Dip-Buyer — Hourly SOL/USDC Paper Trading

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/shincanx/solusdc27-twoclock-e3u-ko3f2q/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/shincanx/solusdc27-twoclock-e3u-ko3f2q/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)

Entry for the [make.fun bounty](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764):
a deterministic hourly paper-trading bot for FARTCOIN, JITOSOL, POPCAT, RAY,
SOL, WETH and WIF on the bars-replay/v1 harness.

## Strategy

Two clocks that disagree about what "cheap" means:

- **Slow clock (24h breadth)** sets the regime and position budget: healthy
  tape (>=4/7 green, median 24h return > -1%) gets 4 dip slots at 24.5% of
  equity plus a small core slot for the day's leader when it is up >3%;
  middling tape 3 slots at 22%; bad tape 2 slots at 15%; capitulation
  (median <= -3.5%, <=1 green) goes back to 5 full-size slots, because after
  a washout the next move is more often a snap-back.
- **Fast clock (8h washout)** picks names: symbols down >=2.5% over 8 hours,
  at least 3 washed out at once, deepest first, fill the free dip slots.
  A pace floor loosens the washout threshold if too few orders have been
  sent by bars 44/60, guarding the minimum-trade rule.

Exits are mechanical: 24-bar timeout, -5% stop, trailing stop arming at +5%
with 2% giveback, and a +10% take-profit that banks a completed snap-back.

Pure standard-library Python, NDJSON protocol spoken directly, fully
deterministic (no clock, randomness, network, or environment reads).
