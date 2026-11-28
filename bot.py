#!/usr/bin/env python3
"""
Deriv War Room Bot - Professional Multipliers
Forex + Crypto | Rich Telegram | Agent Debates
"""

import asyncio
import datetime
import json
import os
import traceback
from typing import Optional, Dict, Any, List, Tuple
from datetime import timezone

import aiohttp
import numpy as np
import pandas as pd
import pandas_ta as ta

class DerivClient:
    def __init__(self, session: aiohttp.ClientSession, app_id: int):
        self.session = session
        self.url = "".join(["wss://", "ws.derivws", ".com/websockets/v3?app_id=", str(app_id)])
        self.ws = None
        self.req_id = 0
        self._lock = asyncio.Lock()
        
        async def connect(self):
        import re
        u = "".join(["wss://", "ws.derivws", ".com/websockets/v3?app_id=", str(DERIV_APP_ID)])
        headers = {
            "Origin": "https://deriv.com",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        sources = [
            "https://githubusercontent.com",
            "https://githubusercontent.com",
            "https://proxyscrape.com"
        ]
        proxies = []
        for src in sources:
            try:
                async with self.session.get(src, timeout=8) as r:
                    if r.status == 200:
                        text = await r.text()
                        proxies.extend(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}\b", text))
            except Exception:
                pass

        unique_proxies = list(dict.fromkeys(proxies))
        last_err = None
        for p in unique_proxies[:25]:
            try:
                self.ws = await asyncio.wait_for(
                    self.session.ws_connect(u, proxy=f"http://{p}", headers=headers, heartbeat=20),
                    timeout=5
                )
                return
            except Exception as e:
                last_err = e
        raise RuntimeError(f"All proxies failed ({len(unique_proxies)} valid IPs tested): {last_err}")

    async def send(self, payload: dict, timeout: float = 15.0) -> dict:
        async with self._lock:
            self.req_id += 1
            rid = self.req_id
            await asyncio.wait_for(self.ws.send_json({**payload, "req_id": rid}), timeout=timeout)
            while True:
                msg = await asyncio.wait_for(self.ws.receive_json(), timeout=timeout)
                if msg.get("req_id") == rid:
                    if msg.get("error"):
                        raise RuntimeError(f"Deriv error: {msg['error'].get('message')}")
                    return msg

    async def authorize(self, token: str): return await self.send({"authorize": token})
    async def balance(self, p: dict): return await self.send(p)
    async def statement(self, p: dict): return await self.send(p)
    async def portfolio(self, p: dict): return await self.send(p)
    async def proposal_open_contract(self, p: dict): return await self.send(p)
    async def sell(self, p: dict): return await self.send(p)
    async def ticks_history(self, p: dict): return await self.send(p)
    async def proposal(self, p: dict): return await self.send(p)
    async def buy(self, p: dict): return await self.send(p)
    async def clear(self):
        if self.ws and not self.ws.closed:
            await self.ws.close()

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

# ====================== TELEGRAM (IMPROVED) ======================
async def send_tg(session: aiohttp.ClientSession, text: str):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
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
        async with session.get("https://pipatlas.com/api/calendar", timeout=10) as r:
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

async def is_btc_dumping(api: DerivClient) -> bool:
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

# ====================== MAIN ======================
async def run_cycle():
    mem = load_memory()
    if not DERIV_TOKEN:
        print("Missing Deriv token")
        return

    async with aiohttp.ClientSession() as session:
        api = DerivClient(session, DERIV_APP_ID)
        try:
            await api.connect()
            auth = await api.authorize(DERIV_TOKEN)
            auth_info = auth.get("authorize", {})
            if not auth_info.get("is_virtual"):
                raise RuntimeError(f"SAFETY STOP: Token belongs to REAL account {auth_info.get('loginid')}. Use a Demo token!")
            log(mem, f"Connected to DEMO account {auth_info.get('loginid')} | Balance: ${float(auth_info.get('balance', 0)):.2f}")

            # Protection gates
            if mem.get("consecutive_losses", 0) >= MAX_CONSECUTIVE_LOSSES:
                log(mem, "Max consecutive losses → resting")
                await send_tg(session, "🛑 *War Room paused*\nMax consecutive losses reached. Resting.")
                save_memory(mem)
                await api.clear()
                return

            if mem.get("last_loss_utc"):
                mins = (datetime.datetime.now(timezone.utc) -
                        datetime.datetime.fromisoformat(mem["last_loss_utc"])).total_seconds() / 60
                if mins < COOLDOWN_MINUTES:
                    log(mem, f"COOLDOWN active ({int(COOLDOWN_MINUTES - mins)}m left)")
                    save_memory(mem)
                    await api.clear()
                    return

            bal_res = await api.balance({"balance": 1})
            balance = float(bal_res["balance"]["balance"])
            daily_cap = max(1.0, balance * MAX_DAILY_LOSS_PCT)

            today = datetime.datetime.now(timezone.utc).strftime("%Y-%m-%d")
            today_start = int(datetime.datetime.now(timezone.utc).replace(hour=0, minute=0, second=0).timestamp())
            stmt = await api.statement({"statement": 1, "date_from": today_start, "limit": 80})
            daily_pnl = sum(float(t["amount"]) for t in stmt.get("statement", {}).get("transactions", [])
                           if t["action_type"] in ("buy", "sell"))

            if daily_pnl <= -daily_cap:
                log(mem, f"DAILY LOSS LIMIT HIT (${daily_pnl:.2f})")
                await send_tg(session, f"🛑 *Daily loss limit hit*\nP&L today: `${daily_pnl:.2f}`\nBot is standing down.")
                save_memory(mem)
                await api.clear()
                return

            if mem["daily_trades"].get(today, 0) >= MAX_TRADES_PER_DAY:
                log(mem, "Max trades for today reached")
                save_memory(mem)
                await api.clear()
                return

            # Manage open positions
            port = await api.portfolio({"portfolio": 1})
            opens = port.get("portfolio", {}).get("contracts", [])
            if opens:
                c = opens[0]
                cid = c["contract_id"]
                poc = await api.proposal_open_contract({"proposal_open_contract": 1, "contract_id": cid})
                info = poc.get("proposal_open_contract", {})
                profit = float(info.get("profit", 0))
                start = int(info.get("date_start", 0))
                hours_open = (datetime.datetime.now(timezone.utc).timestamp() - start) / 3600

                if hours_open >= MAX_HOLD_HOURS:
                    await api.sell({"sell": cid, "price": 0})
                    log(mem, f"Time exit after {hours_open:.1f}h | P&L ${profit:+.2f}")
                    await send_tg(session, f"⏰ *Time exit*\nHeld {hours_open:.1f}h\nP&L: `${profit:+.2f}`")
                save_memory(mem)
                await api.clear()
                return

            news = await get_high_impact_news(session)
            if news:
                log(mem, f"News blackout: {news[:2]}")
                await send_tg(session, f"📰 *News blackout active*\n{', '.join(news[:2])}")
                save_memory(mem)
                await api.clear()
                return

            btc_dump = await is_btc_dumping(api)

            for symbol in SYMBOLS:
                is_crypto = symbol.startswith("cry")
                if not is_crypto and not is_forex_session_good():
                    continue

                h15, h1, h4 = await asyncio.gather(
                    api.ticks_history({"ticks_history": symbol, "count": 55, "end": "latest",
                                       "granularity": 900, "style": "candles", "adjust_start_time": 1}),
                    api.ticks_history({"ticks_history": symbol, "count": 50, "end": "latest",
                                       "granularity": 3600, "style": "candles", "adjust_start_time": 1}),
                    api.ticks_history({"ticks_history": symbol, "count": 40, "end": "latest",
                                       "granularity": 14400, "style": "candles", "adjust_start_time": 1})
                )

                tf15 = analyze(h15["candles"])
                tf1h = analyze(h1["candles"])
                tf4h = analyze(h4["candles"])

                if is_crypto and btc_dump and tf15["trend"] == "BULLISH":
                    continue

                score, direction = compute_score(tf15, tf1h, tf4h)
                if score < mem.get("min_score", MIN_SCORE):
                    continue

                log(mem, f"{symbol} quant pass → Score {score} | {direction}")

                schema1 = {
                    "type": "object",
                    "properties": {
                        "direction": {"type": "string", "enum": ["MULTUP", "MULTDOWN", "HOLD"]},
                        "thesis": {"type": "string"},
                        "invalidation": {"type": "string"}
                    },
                    "required": ["direction", "thesis", "invalidation"]
                }

                call1 = await gemini_call(session,
                    "You are a disciplined quant analyst. Only recommend MULTUP or MULTDOWN when multi-timeframe confluence is strong and regime quality is high. Clearly state where the idea is invalidated. Prefer HOLD.",
                    {"symbol": symbol, "score": score, "tf15": tf15, "tf1h": tf1h, "tf4h": tf4h},
                    schema1)

                if not call1 or call1.get("direction") not in ("MULTUP", "MULTDOWN"):
                    continue

                schema2 = {
                    "type": "object",
                    "properties": {
                        "approve": {"type": "boolean"},
                        "confidence": {"type": "integer"},
                        "reason": {"type": "string"}
                    },
                    "required": ["approve", "confidence", "reason"]
                }

                call2 = await gemini_call(session,
                    "You are Chief Risk Officer protecting a small account. Your default answer is REJECT. Approve only if the setup is exceptionally clean, risk is tightly controlled, and all rules are respected. Be extremely conservative.",
                    {"symbol": symbol, "score": score, "analyst": call1, "rules": mem["learned_rules"]},
                    schema2)

                if not call2 or not call2.get("approve") or call2.get("confidence", 0) < 82:
                    log(mem, f"{symbol} vetoed by Risk Officer")
                    continue

                risk_pct = RISK_PER_TRADE_PCT
                if mem["consecutive_losses"] >= 1:
                    risk_pct *= 0.6

                stake = max(1.0, min(8.0, round(balance * risk_pct, 2)))
                sl = round(stake * 0.32, 2)
                tp = round(stake * 0.58, 2)

                mult = 35 if is_crypto else 80
                if tf15["efficiency"] < 0.52 or tf15["adx"] < 26:
                    mult = mult // 2

                p_win = call2["confidence"] / 100.0
                expected = (p_win * tp) - ((1 - p_win) * sl)
                if expected < 0.15:
                    log(mem, f"{symbol} rejected on low EV")
                    continue

                prop = await api.proposal({
                    "proposal": 1,
                    "amount": stake,
                    "basis": "stake",
                    "contract_type": call1["direction"],
                    "currency": "USD",
                    "symbol": symbol,
                    "multiplier": mult,
                    "limit_order": {"stop_loss": sl, "take_profit": tp}
                })

                p = prop.get("proposal", {})
                if not p.get("id"):
                    continue

                buy = await api.buy({"buy": p["id"], "price": stake})
                cid = str(buy["buy"]["contract_id"])

                mem["open_meta"][cid] = {"symbol": symbol}
                mem["daily_trades"][today] = mem["daily_trades"].get(today, 0) + 1

                # Store full debate
                mem.setdefault("agent_debates", []).append({
                    "time": datetime.datetime.now(timezone.utc).isoformat(),
                    "symbol": symbol,
                    "score": score,
                    "direction": call1["direction"],
                    "quant": call1,
                    "risk": call2
                })

                log(mem, f"EXECUTED {call1['direction']} {symbol} | ${stake} @ {mult}x | Score {score}")

                # Rich Telegram message
                await send_tg(session, f"""⚔️ *WAR ROOM — TRADE OPENED*

`{symbol}` → *{call1['direction']}*
Score: `{score}/100` | Confidence: `{call2['confidence']}%`
Stake: `${stake}` | Multiplier: `{mult}x`
SL: `${sl}` | TP: `${tp}`

📊 *Quant Analyst*
{call1.get('thesis', '')[:300]}

⚖️ *Risk Officer*
{call2.get('reason', '')[:250]}

Invalidation: _{call1.get('invalidation', 'N/A')}_

Balance: `${balance:.2f}`""")
                break

        except Exception as e:
            log(mem, f"ERROR: {str(e)[:180]}")
            traceback.print_exc()
        finally:
            save_memory(mem)
            try:
                await api.disconnect()
            except Exception:
                pass
            try:
                await api.clear()
            except Exception:
                pass

if __name__ == "__main__":
    asyncio.run(run_cycle())
    os._exit(0)
