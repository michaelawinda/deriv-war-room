import streamlit as st
import json
import os
import asyncio
from datetime import datetime, timezone
from streamlit_autorefresh import st_autorefresh

st.set_page_config(
    page_title="DERIV WAR ROOM",
    page_icon="⚔️",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.markdown("""
<style>
    .stApp { background-color: #0b0f19; color: #e2e8f0; }
    .block-container { padding-top: 1.2rem; }
    .metric-card { background: #1e293b; padding: 18px; border-radius: 12px; border: 1px solid #334155; }
    .agent-box { background: #0f172a; padding: 14px; border-radius: 10px; margin-bottom: 10px; border-left: 4px solid #3b82f6; }
    .risk-box { border-left: 4px solid #ef4444 !important; }
    .log-box { font-family: 'JetBrains Mono', monospace; font-size: 13px; background: #020617; padding: 12px; border-radius: 8px; }
</style>
""", unsafe_allow_html=True)

st_autorefresh(interval=25 * 1000, key="refresh")

MEMORY_FILE = "brain_memory.json"

def load_mem():
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}

mem = load_mem()

# ========== LIVE DERIV DATA ==========
@st.cache_data(ttl=30)
def get_live_deriv():
    token = st.secrets.get("DERIV_DEMO_TOKEN") or st.secrets.get("DERIV_TOKEN")
    if not token:
        return None, None, "No token in secrets"
    try:
        from deriv_api import DerivAPI
        async def _fetch():
            api = DerivAPI(app_id=1089)
            await api.authorize(token)
            bal = await api.balance({"balance": 1})
            port = await api.portfolio({"portfolio": 1})
            await api.clear()
            balance = float(bal["balance"]["balance"])
            contracts = port.get("portfolio", {}).get("contracts", [])
            return balance, contracts, None
        return asyncio.run(_fetch())
    except Exception as e:
        return None, None, str(e)

live_balance, live_contracts, live_error = get_live_deriv()

# ========== HEADER ==========
st.title("⚔️ DERIV WAR ROOM")
st.caption("Multi-Agent Terminal • Forex + Crypto • Live")

# ========== TOP METRICS ==========
c1, c2, c3, c4, c5, c6 = st.columns(6)

with c1:
    status = "ACTIVE" if mem.get("consecutive_losses", 0) < 2 else "PAUSED"
    st.metric("Status", status)
with c2:
    st.metric("Live Balance", f"${live_balance:.2f}" if live_balance is not None else "—")
with c3:
    st.metric("Open Positions", len(live_contracts) if live_contracts is not None else len(mem.get("open_meta", {})))
with c4:
    st.metric("Consecutive Losses", mem.get("consecutive_losses", 0))
with c5:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    st.metric("Trades Today", mem.get("daily_trades", {}).get(today, 0))
with c6:
    st.metric("Min Score Gate", mem.get("min_score", 88))

if live_error:
    st.caption(f"Live data note: {live_error}")

st.divider()

# ========== MAIN PANELS ==========
left, right = st.columns([1.5, 1])

with left:
    st.subheader("🧠 Agent Debate Feed")
    debates = mem.get("agent_debates", [])[::-1]
    if not debates:
        st.info("Waiting for first high-quality setup...")
    for d in debates[:10]:
        st.markdown(f"**{d.get('symbol')}** • `{d.get('direction')}` • Score `{d.get('score')}`")
        st.markdown(f"""
        <div class="agent-box">
        <b>📊 Quant Analyst</b><br>
        {d.get('quant', {}).get('thesis', '—')[:340]}
        </div>
        <div class="agent-box risk-box">
        <b>⚖️ Risk Officer</b> — Confidence {d.get('risk', {}).get('confidence', '—')}%<br>
        {d.get('risk', {}).get('reason', '—')[:300]}
        </div>
        """, unsafe_allow_html=True)
        st.caption(d.get("time", "")[:19].replace("T", " "))
        st.markdown("---")

with right:
    st.subheader("📜 Live System Logs")
    logs = mem.get("recent_logs", [])[::-1]
    log_text = "\n".join(logs[:45]) if logs else "No activity yet."
    st.code(log_text, language="text")

    st.subheader("🛡️ Risk Rules")
    for rule in mem.get("learned_rules", []):
        st.markdown(f"• {rule}")

    if live_contracts:
        st.subheader("📌 Open Contracts")
        for c in live_contracts:
            st.write(c)

st.divider()
st.subheader("📈 Asset Performance")
st.json(mem.get("asset_stats", {}))

st.caption("War Room auto-refreshes every 25 seconds • Linked to Telegram alerts")
