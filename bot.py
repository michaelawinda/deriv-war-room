#!/usr/bin/env python3
"""
Deriv War Room Bot - Active Multipliers (v2)
Synthetics + BTC | Overnight capable | Adaptive learning | Less cautious
Uses api.derivws.com PAT + OTP WebSocket flow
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

# ====================== SECRETS ======================
DERIV_APP_ID = os.environ.get("DERIV_APP_ID", "")
DERIV_TOKEN = os.environ.get("DERIV_DEMO_TOKEN") or os.environ.get("DERIV_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Primary symbols: synthetics for 24/7 + one crypto
SYMBOLS = ["R_75", "R_100", "cryBTCUSD"]

MEMORY_FILE = "brain_memory.json"

# ===== RISK & ACTIVITY PARAMETERS (more active, still protected) =====
FIXED_STAKE = 1.00          # Deriv Multipliers require at least $1.00
MAX_STAKE = 2.00
RISK_PER_TRADE_PCT = 0.015  # fallback if balance grows
MAX_DAILY_LOSS_PCT = 0.05
MAX_CONSECUTIVE_LOSSES = 4
COOLDOWN_MINUTES = 20
MAX_HOLD_HOURS = 3.0
MAX_TRADES_PER_DAY = 15
MAX_OPEN_POSITIONS = 3
MIN_EFFICIENCY = 0.32
MIN_ADX = 16
BASE_MIN_SCORE = 64
GEMINI_MODEL = "gemini-3.8-flash"

# ====================== NEW DERIV CLIENT (api.derivws.com + OTP) ======================
class DerivClient:
    """Modern Deriv API client using PAT + OTP WebSocket (2026)."""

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

        # 1. List accounts and select Demo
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
            raise RuntimeError(f"SAFETY STOP: No demo account found. Accounts returned: {accounts}")
        self.demo_account = demo
        acc_id = demo["account_id"]

        # 2. Request one-time WebSocket URL
        async with self.session.post(
            f"{self.base}/accounts/{acc_id}/otp", headers=headers, timeout=15
        ) as r:
            text = await r.text()
            if r.status not in (200, 201):
                raise RuntimeError(f"OTP request failed ({r.status}): {text}")
            otp_data = await r.json()
            ws_url = otp_data.get("data", {}).get("url")
            if not ws_url:
                raise RuntimeError(f"No WebSocket URL in OTP response: {otp_data}")

        # 3. Connect to the OTP WebSocket
        self.ws = await asyncio.wait_for(
            self.session.ws_connect(ws_url, heartbeat=20),
            timeout=15,
        )

    async def send(self, payload: dict, timeout: float = 15.0) -> dict:
        if not self.ws or self.ws.closed:
            raise RuntimeError("WebSocket is not connected")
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

    async def authorize(self, token: str):
        # Already authenticated via OTP – return demo account info
        return {
            "authorize": {
                "is_virtual": 1,
                "loginid": self.demo_account.get("account_id", "DEMO"),
                "balance": float(self.demo_account.get("balance", 0)),
            }
        }

    async def balance(self, p: dict):
        return await self.send(p)

    async def statement(self, p: dict):
        return await self.send(p)

    async def portfolio(self, p: dict):
        return await self.send(p)

    async def proposal_open_contract(self, p: dict):
        return await self.send(p)

    async def sell(self, p: dict):
        return await self.send(p)

    async def ticks_history(self, p: dict):
        return await self.send(p)

    async def proposal(self, p: dict):
        payload = dict(p)
        if "symbol" in payload and "underlying_symbol" not in payload:
            payload["underlying_symbol"] = payload.pop("symbol")
        try:
            return await self.send(payload)
        except RuntimeError as e:
            if "underlying_symbol" in str(e) and "underlying_symbol" in payload:
                fallback = dict(payload)
                fallback["symbol"] = fallback.pop("underlying_symbol")
                return await self.send(fallback)
            raise

    async def buy(self, p: dict):
        return await self.send(p)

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
        "daily_trades": {},
        "min_score": BASE_MIN_SCORE,
        "asset_stats": {s: {"wins": 0, "losses": 0, "net": 0.0} for s in SYMBOLS},
        "learned_rules": [
            "Prefer symbols with positive recent expectancy",
            "Raise min_score after losses, lower after wins",
            "Avoid trading against strong short-term momentum",
        ],
        "recent_logs": [],
        "agent_debates": [],
        "closed_trades": [],
    }
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE) as f:
                data = json.load(f)
            for k, v in default.items():
                data.setdefault(k, v)
            # Ensure all current symbols exist in stats
            for s in SYMBOLS:
                data["asset_stats"].setdefault(s, {"wins": 0, "losses": 0, "net": 0.0})
            return data
        except Exception:
            pass
    return default

def save_memory(mem: dict):
    mem["recent_logs"] = mem.get("recent_logs", [])[-80:]
    mem["agent_debates"] = mem.get("agent_debates", [])[-30:]
    mem["closed_trades"] = mem.get("closed_trades", [])[-50:]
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
        print("Telegram skipped: missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID", flush=True)
        return
    url = f"https://telegram.org{TG_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": text[:4090],
        "disable_web_page_preview": True,
    }
    for attempt in range(1, 3):
        try:
            async with session.post(
                url,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 200:
                    print("Telegram message sent successfully", flush=True)
                    return
                print(f"Telegram error {resp.status} (attempt {attempt}): {await resp.text()}", flush=True)
        except Exception as e:
            print(f"Telegram exception (attempt {attempt}, {type(e).__name__}): {repr(e)}", flush=True)
        await asyncio.sleep(1.5)

# ====================== HELPERS ======================
def is_forex_session_good() -> bool:
    # Kept only as fallback; primary symbols are synthetics
    now = datetime.datetime.now(timezone.utc)
    wd = now.weekday()
    if wd == 5 or (wd == 4 and now.hour >= 21) or (wd == 6 and now.hour < 21):
        return False
    return 7 <= now.hour <= 17

async def is_btc_dumping(api: DerivClient) -> bool:
    try:
        h4 = await api.ticks_history(
            {
                "ticks_history": "cryBTCUSD",
                "count": 3,
                "end": "latest",
                "granularity": 14400,
                "style": "candles",
                "adjust_start_time": 1,
            }
        )
        c = h4.get("candles", [])
        if len(c) >= 2:
            chg = ((float(c[-1]["close"]) - float(c[-2]["open"])) / float(c[-2]["open"])) * 100
            return chg <= -2.8
    except Exception:
        pass
    return False

def analyze(candles: list) -> dict:
    """Pure pandas implementation (no pandas_ta)."""
    if not candles or len(candles) < 20:
        return {"close": 0, "rsi": 50, "trend": "MIXED", "adx": 0, "efficiency": 0}

    df = pd.DataFrame(candles)
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)

    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()

    delta = df["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)

    plus_dm = df["high"].diff().clip(lower=0)
    minus_dm = (-df["low"].diff()).clip(lower=0)
    plus_dm = plus_dm.where(plus_dm > minus_dm, 0.0)
    minus_dm = minus_dm.where(minus_dm > plus_dm, 0.0)

    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    plus_di = 100 * (plus_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx_val = dx.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]

    latest = df.iloc[-1]
    net = abs(df["close"].iloc[-1] - df["close"].iloc[-15])
    vol = df["close"].diff().abs().tail(14).sum()
    efficiency = float(net / vol) if vol > 0 else 0.0

    if latest["ema9"] > latest["ema21"] > latest["ema50"]:
        trend = "BULLISH"
    elif latest["ema9"] < latest["ema21"] < latest["ema50"]:
        trend = "BEARISH"
    else:
        trend = "MIXED"

    return {
        "close": round(float(latest["close"]), 5),
        "rsi": round(float(latest["rsi"]), 1),
        "trend": trend,
        "adx": round(float(adx_val), 1),
        "efficiency": round(efficiency, 3),
    }

def compute_score(tf15: dict, tf1h: dict, tf4h: dict, mem: dict, symbol: str) -> Tuple[int, str]:
    """Looser multi-timeframe scoring + asset bias."""
    direction = tf15["trend"]
    if direction == "MIXED":
        return 0, "MIXED"

    # Soft alignment: 15m and 1h must agree; 4h is a bonus, not a hard requirement
    if tf1h["trend"] != direction:
        return 0, "NO_1H_ALIGN"

    if tf15["efficiency"] < MIN_EFFICIENCY or tf15["adx"] < MIN_ADX:
        return 0, "WEAK_REGIME"

    score = 40

    # ADX contribution
    if tf15["adx"] >= 26:
        score += 22
    elif tf15["adx"] >= 18:
        score += 14
    elif tf15["adx"] >= 16:
        score += 8

    # Efficiency
    if tf15["efficiency"] >= 0.50:
        score += 18
    elif tf15["efficiency"] >= 0.38:
        score += 12
    elif tf15["efficiency"] >= 0.32:
        score += 7

    # RSI sweet zone
    if 38 <= tf15["rsi"] <= 65:
        score += 10

    # 4h bonus
    if tf4h["trend"] == direction:
        score += 12
    elif tf4h["trend"] == "MIXED":
        score += 3

    # Asset historical bias (simple learning)
    stats = mem.get("asset_stats", {}).get(symbol, {})
    wins = stats.get("wins", 0)
    losses = stats.get("losses", 0)
    total = wins + losses
    if total >= 4:
        win_rate = wins / total
        if win_rate >= 0.58:
            score += 8
        elif win_rate <= 0.38:
            score -= 10

    return min(100, max(0, score)), direction

async def gemini_call(session: aiohttp.ClientSession, system: str, user_data: dict, schema: dict) -> Optional[dict]:
    # 1. Primary: Fast Groq inference (openai/gpt-oss-120b)
    if GROQ_API_KEY:
        groq_url = "".join(["https://", "api.groq", ".com/openai/v1/chat/completions"])
        required_keys = list(schema.get("properties", {}).keys())
        groq_body = {
            "model": "openai/gpt-oss-120b",
            "temperature": 0.15,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": f"{system} Output strict JSON with keys: {required_keys}."
                },
                {
                    "role": "user",
                    "content": json.dumps(user_data, indent=2)
                }
            ]
        }
        try:
            async with session.post(
                groq_url,
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json=groq_body,
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    raw = data["choices"][0]["message"]["content"].strip()
                    return json.loads(raw)
                print(f"Groq HTTP {resp.status}: {(await resp.text())[:160]}, falling back to Gemini...", flush=True)
        except Exception as e:
            print(f"Groq exception: {type(e).__name__} {e}, falling back to Gemini...", flush=True)

    # 2. Backup: Gemini (6s timeout)
    if GEMINI_API_KEY:
        url = "".join([
            "https://",
            "generativelanguage.googleapis",
            ".com/v1beta/models/",
            GEMINI_MODEL,
            ":generateContent?key=",
            GEMINI_API_KEY,
        ])
        body = {
            "contents": [{"role": "user", "parts": [{"text": f"{system}\nRespond ONLY with valid JSON.\n\n{json.dumps(user_data, indent=2)}"}]}],
            "generationConfig": {
                "temperature": 0.15,
                "response_mime_type": "application/json",
                "response_schema": schema,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        try:
            async with session.post(url, json=body, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    raw = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    return json.loads(raw)
                print(f"Gemini HTTP {resp.status}", flush=True)
        except Exception as e:
            print(f"Gemini {type(e).__name__}", flush=True)

    return None
    
def update_after_close(mem: dict, symbol: str, profit: float):
    """Simple learning: update stats and adapt min_score."""
    stats = mem["asset_stats"].setdefault(symbol, {"wins": 0, "losses": 0, "net": 0.0})
    stats["net"] = round(stats["net"] + profit, 2)

    if profit > 0:
        stats["wins"] += 1
        mem["consecutive_losses"] = 0
        # Slightly lower the bar after wins
        mem["min_score"] = max(58, mem.get("min_score", BASE_MIN_SCORE) - 2)
    else:
        stats["losses"] += 1
        mem["consecutive_losses"] = mem.get("consecutive_losses", 0) + 1
        mem["last_loss_utc"] = datetime.datetime.now(timezone.utc).isoformat()
        # Raise the bar after losses
        mem["min_score"] = min(78, mem.get("min_score", BASE_MIN_SCORE) + 3)

    mem.setdefault("closed_trades", []).append({
        "time": datetime.datetime.now(timezone.utc).isoformat(),
        "symbol": symbol,
        "profit": round(profit, 2),
    })

# ====================== MAIN ======================
async def run_cycle():
    mem = load_memory()
    if not DERIV_TOKEN:
        print("Missing DERIV_DEMO_TOKEN", flush=True)
        return
    if not DERIV_APP_ID:
        print("Missing DERIV_APP_ID", flush=True)
        return

    api = None
    connector = aiohttp.TCPConnector(family=2)  # Force IPv4 for fast Telegram & Deriv connections
    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            api = DerivClient(session, DERIV_APP_ID)
            await api.connect()

            # Authorize + Demo safety
            auth = await api.authorize(DERIV_TOKEN)
            auth_info = auth.get("authorize", {})
            if not auth_info.get("is_virtual"):
                raise RuntimeError(
                    f"SAFETY STOP: Token belongs to REAL account {auth_info.get('loginid')}. "
                    "Generate the token while switched to Demo."
                )

            log(
                mem,
                f"Connected to DEMO account {auth_info.get('loginid')} | "
                f"Balance: ${float(auth_info.get('balance', 0)):.2f}",
            )

            # ---------- Protection gates ----------
            if mem.get("consecutive_losses", 0) >= MAX_CONSECUTIVE_LOSSES:
                log(mem, "Max consecutive losses → resting")
                await send_tg(session, "🛑 *War Room paused*\nMax consecutive losses reached. Resting.")
                return

            if mem.get("last_loss_utc"):
                try:
                    mins = (
                        datetime.datetime.now(timezone.utc)
                        - datetime.datetime.fromisoformat(mem["last_loss_utc"])
                    ).total_seconds() / 60
                    if mins < COOLDOWN_MINUTES:
                        log(mem, f"COOLDOWN active ({int(COOLDOWN_MINUTES - mins)}m left)")
                        return
                except Exception:
                    pass

            bal_res = await api.balance({"balance": 1})
            balance = float(bal_res.get("balance", {}).get("balance", auth_info.get("balance", 0)))
            daily_cap = max(0.8, balance * MAX_DAILY_LOSS_PCT)

            today = datetime.datetime.now(timezone.utc).strftime("%Y-%m-%d")
            today_start = int(
                datetime.datetime.now(timezone.utc).replace(hour=0, minute=0, second=0).timestamp()
            )

            # Count today's bot trades
            if mem["daily_trades"].get(today, 0) >= MAX_TRADES_PER_DAY:
                log(mem, "Max trades for today reached")
                return

            # Manage ALL open positions + learning
            port = await api.portfolio({"portfolio": 1})
            opens = port.get("portfolio", {}).get("contracts", [])
            open_symbols = set()

            for c in opens:
                cid = str(c["contract_id"])
                sym = mem.get("open_meta", {}).get(cid, {}).get("symbol") or c.get("symbol") or "unknown"
                open_symbols.add(sym)

                poc = await api.proposal_open_contract(
                    {"proposal_open_contract": 1, "contract_id": int(cid)}
                )
                info = poc.get("proposal_open_contract", {})
                profit = float(info.get("profit", 0))
                start = int(info.get("date_start", 0))
                hours_open = (datetime.datetime.now(timezone.utc).timestamp() - start) / 3600

                # Time exit per contract
                if hours_open >= MAX_HOLD_HOURS:
                    await api.sell({"sell": int(cid), "price": 0})
                    update_after_close(mem, sym, profit)
                    open_symbols.discard(sym)
                    log(mem, f"Time exit {sym} ({cid}) after {hours_open:.1f}h | P&L ${profit:+.2f}")
                    await send_tg(
                        session,
                        f"⏰ Time exit ({sym})\nHeld {hours_open:.1f}h\nP&L: ${profit:+.2f}",
                    )

            # Check capacity & balance before scanning for new trades
            if len(open_symbols) >= MAX_OPEN_POSITIONS:
                log(mem, f"Max concurrent positions open ({len(open_symbols)}/{MAX_OPEN_POSITIONS}) → holding")
                return

            if balance < MAX_STAKE * 2:
                log(mem, f"Insufficient free balance (${balance:.2f}) for new positions")
                return

            # Simple BTC dump filter only for crypto
            btc_dump = await is_btc_dumping(api)

            for symbol in SYMBOLS:
                if symbol in open_symbols:
                    log(mem, f"{symbol}: Position already open → skipping duplicate entry")
                    continue

                is_crypto = symbol.startswith("cry")
                is_synthetic = symbol.startswith("R_")

                if is_crypto and btc_dump:
                    continue

                # Soft session filter only for non-synthetics
                if not is_synthetic and not is_crypto and not is_forex_session_good():
                    continue

                h15, h1, h4 = await asyncio.gather(
                    api.ticks_history(
                        {
                            "ticks_history": symbol,
                            "count": 55,
                            "end": "latest",
                            "granularity": 900,
                            "style": "candles",
                            "adjust_start_time": 1,
                        }
                    ),
                    api.ticks_history(
                        {
                            "ticks_history": symbol,
                            "count": 50,
                            "end": "latest",
                            "granularity": 3600,
                            "style": "candles",
                            "adjust_start_time": 1,
                        }
                    ),
                    api.ticks_history(
                        {
                            "ticks_history": symbol,
                            "count": 40,
                            "end": "latest",
                            "granularity": 14400,
                            "style": "candles",
                            "adjust_start_time": 1,
                        }
                    ),
                )

                tf15 = analyze(h15.get("candles", []))
                tf1h = analyze(h1.get("candles", []))
                tf4h = analyze(h4.get("candles", []))

                score, direction = compute_score(tf15, tf1h, tf4h, mem, symbol)
                current_min = mem.get("min_score", BASE_MIN_SCORE)

                log(
                    mem,
                    f"{symbol}: Score {score}/{current_min} ({direction}) | "
                    f"15m {tf15['trend']} ADX {tf15['adx']} Eff {tf15['efficiency']} RSI {tf15['rsi']}"
                )

                if score < current_min:
                    continue

                log(mem, f"{symbol} quant pass → Score {score} | {direction}")

                # Quant Analyst (more willing to call direction)
                schema1 = {
                    "type": "object",
                    "properties": {
                        "direction": {"type": "string", "enum": ["MULTUP", "MULTDOWN", "HOLD"]},
                        "thesis": {"type": "string"},
                        "invalidation": {"type": "string"},
                    },
                    "required": ["direction", "thesis", "invalidation"],
                }
                call1 = await gemini_call(
                    session,
                    "You are an active quant. Recommend MULTUP or MULTDOWN when 15m+1h agree and regime is acceptable. Prefer action over HOLD when score is solid. State clear invalidation.",
                    {
                        "symbol": symbol,
                        "score": score,
                        "tf15": tf15,
                        "tf1h": tf1h,
                        "tf4h": tf4h,
                        "asset_stats": mem.get("asset_stats", {}).get(symbol, {}),
                    },
                    schema1,
                )
                if not call1 or call1.get("direction") not in ("MULTUP", "MULTDOWN"):
                    reason = call1.get("thesis", "API/None response") if call1 else "API returned None (check GROQ_API_KEY / GEMINI_API_KEY)"
                    log(mem, f"{symbol} Quant Analyst chose HOLD: {reason[:120]}")
                    continue

                # Risk Officer (much less veto-happy)
                schema2 = {
                    "type": "object",
                    "properties": {
                        "approve": {"type": "boolean"},
                        "confidence": {"type": "integer"},
                        "reason": {"type": "string"},
                    },
                    "required": ["approve", "confidence", "reason"],
                }
                call2 = await gemini_call(
                    session,
                    "You are a practical Risk Officer for a small aggressive account. Approve clean directional setups with score >= 64 and reasonable risk. Default is mild approval bias when conditions look decent. Reject only clear garbage. Return confidence as an integer from 0 to 100 (e.g. 85, not 0.85).",
                    {
                        "symbol": symbol,
                        "score": score,
                        "analyst": call1,
                        "rules": mem.get("learned_rules", []),
                        "consecutive_losses": mem.get("consecutive_losses", 0),
                    },
                    schema2,
                )
                conf = call2.get("confidence", 0) if call2 else 0
                if isinstance(conf, (int, float)) and 0 < conf <= 1:
                    conf = int(conf * 100)

                if not call2 or not call2.get("approve") or conf < 66:
                    reason = call2.get("reason", "no reason") if call2 else "no response"
                    log(mem, f"{symbol} vetoed by Risk Officer (approve={call2.get('approve') if call2 else 'n/a'}, conf={conf}, reason={reason})")
                    continue

                # Stake sizing – fixed small for tiny accounts
                stake = FIXED_STAKE
                if balance > 8:
                    stake = min(MAX_STAKE, max(FIXED_STAKE, round(balance * RISK_PER_TRADE_PCT, 2)))
                stake = max(1.00, min(MAX_STAKE, stake))

                sl = round(stake * 0.38, 2)
                tp = round(stake * 0.62, 2)

                # Multiplier: moderate for synthetics, higher for crypto when strong
                if is_synthetic:
                    mult = 40 if score >= 72 else 25
                else:
                    mult = 50 if score >= 75 else 30

                if tf15["efficiency"] < 0.40 or tf15["adx"] < 20:
                    mult = max(15, mult // 2)

                prop = await api.proposal(
                    {
                        "proposal": 1,
                        "amount": stake,
                        "basis": "stake",
                        "contract_type": call1["direction"],
                        "currency": "USD",
                        "symbol": symbol,
                        "multiplier": mult,
                        "limit_order": {"stop_loss": sl, "take_profit": tp},
                    }
                )
                p = prop.get("proposal", {})
                if not p.get("id"):
                    log(mem, f"{symbol} proposal failed")
                    continue

                buy = await api.buy({"buy": p["id"], "price": stake})
                cid = str(buy["buy"]["contract_id"])
                mem["open_meta"][cid] = {"symbol": symbol, "direction": call1["direction"]}
                mem["daily_trades"][today] = mem["daily_trades"].get(today, 0) + 1

                mem.setdefault("agent_debates", []).append(
                    {
                        "time": datetime.datetime.now(timezone.utc).isoformat(),
                        "symbol": symbol,
                        "score": score,
                        "direction": call1["direction"],
                        "quant": call1,
                        "risk": call2,
                    }
                )

                log(mem, f"EXECUTED {call1['direction']} {symbol} | ${stake} @ {mult}x | Score {score}")
                await send_tg(
                    session,
                    f"""⚔️ *WAR ROOM — TRADE OPENED*
{symbol} → *{call1['direction']}*
Score: {score}/100 | Confidence: {conf}%
Stake: ${stake} | Multiplier: {mult}x
SL: ${sl} | TP: ${tp}

📊 *Quant*
{call1.get('thesis', '')[:280]}

⚖️ *Risk*
{call2.get('reason', '')[:220]}

Invalidation: {call1.get('invalidation', 'N/A')}
Balance: ${balance:.2f}""",
                )
                break  # one new trade per cycle

    except Exception as e:
        log(mem, f"ERROR: {str(e)[:180]}")
        traceback.print_exc()
    finally:
        save_memory(mem)
        if api:
            try:
                await api.clear()
            except Exception:
                pass
        print("Bot finished – forcing exit", flush=True)
        os._exit(0)

if __name__ == "__main__":
    try:
        asyncio.run(run_cycle())
    except Exception:
        pass
    os._exit(0)
