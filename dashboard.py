import streamlit as st
import json
import os
import asyncio
import aiohttp
from datetime import datetime, timezone
from streamlit_autorefresh import st_autorefresh

st.set_page_config(
    page_title="DERIV WAR ROOM v4 GROWTH",
    page_icon="⚔️",
    layout="centered",
    initial_sidebar_state="collapsed"
)

st_autorefresh(interval=25 * 1000, key="refresh")

MEMORY_FILE = "brain_memory.json"
GITHUB_RAW_MEM = "".join([
    "https://raw.githubusercontent.com/",
    "michaelawinda/deriv-war-room/main/brain_memory.json"
])

@st.cache_data(ttl=20)
def load_mem():
    try:
        import urllib.request
        with urllib.request.urlopen(f"{GITHUB_RAW_MEM}?t={int(datetime.now().timestamp())}", timeout=6) as r:
            if r.status == 200:
                return json.loads(r.read().decode("utf-8"))
    except Exception:
        pass
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


@st.cache_data(ttl=30)
def get_live_deriv():
    token = st.secrets.get("DERIV_DEMO_TOKEN") or st.secrets.get("DERIV_TOKEN")
    app_id = st.secrets.get("DERIV_APP_ID", "")
    if not token or not app_id:
        return None, [], "No token / App ID"

    async def _fetch():
        base_http = "https://api.derivws.com/trading/v1/options"
        headers = {
            "Authorization": f"Bearer {token}",
            "Deriv-App-ID": str(app_id),
            "Content-Type": "application/json"
        }
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base_http}/accounts", headers=headers, timeout=12) as r:
                if r.status != 200:
                    return None, [], f"HTTP {r.status}"
                accounts = (await r.json()).get("data", [])

            demo = next(
                (a for a in accounts if a.get("account_type") == "demo"
                 or str(a.get("account_id", "")).upper().startswith(("VRT", "DOT", "VRTC"))),
                None
            )
            if not demo:
                return None, [], "No demo account"

            acc_id = demo["account_id"]
            async with session.post(f"{base_http}/accounts/{acc_id}/otp", headers=headers, timeout=12) as r:
                if r.status not in (200, 201):
                    return float(demo.get("balance", 0)), [], None
                ws_url = (await r.json())["data"]["url"]

            async with session.ws_connect(ws_url, timeout=12) as ws:
                await ws.send_json({"balance": 1, "req_id": 1})
                bal_msg = await asyncio.wait_for(ws.receive_json(), timeout=10)
                balance = float(bal_msg.get("balance", {}).get("balance", demo.get("balance", 0)))

                await ws.send_json({"portfolio": 1, "req_id": 2})
                port_msg = await asyncio.wait_for(ws.receive_json(), timeout=10)
                contracts = port_msg.get("portfolio", {}).get("contracts", [])
                return balance, contracts, None

    try:
        return asyncio.run(_fetch())
    except Exception as e:
        return None, [], str(e)


mem = load_mem()
live_balance, live_contracts, live_error = get_live_deriv()

stats = mem.get("asset_stats", {})
total_wins = stats.get("wins", 0)
total_losses = stats.get("losses", 0)
total_trades = total_wins + total_losses
win_rate = int((total_wins / total_trades) * 100) if total_trades > 0 else 0
net_pnl = float(stats.get("net", 0.0))
bal_str = f"${live_balance:,.2f}" if live_balance is not None else "—"
is_active = mem.get("consecutive_losses", 0) < 3
min_score = mem.get("min_score", 58)
consec_wins = mem.get("consecutive_wins", 0)
consec_losses = mem.get("consecutive_losses", 0)
today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
trades_today = mem.get("daily_trades", {}).get(today_str, 0)
start_bal = mem.get("starting_balance")
growth_pct = 0.0
if start_bal and live_balance is not None and start_bal > 0:
    growth_pct = ((live_balance - start_bal) / start_bal) * 100

# Dynamic stake estimate (mirrors bot logic)
RISK_PCT = 0.012
MIN_STAKE = 0.35
MAX_STAKE = 25.0
ANTI_BOOST = 0.25
est_stake = MIN_STAKE
if live_balance is not None:
    base = max(MIN_STAKE, min(MAX_STAKE, live_balance * RISK_PCT))
    if consec_wins > 0:
        boost = 1.0 + min(consec_wins, 4) * ANTI_BOOST
        base = min(MAX_STAKE, base * boost)
    est_stake = round(max(MIN_STAKE, base), 2)

day_start = mem.get("daily_start_balance", {}).get(today_str)
day_pnl_pct = 0.0
if day_start and live_balance is not None and day_start > 0:
    day_pnl_pct = ((live_balance - day_start) / day_start) * 100

st.markdown("""
<style>
    .stApp { background-color: #0b0d10; color: #f1f5f9; font-family: 'Inter', sans-serif; }
    header[data-testid="stHeader"] { display: none; }
    .block-container { max-width: 520px !important; padding: 1rem 0.9rem 3rem 0.9rem !important; }
    .top-pill-bar { display: flex; justify-content: center; margin-bottom: 14px; }
    .top-pill {
        background: #171a21; border: 1px solid #262b36; border-radius: 999px;
        padding: 6px 16px; font-size: 13px; font-weight: 700;
        display: inline-flex; align-items: center; gap: 10px;
    }
    .pill-pos { color: #22c55e; }
    .pill-neg { color: #ef4444; }
    .hero-card {
        background: linear-gradient(145deg, #161920 0%, #111318 100%);
        border: 1px solid #252a34; border-radius: 22px; padding: 20px;
        margin-bottom: 14px; box-shadow: 0 12px 30px rgba(0,0,0,0.45);
    }
    .hero-header { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 14px; }
    .bot-title { font-size: 20px; font-weight: 800; margin: 0; }
    .terminal-badge {
        display: inline-block; background: #d97742; color: #0b0d10;
        font-size: 10px; font-weight: 800; padding: 2px 8px; border-radius: 5px; margin-top: 4px;
    }
    .live-pill {
        background: rgba(34, 197, 94, 0.12); border: 1px solid rgba(34, 197, 94, 0.35);
        color: #22c55e; font-size: 11px; font-weight: 700; padding: 4px 10px; border-radius: 999px;
    }
    .live-pill.paused {
        background: rgba(239, 68, 68, 0.12); border-color: rgba(239, 68, 68, 0.35); color: #f87171;
    }
    .bal-label { font-size: 11px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.6px; }
    .bal-amount { font-size: 40px; font-weight: 800; color: #22c55e; line-height: 1.1; margin: 4px 0 8px 0; }
    .bal-sub { font-size: 12px; color: #94a3b8; display: flex; flex-wrap: wrap; gap: 10px; }
    .win-badge { background: #232730; color: #e2e8f0; padding: 2px 8px; border-radius: 6px; font-weight: 700; }
    .section-card {
        background: #14171d; border: 1px solid #232832; border-radius: 18px;
        padding: 16px; margin-bottom: 14px;
    }
    .section-header {
        display: flex; justify-content: space-between; align-items: center;
        font-size: 13px; font-weight: 700; margin-bottom: 10px;
    }
    .trade-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
    .mini-card {
        background: #1a1e26; border: 1px solid #282e3a; border-left: 3px solid #22c55e;
        border-radius: 12px; padding: 10px 9px;
    }
    .mini-card.warn { border-left-color: #ef4444; }
    .mini-sym { font-size: 11px; font-weight: 700; color: #e2e8f0; margin-bottom: 4px; }
    .mini-pct { font-size: 16px; font-weight: 800; color: #22c55e; }
    .mini-pct.warn { color: #f87171; }
    .mini-pnl { font-size: 10px; color: #94a3b8; font-family: monospace; }
    .chat-wrap { background: #14171d; border: 1px solid #232832; border-radius: 18px; padding: 14px; }
    .chat-bubble {
        background: #1c2029; border-left: 3px solid #f97316; border-radius: 10px;
        padding: 8px 11px; margin-bottom: 8px; font-family: monospace;
        font-size: 11.5px; color: #e2e8f0; line-height: 1.4;
    }
</style>
""", unsafe_allow_html=True)

pnl_cls = "pill-pos" if net_pnl >= 0 else "pill-neg"
st.markdown(
    f'<div class="top-pill-bar"><div class="top-pill">'
    f'<span>⚔️ WAR ROOM v4 GROWTH</span>'
    f'<span class="{pnl_cls}">{"+" if net_pnl >= 0 else ""}${net_pnl:.2f}</span>'
    f'</div></div>',
    unsafe_allow_html=True
)

status_text = "● LIVE (3m)" if is_active else "● PAUSED"
pill_cls = "live-pill" if is_active else "live-pill paused"
pnl_color = "#22c55e" if net_pnl >= 0 else "#f87171"
growth_color = "#22c55e" if growth_pct >= 0 else "#f87171"
day_color = "#22c55e" if day_pnl_pct >= 0 else "#f87171"

st.markdown(
    f'<div class="hero-card">'
    f'<div class="hero-header">'
    f'<div><div class="bot-title">War Room Bot v4</div>'
    f'<div class="terminal-badge">R_50 • 5m RISE/FALL • DYNAMIC STAKE</div></div>'
    f'<div class="{pill_cls}">{status_text}</div>'
    f'</div>'
    f'<div class="bal-label">DEMO BALANCE • {len(live_contracts)} OPEN</div>'
    f'<div class="bal-amount">{bal_str}</div>'
    f'<div class="bal-sub">'
    f'<span style="color:{pnl_color};font-weight:700;">{"+" if net_pnl >= 0 else ""}${net_pnl:.2f}</span>'
    f'<span style="color:{growth_color};font-weight:700;">{growth_pct:+.1f}% overall</span>'
    f'<span style="color:{day_color};font-weight:700;">{day_pnl_pct:+.1f}% today</span>'
    f'<span>Gate ≥ {min_score}</span>'
    f'<span class="win-badge">{trades_today}/35 today • {win_rate}% win</span>'
    f'</div></div>',
    unsafe_allow_html=True
)

st.markdown(
    f'<div class="section-card">'
    f'<div class="section-header"><span>R_50 Performance</span><span style="color:#94a3b8;font-size:11px;">Growth Mode</span></div>'
    f'<div class="trade-grid">'
    f'<div class="mini-card"><div class="mini-sym">Wins / Losses</div>'
    f'<div class="mini-pct">{total_wins}W / {total_losses}L</div>'
    f'<div class="mini-pnl">Win rate {win_rate}%</div></div>'
    f'<div class="mini-card"><div class="mini-sym">Next Stake</div>'
    f'<div class="mini-pct">${est_stake:.2f}</div>'
    f'<div class="mini-pnl">1.2% bal + anti-MG</div></div>'
    f'<div class="mini-card"><div class="mini-sym">Win Streak</div>'
    f'<div class="mini-pct">{consec_wins}</div>'
    f'<div class="mini-pnl">Loss streak {consec_losses}</div></div>'
    f'<div class="mini-card {"warn" if net_pnl < 0 else ""}"><div class="mini-sym">Net P&L</div>'
    f'<div class="mini-pct {"warn" if net_pnl < 0 else ""}">{"+" if net_pnl >= 0 else ""}${net_pnl:.2f}</div>'
    f'<div class="mini-pnl">Since tracking</div></div>'
    f'</div></div>',
    unsafe_allow_html=True
)

closed = mem.get("closed_trades", [])[-6:][::-1]
if closed:
    items = []
    for ct in closed:
        p = float(ct.get("profit", 0))
        cls = "warn" if p < 0 else ""
        items.append(
            f'<div class="mini-card {cls}">'
            f'<div class="mini-sym">{ct.get("direction", "")}</div>'
            f'<div class="mini-pct {cls}">{"+" if p >= 0 else ""}${p:.2f}</div>'
            f'<div class="mini-pnl">{str(ct.get("time", ""))[11:16]} UTC</div>'
            f'</div>'
        )
    st.markdown(
        '<div class="section-card">'
        '<div class="section-header"><span>Recent Closed</span><span style="color:#94a3b8;font-size:11px;">Latest 6</span></div>'
        f'<div class="trade-grid">{"".join(items)}</div></div>',
        unsafe_allow_html=True
    )

logs = mem.get("recent_logs", [])[-8:][::-1]
bubbles = [
    f'<div class="chat-bubble" style="border-left-color:#22c55e;">'
    f'<b>🛡️ Growth Risk:</b> Dynamic 1.2% stake • Anti-martingale on wins • Gate ≥ {min_score} • '
    f'Daily +8% target / -6% stop • Max 3 losses in a row'
    f'</div>'
]
for line in logs:
    bubbles.append(f'<div class="chat-bubble">{line}</div>')

st.markdown(
    '<div class="chat-wrap">'
    '<div style="font-size:12px;font-weight:700;margin-bottom:10px;color:#cbd5e1;">🤖 War Room Live Feed</div>'
    f'{"".join(bubbles)}</div>',
    unsafe_allow_html=True
)

if live_error:
    st.caption(f"Sync note: {live_error}")
