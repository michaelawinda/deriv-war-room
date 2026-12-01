#!/usr/bin/env python3
"""
Deriv War Room Bot v4.0 – Growth Edition (R_50 Rise/Fall 5m)
------------------------------------------------------------
Primary goal: Grow account as fast as possible while surviving.
• Dynamic % of balance staking (compounds wins, shrinks on losses)
• Mild anti-martingale after consecutive wins (resets on loss)
• High-conviction entries only (stricter multi-TF + regime + momentum)
• Learns from closed trades and biases future scores
• Daily profit target + daily loss limit + consecutive-loss pause
• Fixed 5-minute CALL/PUT on R_50
"""

import asyncio
import datetime
import json
import os
import traceback
from typing import Optional, Tuple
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

# ====================== CONFIG – GROWTH FOCUSED ======================
SYMBOL = "R_50"
DURATION = 5
DURATION_UNIT = "m"

# Staking – percentage of balance for compounding growth
MIN_STAKE = 0.35          # Deriv Rise/Fall minimum
MAX_STAKE = 25.0          # Soft safety cap
RISK_PCT = 0.012          # 1.2% of current balance per trade
ANTI_MARTINGALE_BOOST = 0.25  # +25% stake after each consecutive win (capped)
MAX_CONSEC_WINS_FOR_BOOST = 4

# Risk & session controls (protect capital while allowing growth)
MAX_CONSECUTIVE_LOSSES = 3
COOLDOWN_AFTER_LOSS_MIN = 8
MAX_TRADES_PER_DAY = 35
MAX_OPEN = 1
DAILY_LOSS_LIMIT_PCT = 0.06   # Stop day if down 6% from start-of-day balance
DAILY_PROFIT_TARGET_PCT = 0.08  # Lock gains and stop if up 8% on the day

# Entry quality (higher = fewer but better trades)
BASE_MIN_SCORE = 58
MIN_ADX = 14
MIN_EFFICIENCY = 0.22
STRONG_ADX = 22
STRONG_EFF = 0.32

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
        payload = {
            "proposal": 1,
            "amount": round(amount, 2),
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
                payload.pop("underlying_symbol", None)
                payload["symbol"] = SYMBOL
                return await self.send(payload)
            raise

    async def buy(self, proposal_id: str, price: float):
        return await self.send({"buy": proposal_id, "price": round(price, 2)})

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
        "daily_start_balance": {},
        "min_score": BASE_MIN_SCORE,
        "current_stake": MIN_STAKE,
        "starting_balance": None,
        "peak_balance": None,
        "milestones_hit": [],
        "asset_stats": {
            "wins": 0,
            "losses": 0,
            "net": 0.0,
            "last_directions": [],
            "feature_wins": {},   # simple feature → win count
            "feature_losses": {},
        },
        "closed_trades": [],
        "recent_logs": [],
        "learned_rules": [
            "High conviction only – quality over quantity",
            "Stake scales with balance (1.2%) + mild anti-martingale",
            "Protect capital first, then compound aggressively on streaks",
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
    mem["recent_logs"] = mem.get("recent_logs", [])[-80:]
    mem["closed_trades"] = mem.get("closed_trades", [])[-60:]
    mem["asset_stats"]["last_directions"] = mem["asset_stats"].get("last_directions", [])[-30:]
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
    if not candles or len(candles) < 30:
        return {
            "close": 0, "rsi": 50, "trend": "MIXED", "adx": 0,
            "efficiency": 0, "ema9": 0, "ema21": 0, "momentum": 0,
            "bb_pos": 0.5,
        }

    df = pd.DataFrame(candles)
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)

    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()

    # RSI
    delta = df["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # ADX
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

    # Recent momentum (last 4 candles)
    mom = 0
    if len(df) >= 5:
        closes = df["close"].iloc[-5:].values
        if closes[-1] > closes[0]:
            mom = 1
        elif closes[-1] < closes[0]:
            mom = -1

    # Simple Bollinger position (0 = lower, 1 = upper)
    sma20 = df["close"].rolling(20).mean()
    std20 = df["close"].rolling(20).std()
    upper = sma20 + 2 * std20
    lower = sma20 - 2 * std20
    bb_pos = 0.5
    if not pd.isna(upper.iloc[-1]) and (upper.iloc[-1] - lower.iloc[-1]) > 0:
        bb_pos = (latest["close"] - lower.iloc[-1]) / (upper.iloc[-1] - lower.iloc[-1])
        bb_pos = max(0.0, min(1.0, float(bb_pos)))

    # Trend definition – clearer bias required
    if latest["ema9"] > latest["ema21"] and latest["close"] > latest["ema21"] and mom >= 0:
        trend = "BULLISH"
    elif latest["ema9"] < latest["ema21"] and latest["close"] < latest["ema21"] and mom <= 0:
        trend = "BEARISH"
    else:
        if mom > 0 and latest["close"] > latest["ema9"]:
            trend = "BULLISH"
        elif mom < 0 and latest["close"] < latest["ema9"]:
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
        "momentum": mom,
        "bb_pos": round(bb_pos, 3),
    }

def compute_score(tf5: dict, tf15: dict, tf2h: dict, mem: dict) -> Tuple[int, str]:
    """High-conviction scoring for better win rate and growth."""
    direction = tf5["trend"]
    if direction == "MIXED":
        return 0, "MIXED"

    # Hard block if 15m is clearly against
    if tf15["trend"] != direction and tf15["trend"] != "MIXED":
        return 0, "NO_15M_ALIGN"

    # Require decent regime
    if tf5["efficiency"] < MIN_EFFICIENCY or tf5["adx"] < MIN_ADX:
        return 0, "WEAK_REGIME"

    # Momentum must agree
    if (direction == "BULLISH" and tf5["momentum"] < 0) or (direction == "BEARISH" and tf5["momentum"] > 0):
        return 0, "MOMENTUM_CONFLICT"

    score = 42

    # ADX strength
    if tf5["adx"] >= STRONG_ADX:
        score += 18
    elif tf5["adx"] >= 18:
        score += 11
    elif tf5["adx"] >= MIN_ADX:
        score += 6

    # Efficiency
    if tf5["efficiency"] >= STRONG_EFF:
        score += 14
    elif tf5["efficiency"] >= 0.26:
        score += 9
    elif tf5["efficiency"] >= MIN_EFFICIENCY:
        score += 5

    # RSI healthy for continuation
    if 38 <= tf5["rsi"] <= 68:
        score += 9
    elif 30 <= tf5["rsi"] <= 75:
        score += 4

    # Multi-TF alignment
    if tf15["trend"] == direction:
        score += 12
    if tf2h["trend"] == direction:
        score += 8
    elif tf2h["trend"] == "MIXED":
        score += 2

    # Bollinger position (mild mean-reversion or continuation bias)
    if direction == "BULLISH" and tf5["bb_pos"] < 0.35:
        score += 4  # room to rise
    elif direction == "BEARISH" and tf5["bb_pos"] > 0.65:
        score += 4

    # Historical performance bias from memory
    stats = mem.get("asset_stats", {})
    wins = stats.get("wins", 0)
    losses = stats.get("losses", 0)
    total = wins + losses
    if total >= 8:
        wr = wins / total
        if wr >= 0.56:
            score += 7
        elif wr <= 0.42:
            score -= 8

    # Feature-based bias (simple)
    feat_key = f"{direction}_{int(tf5['adx']//5*5)}_{int(tf5['efficiency']*100//5*5)}"
    fw = stats.get("feature_wins", {}).get(feat_key, 0)
    fl = stats.get("feature_losses", {}).get(feat_key, 0)
    if fw + fl >= 4:
        if fw / (fw + fl) >= 0.60:
            score += 5
        elif fw / (fw + fl) <= 0.35:
            score -= 6

    return min(100, max(0, score)), direction

def calc_stake(balance: float, mem: dict) -> float:
    """Percentage of balance + mild anti-martingale for growth."""
    base = max(MIN_STAKE, min(MAX_STAKE, balance * RISK_PCT))
    consec = mem.get("consecutive_wins", 0)
    if consec > 0:
        boost = 1.0 + min(consec, MAX_CONSEC_WINS_FOR_BOOST) * ANTI_MARTINGALE_BOOST
        base = min(MAX_STAKE, base * boost)
    return round(max(MIN_STAKE, base), 2)

def update_after_close(mem: dict, profit: float, direction: str, entry_features: dict):
    stats = mem["asset_stats"]
    stats["net"] = round(stats.get("net", 0) + profit, 2)
    stats.setdefault("last_directions", []).append(direction)

    feat_key = f"{direction}_{int(entry_features.get('adx', 0)//5*5)}_{int(entry_features.get('efficiency', 0)*100//5*5)}"
    if profit > 0:
        stats["wins"] = stats.get("wins", 0) + 1
        mem["consecutive_losses"] = 0
        mem["consecutive_wins"] = mem.get("consecutive_wins", 0) + 1
        mem["min_score"] = max(52, mem.get("min_score", BASE_MIN_SCORE) - 1)
        stats.setdefault("feature_wins", {})[feat_key] = stats.get("feature_wins", {}).get(feat_key, 0) + 1
    else:
        stats["losses"] = stats.get("losses", 0) + 1
        mem["consecutive_wins"] = 0
        mem["consecutive_losses"] = mem.get("consecutive_losses", 0) + 1
        mem["last_loss_utc"] = datetime.datetime.now(timezone.utc).isoformat()
        mem["min_score"] = min(68, mem.get("min_score", BASE_MIN_SCORE) + 2)
        stats.setdefault("feature_losses", {})[feat_key] = stats.get("feature_losses", {}).get(feat_key, 0) + 1

    mem.setdefault("closed_trades", []).append({
        "time": datetime.datetime.now(timezone.utc).isoformat(),
        "direction": direction,
        "profit": round(profit, 2),
        "features": entry_features,
    })

# ====================== OPTIONAL LLM (soft veto) ======================
async def llm_direction_check(session: aiohttp.ClientSession, context: dict) -> Optional[str]:
    if not GROQ_API_KEY and not GEMINI_API_KEY:
        return None

    system = (
        "You are a short-term volatility trader on Deriv R_50 5-minute Rise/Fall. "
        "Reply with only one word: CALL, PUT or HOLD. Prefer HOLD on mediocre setups."
    )
    user = json.dumps(context, indent=2)

    if GROQ_API_KEY:
        try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            body = {
                "model": "llama-3.3-70b-versatile",
                "temperature": 0.05,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            async with session.post(
                url,
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json=body,
                timeout=aiohttp.ClientTimeout(total=7),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    text = data["choices"][0]["message"]["content"].strip().upper()
                    if "CALL" in text:
                        return "CALL"
                    if "PUT" in text:
                        return "PUT"
                    if "HOLD" in text:
                        return "HOLD"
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

            bal_res = await api.balance()
            balance = float(bal_res.get("balance", {}).get("balance", 0))
            loginid = bal_res.get("balance", {}).get("loginid", "DEMO")

            if mem.get("starting_balance") is None:
                mem["starting_balance"] = balance
            mem["peak_balance"] = max(mem.get("peak_balance") or balance, balance)

            today = datetime.datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if today not in mem.get("daily_start_balance", {}):
                mem.setdefault("daily_start_balance", {})[today] = balance
            day_start = mem["daily_start_balance"][today]
            day_pnl_pct = ((balance - day_start) / day_start) * 100 if day_start else 0

            stake = calc_stake(balance, mem)
            log(mem, f"Connected | {loginid} | Bal ${balance:.2f} | Stake ${stake:.2f} | Day {day_pnl_pct:+.1f}%")

            # ===== HARD RISK STOPS =====
            if mem.get("consecutive_losses", 0) >= MAX_CONSECUTIVE_LOSSES:
                log(mem, "Max consecutive losses → resting")
                await send_tg(session, "🛑 *War Room paused*\nMax consecutive losses reached. Capital protected.")
                return

            if day_pnl_pct <= -DAILY_LOSS_LIMIT_PCT * 100:
                log(mem, f"Daily loss limit hit ({day_pnl_pct:.1f}%)")
                await send_tg(session, f"🛑 *Daily loss limit*\nStopped at {day_pnl_pct:.1f}% to protect capital.")
                return

            if day_pnl_pct >= DAILY_PROFIT_TARGET_PCT * 100:
                log(mem, f"Daily profit target reached ({day_pnl_pct:.1f}%) – locking gains")
                await send_tg(session, f"🎯 *Daily target hit*\n+{day_pnl_pct:.1f}% – stopping to lock growth.")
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

            if mem["daily_trades"].get(today, 0) >= MAX_TRADES_PER_DAY:
                log(mem, "Daily trade limit reached")
                return

            # Close any finished contracts
            port = await api.portfolio()
            opens = port.get("portfolio", {}).get("contracts", [])

            for c in opens:
                cid = int(c["contract_id"])
                meta = mem.get("open_meta", {}).get(str(cid), {})
                direction = meta.get("direction", "CALL")
                entry_feat = meta.get("features", {})

                poc = await api.proposal_open_contract(cid)
                info = poc.get("proposal_open_contract", {})
                if info.get("is_sold") or info.get("status") == "sold":
                    profit = float(info.get("profit", 0))
                    update_after_close(mem, profit, direction, entry_feat)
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

            if balance < MIN_STAKE * 2:
                log(mem, f"Balance too low (${balance:.2f})")
                return

            # Fetch multi-timeframe data
            h5, h15, h2h = await asyncio.gather(
                api.ticks_history(SYMBOL, 80, 300),   # 5m
                api.ticks_history(SYMBOL, 60, 900),   # 15m
                api.ticks_history(SYMBOL, 50, 7200),  # 2h
            )

            tf5 = analyze(h5.get("candles", []))
            tf15 = analyze(h15.get("candles", []))
            tf2h = analyze(h2h.get("candles", []))

            score, direction = compute_score(tf5, tf15, tf2h, mem)
            current_min = mem.get("min_score", BASE_MIN_SCORE)

            log(
                mem,
                f"R_50 Score {score}/{current_min} ({direction}) | "
                f"5m {tf5['trend']} ADX {tf5['adx']} Eff {tf5['efficiency']} RSI {tf5['rsi']} Mom {tf5['momentum']} | "
                f"15m {tf15['trend']} | 2h {tf2h['trend']}"
            )

            if score < current_min:
                return

            contract_type = "CALL" if direction == "BULLISH" else "PUT"

            # LLM soft veto on medium-high scores
            if 55 <= score <= 72:
                llm_dir = await llm_direction_check(session, {
                    "score": score,
                    "tf5": tf5,
                    "tf15": tf15,
                    "tf2h": tf2h,
                    "stats": {k: mem["asset_stats"].get(k) for k in ["wins", "losses", "net"]},
                })
                if llm_dir == "HOLD" or (llm_dir and llm_dir != contract_type):
                    log(mem, f"LLM veto: preferred {llm_dir} → skipping")
                    return

            stake = calc_stake(balance, mem)

            prop = await api.proposal(stake, contract_type)
            p = prop.get("proposal", {})
            if not p.get("id"):
                log(mem, "Proposal failed")
                return

            buy = await api.buy(p["id"], stake)
            cid = str(buy["buy"]["contract_id"])
            entry_features = {
                "adx": tf5["adx"],
                "efficiency": tf5["efficiency"],
                "rsi": tf5["rsi"],
                "momentum": tf5["momentum"],
                "score": score,
            }
            mem["open_meta"][cid] = {
                "direction": contract_type,
                "stake": stake,
                "features": entry_features,
            }
            mem["daily_trades"][today] = mem["daily_trades"].get(today, 0) + 1

            log(mem, f"EXECUTED {contract_type} R_50 | ${stake} | Score {score}")
            growth_pct = ((balance - (mem.get("starting_balance") or balance)) / (mem.get("starting_balance") or balance)) * 100
            await send_tg(
                session,
                f"""⚔️ *WAR ROOM v4 – GROWTH*
*{contract_type}* opened | Score `{score}`
Stake: `${stake}` (bal ${balance:.2f})
5m ADX `{tf5['adx']}` Eff `{tf5['efficiency']}` RSI `{tf5['rsi']}`
15m: {tf15['trend']} | 2h: {tf2h['trend']}
Overall growth: `{growth_pct:+.1f}%`""",
            )

            # Milestone alerts
            start_bal = mem.get("starting_balance") or balance
            growth_pct = ((balance - start_bal) / start_bal) * 100 if start_bal else 0
            milestones = [5, 10, 15, 20, 25, 30, 40, 50, 75, 100]
            hit = mem.setdefault("milestones_hit", [])
            for m in milestones:
                if growth_pct >= m and m not in hit:
                    hit.append(m)
                    await send_tg(
                        session,
                        f"🚀 *Milestone*\nAccount up *{m}%*\n"
                        f"Start: `${start_bal:.2f}` → Now: `${balance:.2f}`",
                    )

    except Exception as e:
        log(mem, f"ERROR: {str(e)[:220]}")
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
