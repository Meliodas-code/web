from __future__ import annotations
from collections import Counter
from typing import Any

WFL_ALIASES = {"W":"W","WIN":"W","🏆":"W","✅":"W","F":"F","FAIR":"F","🤝":"F","⚖️":"F","L":"L","LOSE":"L","LOSS":"L","❌":"L"}

def calculate_wfl_summary(reactions: list[dict[str, Any]], min_votes: int = 5) -> dict[str, Any]:
    """Community sentiment for a completed-trade post, never proof of execution."""
    counts = Counter()
    for reaction in reactions:
        key = str(reaction.get("key") or reaction.get("emoji") or "").upper()
        category = WFL_ALIASES.get(key)
        if category:
            counts[category] += max(0, int(reaction.get("count", 0)))
    total = sum(counts.values())
    sufficient = total >= min_votes
    return {"w":counts["W"],"f":counts["F"],"l":counts["L"],"total":total,
            "win_pct":round(counts["W"]/total*100,1) if total else None,
            "fair_pct":round(counts["F"]/total*100,1) if total else None,
            "lose_pct":round(counts["L"]/total*100,1) if total else None,
            "sufficient_data":sufficient,"status":"READY" if sufficient else "INSUFFICIENT_SAMPLE",
            "note":"Valoración comunitaria del trade; no confirma que el intercambio se ejecutara."}

def calculate_market_metrics(observations: list[dict[str, Any]], min_observations: int = 10) -> dict[str, Any]:
    offers=sum(max(0,int(x.get("offers",0))) for x in observations)
    looking=sum(max(0,int(x.get("looking_for",0))) for x in observations)
    confirmed=sum(max(0,int(x.get("confirmed_trades",0))) for x in observations)
    users=sum(max(0,int(x.get("unique_users",0))) for x in observations)
    n=len(observations); ratio=round(looking/offers,3) if offers else None
    enough=n>=min_observations
    rec="HIGH_DEMAND" if enough and ratio is not None and ratio>=1.5 else "LOW_DEMAND" if enough and ratio is not None and ratio<=0.67 else "NEUTRAL" if enough else "NO_RECOMMENDATION"
    return {"observation_count":n,"total_offers":offers,"total_looking_for":looking,
            "confirmed_trades":confirmed,"active_user_observations":users,"demand_supply_ratio":ratio,
            "liquidity_index":round(min(100.0,confirmed/offers*100),2) if offers else None,
            "sufficient_data":enough,"status":"READY" if enough else "INSUFFICIENT_SAMPLE","recommendation":rec}

def classify_trade_recommendation(current_value: int, estimated_value: int | None,
                                  demand_ratio: float | None, confidence: float,
                                  sufficient_data: bool) -> dict[str, Any]:
    """Return action labels accepted by public.trade_recommendations.action."""
    if not sufficient_data or estimated_value is None or demand_ratio is None or confidence<0.65:
        action, reason="HOLD","Datos insuficientes o confianza baja; no se recomienda actuar."
    elif estimated_value>=current_value*1.12 and demand_ratio>=1.2:
        action, reason="ACQUIRE","Estimación al alza y demanda superior a la oferta; puede convenir conseguir esta unidad."
    elif estimated_value<=current_value*0.88 and demand_ratio<0.8:
        action, reason="TRADE_OUT","Estimación a la baja y demanda débil; puede convenir soltar esta unidad."
    else:
        action, reason="HOLD","Señales mixtas o variación estimada insuficiente."
    return {"action":action,"confidence":round(max(0,min(1,confidence)),3),"explanation":reason}
