from __future__ import annotations

from collections import defaultdict
import os
from datetime import date, datetime, timedelta, timezone
from statistics import pstdev
from typing import Any

from .market import calculate_wfl_summary, classify_trade_recommendation

MODEL_VERSION = "SI-MARKET-1.0"
FORMULA_VERSION = "8.1"
MIN_MARKET_OBSERVATIONS = max(1, int(os.getenv("SI_MIN_MARKET_OBSERVATIONS", "10")))
MIN_WFL_VOTES = max(1, int(os.getenv("SI_MIN_WFL_VOTES", "5")))


def _items(row: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = row.get(key) or []
    return value if isinstance(value, list) else []


def _unit_ids(row: dict[str, Any], key: str) -> set[int]:
    found: set[int] = set()
    for item in _items(row, key):
        try:
            found.add(int(item["unit_id"]))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def build_unit_observations(
    trade_rows: list[dict[str, Any]],
    wfl_by_message: dict[str, list[dict[str, Any]]] | None = None,
    min_wfl_votes: int = MIN_WFL_VOTES,
) -> dict[int, dict[str, Any]]:
    """Aggregate demand from trade-channel OFFERs; keep completed reports separate."""
    wfl_by_message = wfl_by_message or {}
    result: dict[int, dict[str, Any]] = defaultdict(lambda: {
        "offers": 0, "looking_for": 0, "reported_agreements": 0,
        "confirmed_trades": 0, "authors": set(), "wfl": {"W": 0, "F": 0, "L": 0},
        "source_messages": set(), "offer_messages": set(), "market_messages": set(),
        "confidence_total": 0.0, "confidence_count": 0,
    })

    for row in trade_rows:
        if not row.get("is_current_version", True):
            continue
        trade_type = str(row.get("trade_type") or "").upper()
        if trade_type not in {"OFFER", "LOOKING_FOR", "AGREEMENT", "TRADE_CONFIRMED"}:
            continue
        message_id = str(row.get("discord_message_id") or "")
        offered = _unit_ids(row, "offered_items")
        requested = _unit_ids(row, "requested_items")
        involved = offered | requested
        if not involved:
            continue

        confidence = row.get("confidence_score")
        author = row.get("author_discord_id")
        for unit_id in involved:
            bucket = result[unit_id]
            bucket["source_messages"].add(message_id)

            if trade_type in {"OFFER", "LOOKING_FOR"}:
                bucket["market_messages"].add(message_id)
                if trade_type == "OFFER":
                    bucket["offer_messages"].add(message_id)
                    if unit_id in offered:
                        bucket["offers"] += 1
                if author:
                    bucket["authors"].add(str(author))
                if confidence is not None:
                    bucket["confidence_total"] += max(0.0, min(1.0, float(confidence)))
                    bucket["confidence_count"] += 1
                if unit_id in requested:
                    bucket["looking_for"] += 1
            elif trade_type == "AGREEMENT":
                bucket["reported_agreements"] += 1
                for reaction in wfl_by_message.get(message_id, []):
                    key = str(reaction.get("reaction_key") or reaction.get("key") or "").upper()
                    if key in {"W", "F", "L"}:
                        bucket["wfl"][key] += max(
                            0, int(reaction.get("reaction_count", reaction.get("count", 0)))
                        )
            elif trade_type == "TRADE_CONFIRMED":
                bucket["confirmed_trades"] += 1

    clean: dict[int, dict[str, Any]] = {}
    for unit_id, bucket in result.items():
        bucket["unique_users"] = len(bucket["authors"])
        bucket["observation_count"] = len(bucket["market_messages"])
        bucket["avg_parser_confidence"] = (
            bucket["confidence_total"] / bucket["confidence_count"]
            if bucket["confidence_count"] else 0.0
        )
        bucket["wfl_summary"] = calculate_wfl_summary(
            [{"key": k, "count": v} for k, v in bucket["wfl"].items()], min_votes=min_wfl_votes
        )
        bucket["authors"] = sorted(bucket["authors"])
        bucket["source_messages"] = sorted(bucket["source_messages"])
        bucket["offer_messages"] = sorted(bucket["offer_messages"])
        bucket["market_messages"] = sorted(bucket["market_messages"])
        clean[unit_id] = dict(bucket)
    return clean


def calculate_unit_forecast(
    unit_id: int,
    official_value: int,
    observation: dict[str, Any],
    min_observations: int = MIN_MARKET_OBSERVATIONS,
    horizon_days: int = 7,
) -> dict[str, Any]:
    """Conservative relative forecast; it never mutates units.valor."""
    offers = int(observation.get("offers", 0))
    looking = int(observation.get("looking_for", 0))
    count = int(observation.get("observation_count", 0))
    ratio = looking / offers if offers else (2.0 if looking else None)
    wfl = observation.get("wfl_summary") or calculate_wfl_summary([], 5)
    wfl_ready = bool(wfl.get("sufficient_data"))
    enough = count >= min_observations and official_value > 0 and ratio is not None

    # Demand is the primary signal. W/F/L is a smaller, secondary sentiment signal.
    demand_signal = 0.0 if ratio is None else max(-1.0, min(1.0, (ratio - 1.0) / 1.5))
    sentiment_signal = 0.0
    if wfl_ready:
        sentiment_signal = max(-1.0, min(1.0, (float(wfl["win_pct"]) - float(wfl["lose_pct"])) / 100.0))
    confidence = min(0.95, count / max(min_observations * 2, 1)) * (
        0.8 + (0.2 if wfl_ready else 0.0)
    )
    confidence *= max(0.5, float(observation.get("avg_parser_confidence", 0.0)))
    confidence = round(max(0.0, min(0.95, confidence)), 3)

    if not enough:
        trend = "STABLE"
        estimate = int(official_value)
        reasoning = "Muestra insuficiente para estimar una variación; se conserva el valor oficial como referencia."
    else:
        combined = 0.8 * demand_signal + 0.2 * sentiment_signal
        # Maximum movement is deliberately capped at 15% for a short forecast horizon.
        movement = max(-0.15, min(0.15, combined * 0.15))
        estimate = max(1, round(official_value * (1.0 + movement)))
        actual_movement = (estimate - official_value) / official_value
        trend = "UP" if actual_movement >= 0.04 else "DOWN" if actual_movement <= -0.04 else "STABLE"
        reasoning = (
            f"Demanda/oferta {ratio:.2f}; {count} mensajes únicos; "
            f"{'W/F/L disponible' if wfl_ready else 'sin muestra W/F/L suficiente'}. "
            f"Estimación limitada a ±15%; no modifica el valor oficial."
        )

    recommendation = classify_trade_recommendation(
        official_value, estimate, ratio, confidence, enough and confidence >= 0.65
    )
    if not enough:
        recommendation = {
            "action": "OBSERVE",
            "confidence": confidence,
            "explanation": "Muestra insuficiente: observar y recopilar datos, sin recomendar tradear.",
        }
    elif recommendation["action"] == "HOLD":
        recommendation["action"] = "OBSERVE"
    return {
        "unit_id": int(unit_id),
        "trend_direction": trend,
        "estimated_value": int(estimate),
        "official_value_at_issue": int(official_value),
        "confidence_score": confidence,
        "horizon_days": int(horizon_days),
        "model_version": MODEL_VERSION,
        "sufficient_data": bool(enough),
        "reasoning": reasoning,
        "recommendation": recommendation,
        "demand_supply_ratio": round(ratio, 4) if ratio is not None else None,
        "wfl_summary": wfl,
    }


def build_market_statistics(observation: dict[str, Any], history_values: list[int] | None = None,
                            min_observations: int = MIN_MARKET_OBSERVATIONS) -> dict[str, Any]:
    values = [int(x) for x in (history_values or []) if int(x) >= 0]
    volatility = round(pstdev(values) / (sum(values) / len(values)) * 100, 2) if len(values) > 1 and sum(values) else None
    offers = int(observation.get("offers", 0))
    confirmed = int(observation.get("confirmed_trades", 0))
    ratio = observation.get("looking_for", 0) / offers if offers else None
    return {
        "volatility_score": volatility,
        # This is a confirmed-trades-to-offers proxy, not a direct measure of all market depth.
        # With no independently confirmed trades, liquidity is unknown rather than proven zero.
        "liquidity_index": round(min(100.0, confirmed / offers * 100), 2) if offers and confirmed > 0 else None,
        "demand_supply_ratio": round(ratio, 4) if ratio is not None else None,
        "sufficient_data": int(observation.get("observation_count", 0)) >= min_observations,
        "formula_version": FORMULA_VERSION,
    }


def prediction_history_payload(prediction: dict[str, Any], unit_name: str, issued_at: str | None = None) -> dict[str, Any]:
    return {
        "unit_id": prediction["unit_id"],
        "unit_name_snapshot": unit_name,
        "predicted_trend": prediction["trend_direction"],
        "predicted_value": prediction["estimated_value"],
        "official_value_at_issue": prediction["official_value_at_issue"],
        "horizon_days": prediction["horizon_days"],
        "model_version": prediction["model_version"],
        "issued_at": issued_at or datetime.now(timezone.utc).isoformat(),
        "evaluation_status": "PENDING",
        "evaluation_revision": 1,
    }
