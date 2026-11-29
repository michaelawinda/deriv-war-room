#!/usr/bin/env python3
"""
Deriv War Room Bot v3 – Volatility 50 Rise/Fall (5-minute)
----------------------------------------------------------
• Only R_50
• Strict 5-minute CALL / PUT
• Max stake $0.35
• Stake scales up only after wins (never after losses)
• No revenge trading
• 5m candle must align with 15m + 2h
• Active (not ultra-cautious) but still protected
• Learns from closed trades and adapts min_score
• Telegram alerts + growth milestones
• Uses modern api.derivws.com PAT + OTP flow
"""

import asyncio
import datetime
import json
import os
import traceback
from typing import Optional, Dict, Any, Tuple
from datetime import timezone

import aiohttp
import numpy as np
import pandas as pd

# ====================== SECRETS ======================
DERIV_APP_ID = os.environ.get("DERIV_APP_ID", "")
DERIV_TOKEN = os.environ.get("DERIV_DEMO_TOKEN") or os.environ.get("DERIV_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# ====================== CONFIG ======================
SYMBOL = "R_50"                    # Volatility Index 50 only
DURATION = 5
DURATION_UNIT = "m"

BASE_STAKE = 0.20                  # starting stake
MAX_STAKE = 0.35                   # hard ceiling
MIN_STAKE = 0.10

MAX_CONSECUTIVE_LOSSES = 3
COOLDOWN_AFTER_LOSS_MIN = 12       # minutes
MAX_TRADES_PER_DAY = 28            # more active
MAX_OPEN = 1                       # only one 5m contract at a time

# Scoring – deliberately not ultra-cautious
BASE_MIN_SCORE = 58
MIN_ADX = 14
MIN_EFFICIENCY = 0.28

MEMORY_FILE = "brain_memory.json"

# ====================== DERIV CLIENT ======================
class DerivClient:
    def __init__(self, session: aiohttp.ClientSession, app_id: str):
        self.session = session
        self.app_id = str(app_id)
        self.base = "https://api.derivws.com/trading/v1/options"
        self.ws = None
        self.req_id = 0
        self._lock = asyncio.Lock()
        self.demo_account = None

    async def connect(self):
        if not self.app_id:
            raise RuntimeError("DERIV_APP_ID is missing")

        headers = {
            "Authorization": f"Bearer {DERIV_TOKEN}",
            "Deriv-App-ID": self.app_id,
            "Content-Type": "application/json",
        }

        async with self.session.get(f"{self.base}/accounts", headers=headers, timeout=15) as r:
            text = await r.text()
            if r.status != 200:
                raise RuntimeError(f"Accounts lookup failed ({r.status}): {text}")
            data = await r.json()
            accounts = data.get("data", [])

        demo = next(
            (
                a for a in accounts
                if a.get("account_type") == "demo"
                or str(a.get("account_id", "")).upper().startswith(("VRT", "DOT", "VRTC"))
            ),
            None,
        )
        if not demo:
            raise RuntimeError(f"No demo account found: {accounts}")
        self.demo_account = demo
        acc_id = demo["account_id"]

        async with self.session.post(
            f"{self.base}/accounts/{acc_id}/otp", headers=headers, timeout=15
        ) as r:
            text = await r.text()
            if r.status not in (200, 201):
                raise RuntimeError(f"OTP failed ({r.status}): {text}")
            otp_data = await r.json()
            ws_url = otp_data.get("data", {}).get("url")
            if not ws_url:
                raise RuntimeError(f"No WS URL: {otp_data}")

        self.ws = await asyncio.wait_for(
            self.session.ws_connect(ws_url, heartbeat=20), timeout=15
        )

    async def send(self, payload: dict, timeout: float = 12.0) -> dict:
        if not self.ws or self.ws.closed:
            raise RuntimeError("WebSocket not connected")
        async with self._lock:
            self.req_id += 1
            rid = self.req_id
            await asyncio.wait_for(self.ws.send_json({**payload, "req_id": rid}), timeout=timeout)
            while True:
                msg = await asyncio.wait_for(self.ws.receive_json(), timeout=timeout)
                if msg.get("req_id") == rid:
                    if msg.get("error"):
                        raise RuntimeError(f"Deriv error: {msg['error'].get('message', msg['error'])}")
                    return msg

    async def balance(self):
        return await self.send({"balance": 1})

    async def portfolio(self):
        return await self.send({"portfolio": 1})

    async def proposal_open_contract(self, contract_id: int):
        return await self.send({"proposal_open_contract": 1, "contract_id": contract_id})

    async def ticks_history(self, symbol: str, count: int, granularity: int):
        return await self.send({
            "ticks_history": symbol,
            "count": count,
            "end": "latest",
            "granularity": granularity,
            "style": "candles",
            "adjust_start_time": 1,
        })

    async def proposal(self, amount: float, contract_type: str):
        # Try modern field first, fall back to legacy
        payload = {
            "proposal": 1,
            "amount": amount,
            "basis": "stake",
            "contract_type": contract_type,
            "currency": "USD",
            "duration": DURATION,
            "duration_unit": DURATION_UNIT,
            "underlying_symbol": SYMBOL,
        }
        try:
            return await self.send(payload)
        except RuntimeError as e:
            if "underlying_symbol" in str(e).lower():
                payload.pop("underlying_symbol")
                payload["symbol"] = SYMBOL
                return await self.send(payload)
            raise

    async def buy(self, proposal_id: str, price: float):
        return await self.send({"buy": proposal_id, "price": price})

    async def clear(self):
        if self.ws and not self.ws.closed:
            await self.ws.close()

# ====================== MEMORY ======================
def load_memory() -> dict:
    default = {
        "processed_contracts": [],
        "open_meta": {},
        "last_loss_utc": None,
        "consecutive_losses": 0,
        "consecutive_wins": 0,
        "daily_trades": {},
        "min_score": BASE_MIN_SCORE,
        "current_stake": BASE_STAKE,
        "starting_balance": None,
        "peak_balance": None,
        "milestones_hit": [],
        "asset_stats": {
            "wins": 0,
            "losses": 0,
            "net": 0.0,
            "last_directions": [],
        },
        "closed_trades": [],
        "recent_logs": [],
        "learned_rules": [
            "Only trade when 5m, 15m and 2h trends agree",
            "Never increase stake after a loss",
            "Prefer clean trend + reasonable ADX over extreme RSI",
        ],
    }
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE) as f:
                data = json.load(f)
            for k, v in default.items():
                data.setdefault(k, v)
            return data
        except Exception:
            pass
    return default

def save_memory(mem: dict):
    mem["recent_logs"] = mem.get("recent_logs", [])[-60:]
    mem["closed_trades"] = mem.get("closed_trades", [])[-40:]
    mem["asset_stats"]["last_directions"] = mem["asset_stats"].get("last_directions", [])[-20:]
    with open(MEMORY_FILE, "w") as f:
        json.dump(mem, f, indent=2)

def log(mem: dict, msg: str):
    ts = datetime.datetime.now(timezone.utc).strftime("%H:%M UTC")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    mem.setdefault("recent_logs", []).append(line)

# ====================== TELEGRAM ======================
async def send_tg(session: aiohttp.ClientSession, text: str):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": text[:4090],
        "parse_mode": "Markdown",
        "disable_web_page_preview": True,
    }
    try:
        async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=12)) as resp:
            if resp.status != 200:
                print(f"Telegram error {resp.status}: {await resp.text()}", flush=True)
    except Exception as e:
        print(f"Telegram exception: {e}", flush=True)

# ====================== ANALYSIS ======================
def analyze(candles: list) -> dict:
    if not candles or len(candles) < 25:
        return {"close": 0, "rsi": 50, "trend": "MIXED", "adx": 0, "efficiency": 0, "ema9": 0, "ema21": 0}

    df = pd.DataFrame(candles)
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)

    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()

    delta = df["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift()).abs(),
        (df["low"] - df["close"].shift()).abs(),
    ], axis=1).max(axis=1)

    plus_dm = df["high"].diff().clip(lower=0)
    minus_dm = (-df["low"].diff()).clip(lower=0)
    plus_dm = plus_dm.where(plus_dm > minus_dm, 0.0)
    minus_dm = minus_dm.where(minus_dm > plus_dm, 0.0)

    atr = tr.ewm(alpha=1/14, adjust=False).mean()
    plus_di = 100 * (plus_dm.ewm(alpha=1/14, adjust=False).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(alpha=1/14, adjust=False).mean() / atr)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx_val = float(dx.ewm(alpha=1/14, adjust=False).mean().iloc[-1])

    latest = df.iloc[-1]
    net = abs(df["close"].iloc[-1] - df["close"].iloc[-12])
    vol = df["close"].diff().abs().tail(12).sum()
    efficiency = float(net / vol) if vol > 0 else 0.0

    if latest["ema9"] > latest["ema21"] > latest["ema50"]:
        trend = "BULLISH"
    elif latest["ema9"] < latest["ema21"] < latest["ema50"]:
        trend = "BEARISH"
    else:
        # softer secondary check
        if latest["ema9"] > latest["ema21"] and latest["close"] > latest["ema21"]:
            trend = "BULLISH"
        elif latest["ema9"] < latest["ema21"] and latest["close"] < latest["ema21"]:
            trend = "BEARISH"
        else:
            trend = "MIXED"

    return {
        "close": round(float(latest["close"]), 5),
        "rsi": round(float(latest["rsi"]), 1),
        "trend": trend,
        "adx": round(adx_val, 1),
        "efficiency": round(efficiency, 3),
        "ema9": round(float(latest["ema9"]), 5),
        "ema21": round(float(latest["ema21"]), 5),
    }

def compute_score(tf5: dict, tf15: dict, tf2h: dict, mem: dict) -> Tuple[int, str]:
    """Require 5m + 15m + 2h alignment. Score is intentionally active."""
    direction = tf5["trend"]
    if direction == "MIXED":
        return 0, "MIXED"

    # Hard requirement: all three timeframes must agree
    if tf15["trend"] != direction or tf2h["trend"] != direction:
        return 0, "NO_MTF_ALIGN"

    if tf5["efficiency"] < MIN_EFFICIENCY or tf5["adx"] < MIN_ADX:
        return 0, "WEAK_REGIME"

    score = 42

    # ADX strength
    if tf5["adx"] >= 28:
        score += 20
    elif tf5["adx"] >= 20:
        score += 14
    elif tf5["adx"] >= 14:
        score += 8

    # Efficiency
    if tf5["efficiency"] >= 0.48:
        score += 16
    elif tf5["efficiency"] >= 0.36:
        score += 11
    elif tf5["efficiency"] >= 0.28:
        score += 6

    # RSI not extreme
    if 35 <= tf5["rsi"] <= 68:
        score += 10
    elif 30 <= tf5["rsi"] <= 72:
        score += 5

    # Higher timeframe bonus already enforced by alignment
    score += 8

    # Learning bias from past performance
    stats = mem.get("asset_stats", {})
    wins = stats.get("wins", 0)
    losses = stats.get("losses", 0)
    total = wins + losses
    if total >= 5:
        wr = wins / total
        if wr >= 0.55:
            score += 7
        elif wr <= 0.40:
            score -= 8

    return min(100, max(0, score)), direction

def next_stake(mem: dict) -> float:
    """Only increase stake after wins. Never after losses (no revenge)."""
    stake = float(mem.get("current_stake", BASE_STAKE))
    wins = mem.get("consecutive_wins", 0)

    if wins >= 4:
        stake = min(MAX_STAKE, stake + 0.05)
    elif wins >= 2:
        stake = min(MAX_STAKE, stake + 0.03)

    # After any loss we reset toward base (handled in update_after_close)
    return round(max(MIN_STAKE, min(MAX_STAKE, stake)), 2)

def update_after_close(mem: dict, profit: float, direction: str):
    stats = mem["asset_stats"]
    stats["net"] = round(stats.get("net", 0) + profit, 2)
    stats.setdefault("last_directions", []).append(direction)

    if profit > 0:
        stats["wins"] = stats.get("wins", 0) + 1
        mem["consecutive_losses"] = 0
        mem["consecutive_wins"] = mem.get("consecutive_wins", 0) + 1
        # Slightly lower the bar after wins
        mem["min_score"] = max(52, mem.get("min_score", BASE_MIN_SCORE) - 2)
        # Allow stake to grow
        mem["current_stake"] = next_stake(mem)
    else:
        stats["losses"] = stats.get("losses", 0) + 1
        mem["consecutive_wins"] = 0
        mem["consecutive_losses"] = mem.get("consecutive_losses", 0) + 1
        mem["last_loss_utc"] = datetime.datetime.now(timezone.utc).isoformat()
        # Raise bar and reset stake (no revenge)
        mem["min_score"] = min(72, mem.get("min_score", BASE_MIN_SCORE) + 3)
        mem["current_stake"] = BASE_STAKE

    mem.setdefault("closed_trades", []).append({
        "time": datetime.datetime.now(timezone.utc).isoformat(),
        "direction": direction,
        "profit": round(profit, 2),
        "stake_used": mem.get("current_stake"),
    })

# ====================== OPTIONAL LLM (kept light) ======================
async def llm_direction_check(session: aiohttp.ClientSession, context: dict) -> Optional[str]:
    """Optional second opinion. Returns CALL / PUT / None."""
    if not GROQ_API_KEY and not GEMINI_API_KEY:
        return None

    system = (
        "You are a short-term volatility trader on Deriv R_50. "
        "Given multi-timeframe data, reply with only one word: CALL, PUT or HOLD. "
        "Prefer CALL or PUT when 5m+15m+2h agree and momentum is clear."
    )
    user = json.dumps(context, indent=2)

    # Groq first (fast)
    if GROQ_API_KEY:
        try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            body = {
                "model": "llama-3.3-70b-versatile",
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            async with session.post(
                url,
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json=body,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    text = data["choices"][0]["message"]["content"].strip().upper()
                    if "CALL" in text:
                        return "CALL"
                    if "PUT" in text:
                        return "PUT"
        except Exception:
            pass

    return None

# ====================== MAIN CYCLE ======================
async def run_cycle():
    mem = load_memory()
    if not DERIV_TOKEN or not DERIV_APP_ID:
        print("Missing DERIV_DEMO_TOKEN or DERIV_APP_ID", flush=True)
        return

    api = None
    connector = aiohttp.TCPConnector(family=2)
    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            api = DerivClient(session, DERIV_APP_ID)
            await api.connect()

            # Safety: demo only
            bal_res = await api.balance()
            balance = float(bal_res.get("balance", {}).get("balance", 0))
            loginid = bal_res.get("balance", {}).get("loginid", "DEMO")

            # Track starting / peak balance for milestones
            if mem.get("starting_balance") is None:
                mem["starting_balance"] = balance
            mem["peak_balance"] = max(mem.get("peak_balance") or balance, balance)

            log(mem, f"Connected | {loginid} | Balance ${balance:.2f} | Stake ${mem.get('current_stake', BASE_STAKE):.2f}")

            # ---------- Protection ----------
            if mem.get("consecutive_losses", 0) >= MAX_CONSECUTIVE_LOSSES:
                log(mem, "Max consecutive losses → resting")
                await send_tg(session, "🛑 *War Room paused*\nMax consecutive losses reached.")
                return

            if mem.get("last_loss_utc"):
                try:
                    mins = (
                        datetime.datetime.now(timezone.utc)
                        - datetime.datetime.fromisoformat(mem["last_loss_utc"])
                    ).total_seconds() / 60
                    if mins < COOLDOWN_AFTER_LOSS_MIN:
                        log(mem, f"Cooldown active ({int(COOLDOWN_AFTER_LOSS_MIN - mins)}m left)")
                        return
                except Exception:
                    pass

            today = datetime.datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if mem["daily_trades"].get(today, 0) >= MAX_TRADES_PER_DAY:
                log(mem, "Daily trade limit reached")
                return

            # Manage open contracts (learning + cleanup)
            port = await api.portfolio()
            opens = port.get("portfolio", {}).get("contracts", [])

            for c in opens:
                cid = int(c["contract_id"])
                meta = mem.get("open_meta", {}).get(str(cid), {})
                direction = meta.get("direction", "CALL")

                poc = await api.proposal_open_contract(cid)
                info = poc.get("proposal_open_contract", {})
                if info.get("is_sold") or info.get("status") == "sold":
                    profit = float(info.get("profit", 0))
                    update_after_close(mem, profit, direction)
                    mem["open_meta"].pop(str(cid), None)
                    log(mem, f"Closed {direction} | P&L ${profit:+.2f}")
                    emoji = "✅" if profit > 0 else "❌"
                    await send_tg(
                        session,
                        f"{emoji} *Trade closed*\n{direction} R_50\nP&L: `${profit:+.2f}`\n"
                        f"Balance: `${balance:.2f}`\nWins streak: {mem.get('consecutive_wins', 0)}",
                    )

            if len(opens) >= MAX_OPEN:
                log(mem, "Position already open → waiting")
                return

            if balance < MAX_STAKE * 1.5:
                log(mem, f"Balance too low (${balance:.2f})")
                return

            # ---------- Multi-timeframe data ----------
            h5, h15, h2h = await asyncio.gather(
                api.ticks_history(SYMBOL, 60, 300),    # 5-minute
                api.ticks_history(SYMBOL, 50, 900),    # 15-minute
                api.ticks_history(SYMBOL, 40, 7200),   # 2-hour
            )

            tf5 = analyze(h5.get("candles", []))
            tf15 = analyze(h15.get("candles", []))
            tf2h = analyze(h2h.get("candles", []))

            score, direction = compute_score(tf5, tf15, tf2h, mem)
            current_min = mem.get("min_score", BASE_MIN_SCORE)

            log(
                mem,
                f"R_50 Score {score}/{current_min} ({direction}) | "
                f"5m {tf5['trend']} ADX {tf5['adx']} Eff {tf5['efficiency']} RSI {tf5['rsi']} | "
                f"15m {tf15['trend']} | 2h {tf2h['trend']}"
            )

            if score < current_min:
                return

            # Map trend → contract
            contract_type = "CALL" if direction == "BULLISH" else "PUT"

            # Optional LLM confirmation (does not block if it fails)
            llm_dir = await llm_direction_check(session, {
                "score": score,
                "tf5": tf5,
                "tf15": tf15,
                "tf2h": tf2h,
                "stats": mem.get("asset_stats"),
            })
            if llm_dir and llm_dir != contract_type:
                log(mem, f"LLM disagreed ({llm_dir} vs {contract_type}) → skip")
                return

            stake = next_stake(mem)
            stake = max(MIN_STAKE, min(MAX_STAKE, stake))

            # Proposal + Buy
            prop = await api.proposal(stake, contract_type)
            p = prop.get("proposal", {})
            if not p.get("id"):
                log(mem, "Proposal failed")
                return

            buy = await api.buy(p["id"], stake)
            cid = str(buy["buy"]["contract_id"])
            mem["open_meta"][cid] = {"direction": contract_type, "stake": stake}
            mem["daily_trades"][today] = mem["daily_trades"].get(today, 0) + 1

            log(mem, f"EXECUTED {contract_type} R_50 | ${stake} | Score {score}")
            await send_tg(
                session,
                f"""⚔️ *WAR ROOM — R_50 5m*
*{contract_type}* opened
Score: `{score}` | Stake: `${stake}`
5m ADX `{tf5['adx']}` Eff `{tf5['efficiency']}` RSI `{tf5['rsi']}`
15m + 2h aligned ✅
Balance: `${balance:.2f}`""",
            )

            # ---------- Growth milestones ----------
            start_bal = mem.get("starting_balance") or balance
            growth_pct = ((balance - start_bal) / start_bal) * 100 if start_bal else 0
            milestones = [5, 10, 15, 20, 25, 30, 40, 50]
            hit = mem.setdefault("milestones_hit", [])
            for m in milestones:
                if growth_pct >= m and m not in hit:
                    hit.append(m)
                    await send_tg(
                        session,
                        f"🚀 *Milestone reached*\nAccount up *{m}%* since tracking started\n"
                        f"Start: `${start_bal:.2f}` → Now: `${balance:.2f}`",
                    )

    except Exception as e:
        log(mem, f"ERROR: {str(e)[:200]}")
        traceback.print_exc()
    finally:
        save_memory(mem)
        if api:
            try:
                await api.clear()
            except Exception:
                pass
        print("Bot finished", flush=True)
        os._exit(0)

if __name__ == "__main__":
    try:
        asyncio.run(run_cycle())
    except Exception:
        pass
    os._exit(0)
