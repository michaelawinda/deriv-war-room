import streamlit as st
import json
import os
import asyncio
import aiohttp
from datetime import datetime, timezone
from streamlit_autorefresh import st_autorefresh

st.set_page_config(
    page_title="DERIV WAR ROOM",
    page_icon="⚔️",
    layout="centered",
    initial_sidebar_state="collapsed"
)

st_autorefresh(interval=25 * 1000, key="refresh")

MEMORY_FILE = "brain_memory.json"
GITHUB_RAW_MEM = "".join([
    "https://githubusercontent.com",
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
    app_id = st.secrets.get("DERIV_APP_ID", "355AxuPGeksyIrMZf56N6")
    if not token:
        return None, [], "No token"

    async def _fetch():
        base_http = "".join(["https://", "api.derivws", ".com/trading/v1/options"])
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
                (a for a in accounts if a.get("account_type") == "demo" or str(a.get("account_id", "")).startswith(("VRT", "DOT"))),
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

# Calculate stats
stats = mem.get("asset_stats", {})
total_wins = sum(v.get("wins", 0) for v in stats.values())
total_losses = sum(v.get("losses", 0) for v in stats.values())
total_trades = total_wins + total_losses
win_rate = int((total_wins / total_trades) * 100) if total_trades > 0 else 100
net_pnl = sum(v.get("net", 0.0) for v in stats.values())
bal_str = f"${live_balance:,.2f}" if live_balance is not None else "$10,000.00"
is_active = mem.get("consecutive_losses", 0) < 2

# ========== CUSTOM BENTO CSS ==========
st.markdown("""
<style>
    @import url('https://googleapis.com');

    .stApp {
        background-color: #0b0d10;
        color: #f1f5f9;
        font-family: 'Inter', sans-serif;
    }
    header[data-testid="stHeader"] { display: none; }
    .block-container {
        max-width: 520px !important;
        padding: 1rem 0.9rem 3rem 0.9rem !important;
    }

    /* Top Pill Bar */
    .top-pill-bar {
        display: flex;
        justify-content: center;
        margin-bottom: 14px;
    }
    .top-pill {
        background: #171a21;
        border: 1px solid #262b36;
        border-radius: 999px;
        padding: 6px 16px;
        font-size: 13px;
        font-weight: 700;
        display: inline-flex;
        align-items: center;
        gap: 10px;
    }
    .pill-pos { color: #22c55e; }

    /* Hero Card */
    .hero-card {
        background: linear-gradient(145deg, #161920 0%, #111318 100%);
        border: 1px solid #252a34;
        border-radius: 22px;
        padding: 20px;
        margin-bottom: 14px;
        box-shadow: 0 12px 30px rgba(0,0,0,0.45);
    }
    .hero-header {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        margin-bottom: 14px;
    }
    .bot-title {
        font-size: 20px;
        font-weight: 800;
        letter-spacing: -0.3px;
        margin: 0;
    }
    .terminal-badge {
        display: inline-block;
        background: #d97742;
        color: #0b0d10;
        font-size: 10px;
        font-weight: 800;
        padding: 2px 8px;
        border-radius: 5px;
        margin-top: 4px;
        letter-spacing: 0.5px;
    }
    .live-pill {
        background: rgba(34, 197, 94, 0.12);
        border: 1px solid rgba(34, 197, 94, 0.35);
        color: #22c55e;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 999px;
    }
    .bal-label {
        font-size: 11px;
        color: #94a3b8;
        text-transform: uppercase;
        letter-spacing: 0.6px;
    }
    .bal-amount {
        font-size: 40px;
        font-weight: 800;
        color: #22c55e;
        line-height: 1.1;
        margin: 4px 0 8px 0;
        letter-spacing: -1px;
    }
    .bal-sub {
        font-size: 12px;
        color: #94a3b8;
        display: flex;
        align-items: center;
        gap: 10px;
    }
    .win-badge {
        background: #232730;
        color: #e2e8f0;
        padding: 2px 8px;
        border-radius: 6px;
        font-weight: 700;
    }

    /* Section Card */
    .section-card {
        background: #14171d;
        border: 1px solid #232832;
        border-radius: 18px;
        padding: 16px;
        margin-bottom: 14px;
    }
    .section-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: 13px;
        font-weight: 700;
        margin-bottom: 10px;
    }
    .seg-bar {
        display: flex;
        height: 8px;
        border-radius: 999px;
        overflow: hidden;
        gap: 3px;
        margin-bottom: 10px;
    }
    .seg-1 { flex: 4; background: #f97316; }
    .seg-2 { flex: 2.5; background: #eab308; }
    .seg-3 { flex: 2; background: #22c55e; }
    .seg-4 { flex: 1.5; background: #3b82f6; }

    .agent-legend {
        display: flex;
        justify-content: space-between;
        font-size: 11px;
        color: #94a3b8;
    }

    /* 3-Column Asset / Trade Grid */
    .trade-grid {
        display: grid;
        grid-template-columns: repeat(3, 1fr);
        gap: 8px;
    }
    .mini-card {
        background: #1a1e26;
        border: 1px solid #282e3a;
        border-left: 3px solid #22c55e;
        border-radius: 12px;
        padding: 10px 9px;
    }
    .mini-card.warn { border-left-color: #ef4444; }
    .mini-sym {
        font-size: 11px;
        font-weight: 700;
        color: #e2e8f0;
        margin-bottom: 4px;
    }
    .mini-pct {
        font-size: 16px;
        font-weight: 800;
        color: #22c55e;
    }
    .mini-pct.warn { color: #f87171; }
    .mini-pnl {
        font-size: 10px;
        color: #94a3b8;
        font-family: 'JetBrains Mono', monospace;
    }

    /* Chat Feed Bubbles */
    .chat-wrap {
        background: #14171d;
        border: 1px solid #232832;
        border-radius: 18px;
        padding: 14px;
    }
    .chat-bubble {
        background: #1c2029;
        border-left: 3px solid #f97316;
        border-radius: 10px;
        padding: 8px 11px;
        margin-bottom: 8px;
        font-family: 'JetBrains Mono', monospace;
        font-size: 11.5px;
        color: #e2e8f0;
        line-height: 1.4;
    }
    .chat-bubble.user {
        background: #2563eb;
        border-left: none;
        color: #ffffff;
        margin-left: 24px;
        font-family: 'Inter', sans-serif;
    }
</style>
""", unsafe_allow_html=True)

# ========== 1. TOP PILL ==========
st.markdown(f"""
<div class="top-pill-bar">
    <div class="top-pill">
        <span>⚔️ WAR ROOM</span>
        <span class="pill-pos">{'+' if net_pnl >= 0 else ''}${net_pnl:.2f}</span>
    </div>
</div>
""", unsafe_allow_html=True)

# ========== 2. HERO BALANCE CARD ==========
status_text = "● LIVE" if is_active else "● PAUSED"
st.markdown(f"""
<div class="hero-card">
    <div class="hero-header">
        <div>
            <div class="bot-title">War Room Bot</div>
            <div class="terminal-badge">DERIV DEMO TERMINAL</div>
        </div>
        <div class="live-pill">{status_text}</div>
    </div>
    <div class="bal-label">DEMO BALANCE • DOT92286262</div>
    <div class="bal-amount">{bal_str}</div>
    <div class="bal-sub">
        <span style="color:#22c55e;font-weight:700;">{'+' if net_pnl >= 0 else ''}${net_pnl:.2f}</span>
        <span>Gate ≥ {mem.get('min_score', 88)}</span>
        <span class="win-badge">{total_trades} trades • {win_rate}% win</span>
    </div>
</div>
""", unsafe_allow_html=True)

# ========== 3. AGENT CONTRIBUTION BAR ==========
st.markdown("""
<div class="section-card">
    <div class="section-header">
        <span>Agent War Room</span>
        <span style="color:#38bdf8;font-size:11px;">4 active gates</span>
    </div>
    <div class="seg-bar">
        <div class="seg-1"></div>
        <div class="seg-2"></div>
        <div class="seg-3"></div>
        <div class="seg-4"></div>
    </div>
    <div class="agent-legend">
        <span>🟠 Quant</span>
        <span>🟡 Risk</span>
        <span>🟢 Crypto</span>
        <span>🔵 Forex</span>
    </div>
</div>
""", unsafe_allow_html=True)

# ========== 4. ASSET CARDS GRID ==========
card_items = []
for sym in ["cryBTCUSD", "cryETHUSD", "frxEURUSD"]:
    st_data = stats.get(sym, {"wins": 0, "losses": 0, "net": 0.0})
    w, l, n = st_data.get("wins", 0), st_data.get("losses", 0), st_data.get("net", 0.0)
    short_name = sym.replace("cry", "").replace("frx", "")
    cls = "warn" if n < 0 else ""
    card_items.append(
        f'<div class="mini-card {cls}">'
        f'<div class="mini-sym">{short_name}</div>'
        f'<div class="mini-pct {cls}">{w}W / {l}L</div>'
        f'<div class="mini-pnl">{"+" if n >= 0 else ""}${n:.2f}</div>'
        f'</div>'
    )

st.markdown(
    '<div class="section-card">'
    '<div class="section-header"><span>Monitored Assets</span><span style="color:#94a3b8;font-size:11px;">3 pairs</span></div>'
    f'<div class="trade-grid">{"".join(card_items)}</div>'
    '</div>',
    unsafe_allow_html=True
)

# ========== 5. AI AGENT CONVERSATION & LIVE FEED ==========
logs = mem.get("recent_logs", [])[-6:][::-1]
debates = mem.get("agent_debates", [])[-3:][::-1]

bubbles = [
    '<div class="chat-bubble user">stay disciplined. protect the $10,000 demo capital.</div>',
    '<div class="chat-bubble" style="border-left-color:#22c55e;"><b>🛡️ Risk Officer:</b> Copy that. Gate locked at Score ≥ 88, max 3 trades/day, 2.5% daily loss cap armed.</div>'
]

if debates:
    for d in debates:
        q = d.get("quant", {})
        r = d.get("risk", {})
        sym = d.get("symbol", "")
        direction = d.get("direction", "")
        score = d.get("score", 0)
        conf = r.get("confidence", 0)
        approved = "✅ APPROVED" if r.get("approve") else "🛑 VETOED"
        bubbles.append(
            f'<div class="chat-bubble" style="border-left-color:#f97316;">'
            f'<b>📊 Quant Analyst ({sym} • Score {score}):</b> Proposing <b>{direction}</b>. {q.get("thesis", "")[:180]}'
            f'</div>'
        )
        bubbles.append(
            f'<div class="chat-bubble" style="border-left-color:#3b82f6;">'
            f'<b>⚖️ Risk Officer ({approved} • {conf}%):</b> {r.get("reason", "")[:180]}'
            f'</div>'
        )
else:
    bubbles.append(
        '<div class="chat-bubble" style="border-left-color:#f97316;">'
        '<b>📊 Quant Analyst:</b> Scanning 15m / 1h / 4h alignment across BTC, ETH, and EURUSD. Waiting for a clean ≥ 88 setup before pitching to Risk Officer.'
        '</div>'
    )

for line in logs:
    bubbles.append(f'<div class="chat-bubble">{line}</div>')

st.markdown(
    '<div class="chat-wrap">'
    '<div style="font-size:12px;font-weight:700;margin-bottom:10px;color:#cbd5e1;">'
    '🤖 War Room Agent Comms <span style="color:#64748b;font-weight:400;">• Quant vs Risk Officer</span>'
    '</div>'
    f'{"".join(bubbles)}'
    '</div>',
    unsafe_allow_html=True
)

if live_error:
    st.caption(f"Sync note: {live_error}")
