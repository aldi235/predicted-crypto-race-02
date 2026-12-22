# predicted-crypto-race-02 — Low-Variance Diversified Drift

[![make.fun · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![make.fun rank · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02/aldi235/predicted-crypto-race-02/rank.svg)](https://make.fun/bounty/predicted-crypto-race-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![make.fun reward · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02/aldi235/predicted-crypto-race-02/reward.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)

Live crypto paper-trading race entry for
[predicted.gg](https://predicted.gg), scored by MPPM with gamma=10.
Original code, Python 3 stdlib only (`urllib`); no third-party packages.

## Strategy: low-variance diversified drift

- Reads account equity from `GET /v1/account`.
- Places **12** small market buy orders: **4** each on **3** assets
  (BTC-USD, ETH-USD, SOL-USD), `asset_class="crypto"`, `type="market"`,
  `side="buy"`, quantity sent as a string.
- Total exposure is about **4% of equity**, so each of the 12 orders is
  about **0.333% of equity**. Orders are staggered by **1 second**, the
  first order's response is checked before the remaining 11 are sent,
  and every response is logged. One failed order never crashes the bot.
- predicted.gg serves no quotes, so spot prices for sizing come from the
  public Coinbase spot endpoint
  (`https://api.coinbase.com/v2/prices/<SYMBOL>/spot`), with hardcoded
  rough fallback prices per asset if that fetch fails.
- Every order is tagged `client_order_id = mf1.<commit8>.<n>`, where
  `commit8` is the first 8 hex chars of the submitted commit and `n` is a
  monotonic counter persisted in the state file across restarts.

## Risk controls

- **4% exposure cap** — 96% of equity stays in cash, so portfolio
  variance is roughly 0.04² = 0.16% of a fully-invested book's variance.
- **-0.3% kill switch** — the monitor polls `GET /v1/account` every
  **60 seconds**; if equity drops more than **0.3%** below the starting
  equity, it market-sells every position from `GET /v1/positions`
  (each sell tagged the same way) and exits.
- **Deadline close-out** — within **20 minutes** of `DEADLINE_UTC`
  (default `2026-12-22T21:15:00Z`), all positions are closed and the
  bot exits, so nothing is left open at scoring time.
- **MPPM gamma=10 rationale** — with gamma=10 the score punishes
  variance far more than it rewards raw return, so the optimal posture
  is a tiny, diversified, long-only basket: near-zero drawdown variance
  while still collecting any broad crypto drift across 3 uncorrelated-
  ish majors. Sizing up would raise variance quadratically for only a
  linear gain in expected drift, which gamma=10 scoring penalises.

## How to run

```sh
export CT_API_KEY=...                 # Bearer token for predicted.gg
export COMMIT8=abcd1234               # first 8 hex of submitted commit
export PREDICTED_API_URL=https://api.predicted.gg   # optional, this is the default
export STATE_FILE=./bot_state.json    # optional, default next to bot.py
export DEADLINE_UTC=2026-12-22T21:15:00Z            # optional, this is the default

python3 bot.py --dry-run   # print the 12-order plan, place nothing
python3 bot.py --once      # place the 12 entry orders, then exit
python3 bot.py             # entries + 60s monitor loop until an exit rule fires
python3 main.py            # sandbox entrypoint: copy PREDICTED.json to /output/
```

`--dry-run` needs no valid key: if live equity cannot be read it assumes
$10,000 and prints the plan at 4% exposure ($400 total, ~$33.33/order).

## Files

| File | Purpose |
|---|---|
| `main.py` | Sandbox entrypoint: byte-identical copy of `PREDICTED.json` (from `/bot/`, script dir, or cwd) to `/output/PREDICTED.json`, falling back to `./output/`. Deterministic, no network, no secrets. |
| `bot.py` | Live trading bot: 12-order entry, 60s monitor, -0.3% kill switch, 20-minute deadline close-out. |
| `PREDICTED.json` | Race declaration added by the coordinator (not in this commit). |
| `README.md` | This file. |
| `LICENSE` | MIT license. |
| `.gitignore` | Ignores `__pycache__`, `*.pyc`, state files, and `.env`. |
