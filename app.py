import os
from datetime import datetime, timezone
from typing import Dict, List, Tuple

import requests
import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh

API_BASE = "https://api.the-odds-api.com/v4"
# The Odds API's documented France-region keys. bet365 is not in its published FR list.
SUPPORTED_BOOKMAKERS = {
    "betclic_fr": "Betclic",
    "pmu_fr": "PMU",
    "unibet_fr": "Unibet",
    "winamax_fr": "Winamax",
}
PENDING_BOOKMAKERS = {"bet365": "bet365 — source/API coverage to be added"}

st.set_page_config(page_title="Alban | Arbitrage Scanner", page_icon="📊", layout="wide")
st.title("Alban — Arbitrage Betting Scanner")
st.caption("Automatic odds comparison · Manual bet placement · France")
st.warning(
    "Research tool only. An alert is theoretical, not a guarantee: odds may be stale, "
    "bets may be rejected or limited, and settlement rules can differ. Never place the "
    "second leg unless the first bet is confirmed and the recalculation still passes."
)


def get_api_key() -> str:
    try:
        return st.secrets.get("ODDS_API_KEY", "")
    except Exception:
        return os.getenv("ODDS_API_KEY", "")


def api_get(path: str, params: dict) -> Tuple[object, dict]:
    key = get_api_key()
    if not key:
        raise RuntimeError("Missing API key. Add ODDS_API_KEY to Streamlit Secrets or environment variables.")
    headers = {"x-api-key": key}
    response = requests.get(f"{API_BASE}{path}", params=params, headers=headers, timeout=20)
    if not response.ok:
        try:
            detail = response.json().get("message", response.text)
        except Exception:
            detail = response.text
        raise RuntimeError(f"Odds API error {response.status_code}: {detail}")
    quota = {
        "remaining": response.headers.get("x-requests-remaining", "unknown"),
        "used": response.headers.get("x-requests-used", "unknown"),
    }
    return response.json(), quota


def get_sports():
    data, _ = api_get("/sports/", {})
    return [s for s in data if s.get("active")]


def get_odds(sport_key: str):
    return api_get(
        f"/sports/{sport_key}/odds/",
        {"regions": "fr", "markets": "h2h", "oddsFormat": "decimal", "dateFormat": "iso"},
    )


def compute_arbitrage(event: dict, bankroll: float, min_profit_pct: float, max_age_sec: int):
    best: Dict[str, dict] = {}
    timestamps: List[datetime] = []
    for bookmaker in event.get("bookmakers", []):
        book_key = bookmaker.get("key")
        if book_key not in SUPPORTED_BOOKMAKERS:
            continue
        for market in bookmaker.get("markets", []):
            if market.get("key") != "h2h":
                continue
            last_update = market.get("last_update") or bookmaker.get("last_update")
            if last_update:
                try:
                    timestamps.append(datetime.fromisoformat(last_update.replace("Z", "+00:00")))
                except ValueError:
                    pass
            for outcome in market.get("outcomes", []):
                name, price = outcome.get("name"), outcome.get("price")
                if not name or not isinstance(price, (int, float)) or price <= 1:
                    continue
                if name not in best or price > best[name]["odds"]:
                    best[name] = {
                        "outcome": name,
                        "odds": float(price),
                        "bookmaker": SUPPORTED_BOOKMAKERS[book_key],
                        "book_key": book_key,
                        "last_update": last_update,
                    }
    if len(best) < 2:
        return None
    inv_sum = sum(1 / x["odds"] for x in best.values())
    theoretical_profit_pct = (1 / inv_sum - 1) * 100
    if theoretical_profit_pct + 1e-9 < min_profit_pct:
        return None
    stakes = {name: bankroll * (1 / item["odds"]) / inv_sum for name, item in best.items()}
    returns = {name: stakes[name] * best[name]["odds"] for name in best}
    worst_return = min(returns.values())
    latest = max(timestamps) if timestamps else None
    age = (datetime.now(timezone.utc) - latest).total_seconds() if latest else None
    stale = age is None or age > max_age_sec
    return {
        "best": best,
        "stakes": stakes,
        "returns": returns,
        "profit_pct": theoretical_profit_pct,
        "profit_eur": worst_return - bankroll,
        "latest_update": latest,
        "age_seconds": age,
        "stale": stale,
        "outcomes": len(best),
    }


with st.sidebar:
    st.header("Scanner settings")
    bankroll = st.number_input("Bankroll (€)", min_value=1.0, value=100.0, step=5.0)
    min_profit = st.number_input("Minimum theoretical profit (%)", min_value=0.0, value=1.0, step=0.25)
    refresh_seconds = st.selectbox("Refresh interval", [30, 60, 120, 300], index=1)
    max_age = st.selectbox("Maximum odds age (seconds)", [30, 60, 90, 120, 180], index=2)
    st.caption("Refresh consumes API quota. Start with one sport and a conservative interval.")
    st.divider()
    st.subheader("Bookmaker coverage")
    for key, name in SUPPORTED_BOOKMAKERS.items():
        st.write(f"✅ {name}")
    st.write("🟡 bet365 — pending separate data source")
    st.caption("Only French bookmaker feeds are eligible. No foreign mirror accounts.")

if not get_api_key():
    st.info("To activate live scanning, add an Odds API key as `ODDS_API_KEY` in Streamlit Secrets. Do not paste your key into this chat or commit it to GitHub.")
    st.markdown("Get a key from [The Odds API](https://the-odds-api.com/). Its published France-region coverage includes Betclic, PMU, Unibet and Winamax; bet365 is not listed in that France coverage table.")
    st.stop()

try:
    sports = get_sports()
except Exception as exc:
    st.error(str(exc))
    st.stop()

sport_options = {f"{s.get('group', 'Sport')} — {s.get('title', s['key'])}": s["key"] for s in sports}
default_index = next((i for i, k in enumerate(sport_options.values()) if k == "soccer_france_ligue_one"), 0)
selected_label = st.selectbox("Sport / competition", list(sport_options.keys()), index=default_index)
sport_key = sport_options[selected_label]

st_autorefresh(interval=refresh_seconds * 1000, key="odds_refresh")
if st.button("Refresh now", type="primary"):
    st.rerun()

try:
    events, quota = get_odds(sport_key)
except Exception as exc:
    st.error(str(exc))
    st.stop()

st.caption(f"API quota — used: {quota['used']} · remaining: {quota['remaining']} · Region: France · Market: head-to-head")

opportunities = []
for event in events:
    result = compute_arbitrage(event, bankroll, min_profit, max_age)
    if result:
        opportunities.append((event, result))
opportunities.sort(key=lambda pair: pair[1]["profit_pct"], reverse=True)

if not opportunities:
    st.info("No qualifying opportunities in the current feed. This does not mean no arbitrage exists elsewhere; feed coverage is limited to the supported bookmakers and market.")
else:
    st.success(f"{len(opportunities)} theoretical opportunity/ies found. Review freshness and market rules before considering any bet.")
    for idx, (event, result) in enumerate(opportunities, start=1):
        kickoff = event.get("commence_time", "Time unavailable")
        title = f"{event.get('home_team', '?')} vs {event.get('away_team', '?')} · {result['profit_pct']:.2f}% theoretical"
        with st.expander(title, expanded=(idx == 1)):
            c1, c2, c3 = st.columns(3)
            c1.metric("Theoretical net profit", f"€{result['profit_eur']:.2f}")
            c2.metric("Total bankroll", f"€{bankroll:.2f}")
            c3.metric("Outcomes covered", str(result["outcomes"]))
            st.write(f"**Start:** {kickoff}")
            if result["stale"]:
                age_label = "unknown" if result["age_seconds"] is None else f"{int(result['age_seconds'])} seconds"
                st.error(f"STALE / UNVERIFIED ODDS — latest feed update age: {age_label}. Do not treat this as actionable.")
            else:
                st.warning(f"Feed update age: {int(result['age_seconds'])} seconds. Recheck directly with each bookmaker before any bet.")
            rows = []
            for outcome, item in result["best"].items():
                rows.append({
                    "Outcome": outcome,
                    "Bookmaker": item["bookmaker"],
                    "Odds": round(item["odds"], 3),
                    "Indicative stake (€)": round(result["stakes"][outcome], 2),
                    "Indicative gross return (€)": round(result["returns"][outcome], 2),
                })
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            st.caption("Stakes are theoretical allocations before bookmaker limits, fees, rounding, rejected bets, void rules or account-specific restrictions. Verify that every outcome belongs to the exact same market and settlement conditions.")

st.divider()
st.subheader("First-bet / second-bet protection")
st.markdown(
    "1. Confirm the first wager is accepted and record its actual odds and stake.\n"
    "2. Refresh the market and enter the actual accepted first-leg details in a separate hedge calculator before placing the second wager.\n"
    "3. If the second leg cannot cover every remaining outcome at a positive net result, stop: the position is exposed, not an arbitrage."
)
st.caption("This version scans automatically while the app is open. It does not place bets, log into bookmaker accounts, or send background alerts when closed.")
