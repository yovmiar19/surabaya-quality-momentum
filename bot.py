"""Surabaya Quality Momentum — live paper bot for predicted-stocks-race-01.

One NYSE session decides this race, and the score is annualized
MPPM(gamma=10): steady small gains beat lottery variance, and a ruin
split scores -100. So the bot runs a diversified, vol-targeted long
basket instead of a concentrated bet:

* Universe: 12 liquid US names/ETFs (SPY, QQQ + mega-cap quality).
* Signal: 5-day momentum blended with today's intraday trend, from
  Yahoo 5-minute closes (predicted.gg serves no quotes).
* Selection: long the top 10 by signal, equal weight — at least 10
  window fills on entry alone, more on trims and the final flatten.
* Sizing: gross exposure targets ~1.6% daily portfolio vol (the
  gamma=10 variance penalty is (gamma/2)*sigma^2, so vol is budgeted,
  not maximized), clamped to [0.70x, 1.75x] equity —
  diversified across 10 names, so single-name blowups cannot ruin the split.
* Risk: halve exposure if equity draws down 0.8% from its session
  peak, flatten at 1.4%; trim half to lock gains past +0.9% (MPPM is
  concave — banking a good day beats gambling it).
* Clock: trades only inside the regular NYSE session
  (14:30–21:00 UTC in winter), rebalances every 20 minutes when a
  position drifts >25% from target, and flattens everything by
  20:50 UTC so the close marks cash, not overnight gap risk.
* Every race order is tagged client_order_id mf1.<commit8>.<n> with a
  counter persisted across restarts (state file outside the repo).

Env (never commit): CT_API_KEY, RACE_COMMIT8. Optional:
PREDICTED_API_URL, BOT_STATE_PATH, DRY_RUN=1 (log orders, send none).
Paper only — no real money moves on predicted.gg.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UNIVERSE = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN",
            "GOOGL", "META", "AVGO", "JPM", "LLY", "XOM"]
TOP_N = 10
TARGET_DAILY_VOL = 0.016
MIN_EXPOSURE, MAX_EXPOSURE = 0.70, 1.75
REBALANCE_SEC = 20 * 60
SESSION_OPEN_UTC = (14, 30)    # 09:30 ET (EST)
FLATTEN_UTC = (20, 50)         # 15:50 ET — flat before the close
SESSION_END_UTC = (21, 5)
DD_HALVE, DD_FLAT = 0.008, 0.014
LOCK_GAIN = 0.009


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, key: str | None = None, payload: dict | None = None,
              timeout: int = 30) -> dict:
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 surabaya-quality-momentum"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    # Venue connections drop occasionally; order POSTs are idempotent per
    # client_order_id, so retrying the identical request is safe.
    last_exc: Exception | None = None
    for attempt in range(4):
        req = urllib.request.Request(url, data=data,
                                     method="POST" if payload is not None else "GET",
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError:
            raise
        except Exception as exc:
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"request failed after retries: {last_exc!r}")


def yahoo_closes(symbol: str) -> list[float]:
    """5-minute closes over the last 5 sessions, oldest first."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?interval=5m&range=5d&includePrePost=false")
    doc = http_json(url, timeout=20)
    result = doc["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    return [float(c) for c in closes if c]


def momentum_signal(closes: list[float]) -> float:
    """Blend 5-day drift with today's trend; ~78 bars per session."""
    if len(closes) < 90:
        return 0.0
    last = closes[-1]
    five_day = last / closes[0] - 1.0
    today_open = closes[-78] if len(closes) >= 78 else closes[0]
    intraday = last / today_open - 1.0
    recent = last / closes[-13] - 1.0 if len(closes) >= 13 else 0.0  # last hour
    return 0.45 * five_day + 0.35 * intraday + 0.20 * recent


def daily_vol(closes: list[float]) -> float:
    """Realized vol of 5m log returns, scaled to a 78-bar day."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 30:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var * 78)


def gross_exposure(basket_vol: float, equity: float, peak: float,
                   start_equity: float) -> float:
    """Vol-targeted exposure with drawdown brake and gain lock."""
    if basket_vol <= 0:
        exposure = MIN_EXPOSURE
    else:
        exposure = TARGET_DAILY_VOL / basket_vol
    exposure = max(MIN_EXPOSURE, min(MAX_EXPOSURE, exposure))
    drawdown = 1.0 - equity / peak if peak > 0 else 0.0
    if drawdown >= DD_FLAT:
        return 0.0
    if drawdown >= DD_HALVE:
        exposure *= 0.5
    if start_equity > 0 and equity / start_equity - 1.0 >= LOCK_GAIN:
        exposure *= 0.5
    return exposure


class Bot:
    def __init__(self) -> None:
        self.key = os.environ["CT_API_KEY"]
        self.commit8 = os.environ["RACE_COMMIT8"].lower()
        assert len(self.commit8) == 8 and all(c in "0123456789abcdef" for c in self.commit8)
        self.dry_run = os.environ.get("DRY_RUN") == "1"
        self.state_path = Path(os.environ.get(
            "BOT_STATE_PATH",
            str(Path(__file__).resolve().parent.parent / "bot-state.json")))
        self.state = {"seq": 0, "peak_equity": 0.0, "start_equity": 0.0}
        if self.state_path.exists():
            self.state.update(json.loads(self.state_path.read_text()))

    def save_state(self) -> None:
        self.state_path.write_text(json.dumps(self.state))

    def account(self) -> dict:
        return http_json(BASE + "/v1/account", key=self.key)

    def positions(self) -> dict[str, dict]:
        doc = http_json(BASE + "/v1/positions", key=self.key)
        return {str(p["symbol"]): p for p in doc.get("items", [])}

    def order(self, symbol: str, side: str, notional: float | None = None,
              qty: str | None = None) -> bool:
        self.state["seq"] += 1
        self.save_state()
        client_id = f"mf1.{self.commit8}.{self.state['seq']}"
        payload: dict = {
            "client_order_id": client_id,
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if qty is not None:
            payload["qty"] = qty
        else:
            payload["notional"] = f"{notional:.2f}"
        if self.dry_run:
            log(f"DRY {side} {symbol} {payload.get('notional') or qty} id={client_id}")
            return True
        try:
            accepted = http_json(BASE + "/v1/orders", key=self.key, payload=payload)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            log(f"order rejected {side} {symbol} id={client_id}: HTTP {exc.code} {body}")
            return False
        order = accepted.get("order", {})
        log(f"{side} {symbol} {payload.get('notional') or qty} id={client_id} "
            f"status={order.get('status')} filled_qty={order.get('filled_qty')}")
        return True

    def flatten(self, positions: dict[str, dict]) -> None:
        for symbol, pos in sorted(positions.items()):
            qty = str(pos.get("qty") or "0")
            if float(qty) > 0:
                self.order(symbol, "sell", qty=qty)
            elif float(qty) < 0:
                self.order(symbol, "buy", qty=str(abs(float(qty))))

    def rebalance(self) -> None:
        acct = self.account()
        equity = float(acct.get("equity") or acct.get("cash") or 0)
        if equity <= 0:
            log(f"equity unavailable: {json.dumps(acct)[:200]}")
            return
        if not self.state["start_equity"]:
            self.state["start_equity"] = equity
        self.state["peak_equity"] = max(self.state["peak_equity"], equity)
        self.save_state()

        signals, vols = {}, {}
        for symbol in UNIVERSE:
            try:
                closes = yahoo_closes(symbol)
            except Exception as exc:  # feed hiccup: skip name this round
                log(f"price feed {symbol}: {exc!r:.120}")
                continue
            signals[symbol] = momentum_signal(closes)
            vols[symbol] = daily_vol(closes)
        if len(signals) < TOP_N:
            log(f"only {len(signals)} signals; holding")
            return
        ranked = sorted(signals, key=lambda s: signals[s], reverse=True)
        picks = ranked[:TOP_N]
        basket_vol = sum(vols[s] for s in picks) / len(picks) * 0.72  # diversification
        exposure = gross_exposure(basket_vol, equity, self.state["peak_equity"],
                                  self.state["start_equity"])
        log(f"equity={equity:.2f} basket_vol={basket_vol:.4f} exposure={exposure:.2f} "
            f"picks={','.join(picks)}")
        positions = self.positions()
        if exposure <= 0:
            log("drawdown brake: flattening")
            self.flatten(positions)
            return
        target_each = equity * exposure / len(picks)
        # Exit names that fell out of the basket.
        for symbol, pos in sorted(positions.items()):
            if symbol not in picks and float(pos.get("qty") or 0) != 0:
                qty = str(pos["qty"])
                side = "sell" if float(qty) > 0 else "buy"
                self.order(symbol, side, qty=str(abs(float(qty))))
        for symbol in picks:
            pos = positions.get(symbol, {})
            held_qty = float(pos.get("qty") or 0)
            mark = float(pos.get("mark_price") or 0)
            held_value = held_qty * mark if mark else 0.0
            delta = target_each - held_value
            if held_value and abs(delta) < 0.25 * target_each:
                continue  # inside drift band; save the churn
            if delta > 50:
                self.order(symbol, "buy", notional=delta)
            elif delta < -50 and held_qty > 0 and mark:
                sell_qty = min(held_qty, abs(delta) / mark)
                self.order(symbol, "sell", qty=f"{sell_qty:.6f}")

    def run(self) -> int:
        log(f"bot up commit8={self.commit8} dry_run={self.dry_run} seq={self.state['seq']}")
        flattened = False
        while True:
            now = datetime.now(timezone.utc)
            hm = (now.hour, now.minute)
            if hm >= SESSION_END_UTC:
                log("session over; exiting")
                return 0
            if hm >= FLATTEN_UTC:
                if not flattened:
                    log("flatten window: closing all positions")
                    self.flatten(self.positions())
                    flattened = True
                time.sleep(60)
                continue
            if hm < SESSION_OPEN_UTC:
                wait = ((SESSION_OPEN_UTC[0] - now.hour) * 60
                        + SESSION_OPEN_UTC[1] - now.minute)
                log(f"pre-session; waiting ~{wait} min for NYSE open")
                time.sleep(min(300, max(30, wait * 60)))
                continue
            try:
                self.rebalance()
            except Exception as exc:
                log(f"rebalance error: {exc!r:.300}")
            time.sleep(REBALANCE_SEC)


if __name__ == "__main__":
    sys.exit(Bot().run())
