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
GITHUB_RAW_MEM = "".join([
    "https://githubusercontent.com",
    "michaelawinda/deriv-war-room/main/brain_memory.json"
])


@st.cache_data(ttl=20)
def load_mem():
    # Fetch latest committed brain_memory.json from GitHub first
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


mem = load_mem()


# ========== LIVE DERIV DATA (NEW API) ==========
@st.cache_data(ttl=30)
def get_live_deriv():
    token = st.secrets.get("DERIV_DEMO_TOKEN") or st.secrets.get("DERIV_TOKEN")
    app_id = st.secrets.get("DERIV_APP_ID", "355AxuPGeksyIrMZf56N6")
    if not token:
        return None, None, "No DERIV_DEMO_TOKEN in Streamlit secrets"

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
                    return None, None, f"Accounts error {r.status}"
                accounts = (await r.json()).get("data", [])

            demo = next(
                (a for a in accounts if a.get("account_type") == "demo" or str(a.get("account_id", "")).startswith(("VRT", "DOT"))),
                None
            )
            if not demo:
                return None, None, "No demo account found"

            acc_id = demo["account_id"]
            async with session.post(f"{base_http}/accounts/{acc_id}/otp", headers=headers, timeout=12) as r:
                if r.status not in (200, 201):
                    return float(demo.get("balance", 0)), [], f"OTP status {r.status}"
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
        return None, None, str(e)


live_balance, live_contracts, live_error = get_live_deriv()

# ========== HEADER ==========
st.title("⚔️ DERIV WAR ROOM")
st.caption("Multi-Agent Terminal • Forex + Crypto • Live Demo Monitor")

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
        st.info("Waiting for first high-quality setup (Score ≥ 88)...")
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
