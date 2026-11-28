#!/usr/bin/env python3
"""
Deriv War Room Bot - Professional Multipliers
Forex + Crypto | Rich Telegram | Agent Debates
"""

import asyncio
import datetime
import json
import os
import sys
import traceback
from typing import Optional, Dict, Any, List, Tuple
from datetime import timezone

import aiohttp
import numpy as np
import pandas as pd
import pandas_ta as ta
from deriv_api import DerivAPI

# ====================== SECRETS ======================
DERIV_APP_ID = 1089
DERIV_TOKEN = os.environ.get("DERIV_DEMO_TOKEN") or os.environ.get("DERIV_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

SYMBOLS = ["cryBTCUSD", "cryETHUSD", "frxEURUSD"]
MEMORY_FILE = "brain_memory.json"

# ===== RISK PARAMETERS =====
RISK_PER_TRADE_PCT = 0.007
MAX_DAILY_LOSS_PCT = 0.025
MAX_CONSECUTIVE_LOSSES = 2
COOLDOWN_MINUTES = 90
MAX_HOLD_HOURS = 4.0
MAX_TRADES_PER_DAY = 3
MIN_EFFICIENCY = 0.45
MIN_ADX = 23
MIN_SCORE = 88
GEMINI_MODEL = "gemini-2.5-flash"

# ====================== MEMORY ======================
def load_memory() -> dict:
    default = {
        "processed_contracts": [],
        "open_meta": {},
        "last_loss_utc": None,
        "consecutive_losses": 0,
        "daily_trades": {},
        "min_score": MIN_SCORE,
        "asset_stats": {s: {"wins": 0, "losses": 0, "net": 0.0} for s in SYMBOLS},
        "learned_rules": [
            "Require multi-timeframe confluence and high Efficiency Ratio",
            "Never trade against the clear 4h trend",
            "Prefer HOLD when regime quality is questionable"
        ],
        "recent_logs": [],
        "agent_debates": []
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
    mem["agent_debates"] = mem.get("agent_debates", [])[-25:]
    with open(MEMORY_FILE, "w") as f:
        json.dump(mem, f, indent=2)

def log(mem: dict, msg: str):
    ts = datetime.datetime.now(timezone.utc).strftime("%H:%M UTC")
    line = f"[{ts}] {msg}"
    print(line)
    mem.setdefault("recent_logs", []).append(line)

# ====================== TELEGRAM ======================
async def send_tg(session: aiohttp.ClientSession, text: str):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    # FIXED URL
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        await session.post(url, json={
            "chat_id": TG_CHAT_ID,
            "text": text[:4090],
            "parse_mode": "Markdown",
            "disable_web_page_preview": True
        }, timeout=12)
    except Exception:
        pass

# ====================== HELPERS ======================
def is_forex_session_good() -> bool:
    now = datetime.datetime.now(timezone.utc)
    wd = now.weekday()
    if wd == 5 or (wd == 4 and now.hour >= 21) or (wd == 6 and now.hour < 21):
        return False
    return 7 <= now.hour <= 17

async def get_high_impact_news(session: aiohttp.ClientSession) -> List[str]:
    alerts = []
    try:
        async with session.get("https://pipatlas.com", timeout=10) as r:
            if r.status == 200:
                data = await r.json()
                now = datetime.datetime.now(timezone.utc)
                for ev in data.get("events", []):
                    if ev.get("impact") != "High":
                        continue
                    try:
                        ev_time = datetime.datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
                        mins = abs((ev_time - now).total_seconds()) / 60
                        if mins <= 60:
                            alerts.append(f"{ev.get('currency')} {ev.get('name')}")
                    except Exception:
                        continue
    except Exception:
        pass
    return alerts

async def is_btc_dumping(api: DerivAPI) -> bool:
    try:
        h4 = await api.ticks_history({
            "ticks_history": "cryBTCUSD", "count": 3, "end": "latest",
            "granularity": 14400, "style": "candles", "adjust_start_time": 1
        })
        c = h4.get("candles", [])
        if len(c) >= 2:
            chg = ((float(c[-1]["close"]) - float(c[-2]["open"])) / float(c[-2]["open"])) * 100
            return chg <= -2.8
    except Exception:
        pass
    return False

def analyze(candles: list) -> dict:
    df = pd.DataFrame(candles)
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)

    df["ema9"] = ta.ema(df["close"], 9)
    df["ema21"] = ta.ema(df["close"], 21)
    df["ema50"] = ta.ema(df["close"], 50)
    df["rsi"] = ta.rsi(df["close"], 14)
    adx = ta.adx(df["high"], df["low"], df["close"], 14)

    latest = df.iloc[-1]
    net = abs(df["close"].iloc[-1] - df["close"].iloc[-15])
    vol = df["close"].diff().abs().tail(14).sum()
    efficiency = float(net / vol) if vol > 0 else 0.0

    trend = "BULLISH" if latest["ema9"] > latest["ema21"] > latest["ema50"] else \
            "BEARISH" if latest["ema9"] < latest["ema21"] < latest["ema50"] else "MIXED"

    return {
        "close": round(float(latest["close"]), 5),
        "rsi": round(float(latest["rsi"]), 1),
        "trend": trend,
        "adx": round(float(adx["ADX_14"].iloc[-1]), 1),
        "efficiency": round(efficiency, 3)
    }

def compute_score(tf15: dict, tf1h: dict, tf4h: dict) -> Tuple[int, str]:
    direction = tf15["trend"]
    if direction == "MIXED":
        return 0, "MIXED"
    if not (tf4h["trend"] == tf1h["trend"] == direction):
        return 0, "NO_ALIGNMENT"
    if tf15["efficiency"] < MIN_EFFICIENCY or tf15["adx"] < MIN_ADX:
        return 0, "WEAK_REGIME"

    score = 45
    if tf15["adx"] >= 28: score += 25
    elif tf15["adx"] >= 23: score += 18
    if tf15["efficiency"] >= 0.55: score += 20
    elif tf15["efficiency"] >= 0.45: score += 12
    if 40 <= tf15["rsi"] <= 62: score += 10
    return min(100, score), direction

async def gemini_call(session: aiohttp.ClientSession, system: str, user_data: dict, schema: dict) -> Optional[dict]:
    if not GEMINI_API_KEY:
        return None
    # FIXED URL
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    body = {
        "contents": [{"role": "user", "parts": [{"text": f"{system}\n\n{json.dumps(user_data, indent=2)}"}]}],
        "generationConfig": {
            "temperature": 0.1,
            "response_mime_type": "application/json",
            "response_schema": schema
        }
    }
    try:
        async with session.post(url, json=body, timeout=25) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
    except Exception:
        return None

# ====================== CLEAN SHUTDOWN ======================
async def hard_shutdown(api: Optional[DerivAPI] = None):
    """Aggressively kill everything so the process can exit."""
    if api is not None:
        try:
            await asyncio.wait_for(api.clear(), timeout=5)
        except Exception:
            pass

    # Cancel all remaining tasks
    current = asyncio.current_task()
    pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        try:
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=3
            )
        except Exception:
            pass

# ====================== MAIN ======================
async def run_cycle():
    mem = load_memory()
    if not DERIV_TOKEN:
        print("Missing Deriv token")
        return

    api = None
    try:
        api = DerivAPI(app_id=DERIV_APP_ID)
        await api.authorize(DERIV_TOKEN)

        async with aiohttp.ClientSession() as session:
            # ... keep all your existing logic exactly as it is ...

    except Exception as e:
        log(mem, f"ERROR: {str(e)[:180]}")
        traceback.print_exc()
    finally:
        save_memory(mem)
        await hard_shutdown(api)
        print("Bot finished – forcing exit")
        # Nuclear option – guarantees the process dies
        os._exit(0)

if __name__ == "__main__":
    try:
        asyncio.run(run_cycle())
    except Exception:
        pass
    # Safety net
    os._exit(0)
