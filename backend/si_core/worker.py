from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .analytics import build_unit_observations, calculate_unit_forecast
from .repository import SupabaseRepository


def _pages(query: Any, page_size: int = 500) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = 0
    while True:
        page = query.range(start, start + page_size - 1).execute().data or []
        rows.extend(page)
        if len(page) < page_size:
            return rows
        start += page_size


def run_daily_analytics(repository: SupabaseRepository) -> dict[str, Any]:
    """Build and publish one UTC-day snapshot for every unit with a valid official value.

    Intended for a private scheduled worker, never for a browser/client request.
    """
    client = repository.client
    today = datetime.now(timezone.utc).date().isoformat()

    units = _pages(client.table("units").select("id,nombre,nombre_en,valor"))
    trades = _pages(
        client.table("trades_log")
        .select("id,discord_message_id,trade_type,offered_items,requested_items,confidence_score,is_current_version")
        .eq("is_current_version", True)
    )
    message_ids = sorted({
        str(row["discord_message_id"])
        for row in trades if row.get("discord_message_id")
    })

    author_by_message: dict[str, str] = {}
    for offset in range(0, len(message_ids), 100):
        batch = message_ids[offset:offset + 100]
        messages = client.table("discord_messages").select(
            "message_id,author_discord_id"
        ).in_("message_id", batch).execute().data or []
        for message in messages:
            author_by_message[str(message["message_id"])] = str(message.get("author_discord_id") or "")

    for row in trades:
        row["author_discord_id"] = author_by_message.get(str(row.get("discord_message_id")), "")

    snapshots = _pages(
        client.table("trade_reaction_snapshots")
        .select("message_id,reaction_key,reaction_count,captured_at")
        .order("captured_at", desc=True)
    )
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for snap in snapshots:
        key = (str(snap["message_id"]), str(snap["reaction_key"]).upper())
        latest.setdefault(key, snap)

    wfl_by_message: dict[str, list[dict[str, Any]]] = {}
    for (message_id, reaction_key), snap in latest.items():
        wfl_by_message.setdefault(message_id, []).append({
            "reaction_key": reaction_key,
            "reaction_count": int(snap["reaction_count"]),
        })

    observations = build_unit_observations(trades, wfl_by_message)
    published = 0
    skipped = 0
    for unit in units:
        try:
            unit_id = int(unit["id"])
            official_value = int(unit["valor"])
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if official_value <= 0:
            skipped += 1
            continue
        observation = observations.get(unit_id, {
            "offers": 0, "looking_for": 0, "reported_agreements": 0,
            "confirmed_trades": 0, "unique_users": 0, "observation_count": 0,
            "avg_parser_confidence": 0.0,
            "wfl_summary": {"sufficient_data": False, "w": 0, "f": 0, "l": 0,
                            "total": 0, "win_pct": None, "fair_pct": None, "lose_pct": None},
        })
        forecast = calculate_unit_forecast(unit_id, official_value, observation)
        repository.persist_unit_analytics(unit, observation, forecast, today)
        published += 1

    return {
        "status": "COMPLETED",
        "calculation_date": today,
        "units_published": published,
        "units_skipped": skipped,
        "units_with_observations": len(observations),
        "model_version": "SI-MARKET-1.0",
    }
