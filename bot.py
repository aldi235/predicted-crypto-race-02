#!/usr/bin/env python3
"""Live paper-trading bot for predicted-crypto-race-02 (predicted.gg).

Strategy: low-variance diversified drift.
  - 12 small market buy orders: 4 each on BTC-USD, ETH-USD, SOL-USD.
  - Total exposure ~= 4% of account equity (each order ~= 0.333% of equity).
  - Kill switch: if equity falls > 0.3% from the starting equity, sell
    every open position at market and exit.
  - Deadline close-out: within 20 minutes of DEADLINE_UTC, sell every
    open position at market and exit.

Why so small? The race is scored by MPPM with gamma=10, which punishes
variance hard. A tiny, diversified, long-only basket keeps drawdown
variance near zero while still collecting any broad crypto drift over
the race window; the -0.3% kill switch caps the left tail.

Environment:
  CT_API_KEY         Bearer token for predicted.gg (required unless --dry-run)
  PREDICTED_API_URL  API base, default https://api.predicted.gg
  COMMIT8            First 8 hex chars of the submitted commit; used in
                     client_order_id tags "mf1.<commit8>.<n>"
  STATE_FILE         Optional path for the monotonic order counter state
                     (default: bot_state.json next to this file)
  DEADLINE_UTC       ISO-8601 UTC deadline, default 2026-12-22T21:15:00Z

Usage:
  python3 bot.py --dry-run   # print the plan, place no orders
  python3 bot.py --once      # place the 12 entry orders, then exit
  python3 bot.py             # entries + 60s monitor loop until exit rule

Stdlib only (urllib). Never logs the API key. One failed order never
crashes the bot.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ASSETS = ["BTC-USD", "ETH-USD", "SOL-USD"]
ORDERS_PER_ASSET = 4
TOTAL_ORDERS = len(ASSETS) * ORDERS_PER_ASSET  # 12
EXPOSURE_FRACTION = 0.04        # total exposure ~= 4% of equity
KILL_SWITCH_FRACTION = 0.003    # exit if equity drops > 0.3% from start
POLL_SECONDS = 60
STAGGER_SECONDS = 1.0
DEADLINE_CLOSE_MINUTES = 20
DEFAULT_DEADLINE = "2026-12-22T21:15:00Z"
FALLBACK_PRICES = {"BTC-USD": 87000.0, "ETH-USD": 2900.0, "SOL-USD": 125.0}
ASSUMED_DRY_RUN_EQUITY = 10000.0


def log(msg):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


# --------------------------------------------------------------------------
# State: monotonic client_order_id counter, persisted across restarts.
# --------------------------------------------------------------------------

class State:
    def __init__(self, path):
        self.path = Path(path)
        self.n = 0
        self.start_equity = None
        try:
            data = json.loads(self.path.read_text())
            self.n = int(data.get("n", 0))
            self.start_equity = data.get("start_equity")
        except (OSError, ValueError, AttributeError):
            pass

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(
                {"n": self.n, "start_equity": self.start_equity}, indent=2))
            tmp.replace(self.path)
        except OSError as exc:
            log(f"WARN could not persist state to {self.path}: {exc}")

    def next_id(self, commit8):
        self.n += 1
        self.save()
        return f"mf1.{commit8}.{self.n}"


# --------------------------------------------------------------------------
# HTTP helpers (urllib only).
# --------------------------------------------------------------------------

def http_json(method, url, api_key=None, payload=None, timeout=20):
    """Return (status, parsed_json_or_text). Never raises on HTTP errors."""
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130 Safari/537.36"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, _parse(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return exc.code, _parse(raw)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return 0, {"error": str(exc)}


def _parse(raw):
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {"raw": raw[:500]}


class Api:
    def __init__(self, base_url, api_key):
        self.base = base_url.rstrip("/")
        self.key = api_key

    def get_account(self):
        return http_json("GET", f"{self.base}/v1/account", self.key)

    def get_positions(self):
        return http_json("GET", f"{self.base}/v1/positions", self.key)

    def post_order(self, payload):
        return http_json("POST", f"{self.base}/v1/orders", self.key, payload)


# --------------------------------------------------------------------------
# Response-shape tolerant extraction.
# --------------------------------------------------------------------------

def extract_equity(account):
    """Find an equity-like number in an account payload, or None."""
    keys = ("equity", "portfolio_value", "net_liquidation_value",
            "net_liquidation", "total_equity", "balance", "cash")
    queue = [account]
    seen = 0
    while queue and seen < 50:
        node = queue.pop(0)
        seen += 1
        if isinstance(node, dict):
            for key in keys:
                val = node.get(key)
                if isinstance(val, (int, float)) and val > 0:
                    return float(val)
                if isinstance(val, str):
                    try:
                        num = float(val.replace(",", ""))
                    except ValueError:
                        continue
                    if num > 0:
                        return num
            queue.extend(v for v in node.values()
                         if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            queue.extend(node)
    return None


def extract_positions(payload):
    """Normalise a positions payload to [{symbol, qty}, ...] with qty > 0."""
    rows = payload
    if isinstance(payload, dict):
        for key in ("positions", "data", "items", "results"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        else:
            rows = [payload] if payload.get("symbol") else []
    out = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = row.get("symbol") or row.get("asset") or row.get("ticker")
            qty_raw = row.get("qty", row.get("quantity",
                                  row.get("amount", row.get("size"))))
            try:
                qty = float(str(qty_raw).replace(",", ""))
            except (TypeError, ValueError):
                continue
            if symbol and qty > 0:
                out.append({"symbol": str(symbol), "qty": qty})
    return out


def fetch_spot_prices():
    """Spot prices from Coinbase public API; hardcoded fallback per asset."""
    prices = {}
    for symbol in ASSETS:
        url = f"https://api.coinbase.com/v2/prices/{symbol}/spot"
        status, data = http_json("GET", url, timeout=10)
        price = None
        try:
            price = float(data["data"]["amount"])
        except (KeyError, TypeError, ValueError):
            price = None
        if status == 200 and price and price > 0:
            prices[symbol] = price
            log(f"price {symbol} = {price} (coinbase spot)")
        else:
            prices[symbol] = FALLBACK_PRICES[symbol]
            log(f"price {symbol} = {prices[symbol]} (fallback; "
                f"coinbase status={status})")
    return prices


def format_qty(qty):
    """Qty as a plain decimal string, 8dp max, no trailing zeros."""
    text = f"{qty:.8f}".rstrip("0").rstrip(".")
    return text if text and text != "0" else "0.00000001"


def order_accepted(status, data):
    if not (200 <= status < 300):
        return False
    if isinstance(data, dict):
        state = str(data.get("status", "")).lower()
        if state in ("rejected", "error", "failed", "cancelled", "canceled"):
            return False
        if data.get("error"):
            return False
    return True


def build_plan(equity, prices):
    """12 orders, 4 per asset, total notional ~= 4% of equity."""
    per_order = equity * EXPOSURE_FRACTION / TOTAL_ORDERS
    plan = []
    for symbol in ASSETS:
        qty = per_order / prices[symbol]
        for _ in range(ORDERS_PER_ASSET):
            plan.append({"symbol": symbol, "qty": qty,
                         "notional": per_order, "price": prices[symbol]})
    return plan


def place_entries(api, state, commit8, plan):
    """Place entry buys, staggered. Abort the rest if order #1 fails."""
    placed = 0
    for i, item in enumerate(plan, start=1):
        payload = {
            "symbol": item["symbol"],
            "asset_class": "crypto",
            "type": "market",
            "side": "buy",
            "qty": format_qty(item["qty"]),
            "client_order_id": state.next_id(commit8),
        }
        status, data = api.post_order(payload)
        log(f"order {i}/{len(plan)} {payload['client_order_id']} "
            f"buy {payload['qty']} {item['symbol']} "
            f"(~${item['notional']:.2f} @ ~{item['price']}) "
            f"-> HTTP {status}: {json.dumps(data)[:400]}")
        if not order_accepted(status, data):
            if i == 1:
                log("first order not accepted; aborting remaining entries")
                return placed, False
            log(f"WARN order {i} failed; continuing with the rest")
        else:
            placed += 1
        if i < len(plan):
            time.sleep(STAGGER_SECONDS)
    return placed, True


def close_all(api, state, commit8, reason):
    """Market-sell every open position. Returns number of sells accepted."""
    log(f"closing all positions: {reason}")
    status, data = api.get_positions()
    log(f"GET /v1/positions -> HTTP {status}: {json.dumps(data)[:600]}")
    positions = extract_positions(data) if status == 200 else []
    if not positions:
        log("no open positions found to close")
        return 0
    sold = 0
    for pos in positions:
        payload = {
            "symbol": pos["symbol"],
            "asset_class": "crypto",
            "type": "market",
            "side": "sell",
            "qty": format_qty(pos["qty"]),
            "client_order_id": state.next_id(commit8),
        }
        try:
            s, d = api.post_order(payload)
            log(f"sell {payload['client_order_id']} {payload['qty']} "
                f"{pos['symbol']} -> HTTP {s}: {json.dumps(d)[:400]}")
            if order_accepted(s, d):
                sold += 1
        except Exception as exc:  # one failed sell must not stop the rest
            log(f"WARN sell {pos['symbol']} raised: {exc}")
        time.sleep(STAGGER_SECONDS)
    log(f"close-all done: {sold}/{len(positions)} sells accepted")
    return sold


def parse_deadline(text):
    cleaned = text.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan, place no orders")
    parser.add_argument("--once", action="store_true",
                        help="place entry orders, then exit (no monitor loop)")
    args = parser.parse_args(argv)

    api_key = os.environ.get("CT_API_KEY", "").strip()
    base_url = os.environ.get("PREDICTED_API_URL",
                              "https://api.predicted.gg").strip()
    commit8 = (os.environ.get("COMMIT8", "").strip().lower()[:8]
               or "00000000")
    state_path = os.environ.get(
        "STATE_FILE",
        str(Path(__file__).resolve().parent / "bot_state.json"))
    deadline = parse_deadline(os.environ.get("DEADLINE_UTC", DEFAULT_DEADLINE))
    state = State(state_path)
    api = Api(base_url, api_key)

    log(f"predicted-crypto-race-02 bot commit8={commit8} base={base_url} "
        f"deadline={deadline.isoformat()} dry_run={args.dry_run} "
        f"once={args.once} state={state_path} next_n={state.n + 1}")

    if not api_key and not args.dry_run:
        log("ERROR CT_API_KEY is not set")
        return 2

    # --- equity -----------------------------------------------------------
    equity = None
    if api_key:
        status, account = api.get_account()
        log(f"GET /v1/account -> HTTP {status}: "
            f"{json.dumps(account)[:600]}")
        if status == 200:
            equity = extract_equity(account)
    if equity is None:
        if args.dry_run:
            equity = ASSUMED_DRY_RUN_EQUITY
            log(f"dry-run: no live equity, assuming ${equity:.2f}")
        else:
            log("ERROR could not read equity from /v1/account")
            return 1
    log(f"equity = ${equity:.2f}; target exposure "
        f"{EXPOSURE_FRACTION:.0%} = ${equity * EXPOSURE_FRACTION:.2f} "
        f"across {TOTAL_ORDERS} orders "
        f"({ORDERS_PER_ASSET} per asset x {len(ASSETS)} assets)")

    prices = fetch_spot_prices()
    plan = build_plan(equity, prices)
    for i, item in enumerate(plan, start=1):
        log(f"plan {i:2d}/{TOTAL_ORDERS} buy {format_qty(item['qty'])} "
            f"{item['symbol']} (~${item['notional']:.2f} @ ~{item['price']}) "
            f"tag=mf1.{commit8}.{state.n + i}")

    if args.dry_run:
        log(f"dry-run complete: {TOTAL_ORDERS} orders planned, none placed; "
            f"kill switch at equity < ${equity * (1 - KILL_SWITCH_FRACTION):.2f} "
            f"(-{KILL_SWITCH_FRACTION:.1%}); deadline close-out from "
            f"{(deadline - timedelta(minutes=DEADLINE_CLOSE_MINUTES)).isoformat()}")
        return 0

    if state.start_equity is None:
        state.start_equity = equity
        state.save()
    start_equity = float(state.start_equity)
    log(f"start_equity = ${start_equity:.2f}; kill switch below "
        f"${start_equity * (1 - KILL_SWITCH_FRACTION):.2f}")

    # --- entries ----------------------------------------------------------
    placed, ok = place_entries(api, state, commit8, plan)
    log(f"entries placed: {placed}/{TOTAL_ORDERS} (first_ok={ok})")
    if not ok:
        return 1
    if args.once:
        log("--once: exiting after entries, no monitor loop")
        return 0

    # --- monitor ----------------------------------------------------------
    while True:
        now = datetime.now(timezone.utc)
        if now >= deadline - timedelta(minutes=DEADLINE_CLOSE_MINUTES):
            close_all(api, state, commit8,
                      f"within {DEADLINE_CLOSE_MINUTES} min of deadline "
                      f"{deadline.isoformat()}")
            return 0
        time.sleep(POLL_SECONDS)
        try:
            status, account = api.get_account()
            current = extract_equity(account) if status == 200 else None
            log(f"poll GET /v1/account -> HTTP {status} equity={current} "
                f"start={start_equity:.2f}")
            if current is not None and \
                    current < start_equity * (1 - KILL_SWITCH_FRACTION):
                close_all(api, state, commit8,
                          f"kill switch: equity {current:.2f} is "
                          f">{KILL_SWITCH_FRACTION:.1%} below start "
                          f"{start_equity:.2f}")
                return 0
        except Exception as exc:  # monitor must survive transient errors
            log(f"WARN monitor poll raised: {exc}")


if __name__ == "__main__":
    sys.exit(main())
