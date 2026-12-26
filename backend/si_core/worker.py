from __future__ import annotations

from datetime import datetime, timedelta, timezone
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



def run_incremental_analytics_for_units(
    repository: SupabaseRepository,
    unit_ids: set[int] | list[int],
    calculation_date: str | None = None,
) -> dict[str, int]:
    """Refresh only affected units after a new/edit/delete/reaction event."""
    ids = sorted({int(value) for value in unit_ids if int(value) > 0})
    if not ids:
        return {"units_refreshed": 0, "units_skipped": 0, "units_failed": 0}

    client = repository.client
    units = client.table("units").select("id,nombre,nombre_en,valor").in_("id", ids).execute().data or []
    refreshed = 0
    skipped = 0
    failed = 0

    for unit in units:
        try:
            unit_id = int(unit["id"])
            try:
                official_value = int(unit["valor"])
            except (TypeError, ValueError):
                skipped += 1
                continue
            if official_value <= 0:
                skipped += 1
                continue

            select_fields = (
                "id,discord_message_id,trade_type,offered_items,requested_items,"
                "confidence_score,is_current_version"
            )
            offered_rows = _pages(
                client.table("trades_log").select(select_fields)
                .eq("is_current_version", True)
                .contains("offered_items", [{"unit_id": unit_id}])
            )
            requested_rows = _pages(
                client.table("trades_log").select(select_fields)
                .eq("is_current_version", True)
                .contains("requested_items", [{"unit_id": unit_id}])
            )
            trade_by_id = {int(row["id"]): row for row in offered_rows + requested_rows}
            trades = list(trade_by_id.values())
            message_ids = sorted({
                str(row["discord_message_id"])
                for row in trades if row.get("discord_message_id")
            })

            author_by_message: dict[str, str] = {}
            active_message_ids: set[str] = set()
            for offset in range(0, len(message_ids), 100):
                batch = message_ids[offset:offset + 100]
                messages = client.table("discord_messages").select(
                    "message_id,author_discord_id,is_deleted,parser_status"
                ).in_("message_id", batch).execute().data or []
                for message in messages:
                    message_id = str(message["message_id"])
                    author_by_message[message_id] = str(message.get("author_discord_id") or "")
                    if not message.get("is_deleted", False) and message.get("parser_status") == "PROCESSED":
                        active_message_ids.add(message_id)

            trades = [
                row for row in trades
                if row.get("discord_message_id")
                and str(row["discord_message_id"]) in active_message_ids
            ]
            for row in trades:
                row["author_discord_id"] = author_by_message.get(str(row["discord_message_id"]), "")

            completed_ids = [
                str(row["discord_message_id"]) for row in trades
                if row.get("trade_type") == "AGREEMENT" and row.get("discord_message_id")
            ]
            wfl_by_message: dict[str, list[dict[str, Any]]] = {}
            for offset in range(0, len(completed_ids), 100):
                batch = completed_ids[offset:offset + 100]
                snapshots = _pages(
                    client.table("trade_reaction_snapshots")
                    .select("message_id,reaction_key,reaction_count,captured_at")
                    .in_("message_id", batch)
                    .order("captured_at", desc=True)
                )
                latest: dict[tuple[str, str], dict[str, Any]] = {}
                for snap in snapshots:
                    key = (str(snap["message_id"]), str(snap["reaction_key"]).upper())
                    latest.setdefault(key, snap)
                for (message_id, reaction_key), snap in latest.items():
                    wfl_by_message.setdefault(message_id, []).append({
                        "reaction_key": reaction_key,
                        "reaction_count": int(snap["reaction_count"]),
                    })

            observations = build_unit_observations(trades, wfl_by_message)
            observation = observations.get(unit_id, {
                "offers": 0, "looking_for": 0, "reported_agreements": 0,
                "confirmed_trades": 0, "unique_users": 0, "observation_count": 0,
                "avg_parser_confidence": 0.0,
                "wfl_summary": {"sufficient_data": False, "w": 0, "f": 0, "l": 0,
                                "total": 0, "win_pct": None, "fair_pct": None, "lose_pct": None},
            })
            forecast = calculate_unit_forecast(unit_id, official_value, observation)
            repository.persist_unit_analytics(unit, observation, forecast, calculation_date)
            refreshed += 1


        except Exception:
            failed += 1
    return {"units_refreshed": refreshed, "units_skipped": skipped, "units_failed": failed}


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
    active_message_ids: set[str] = set()
    for offset in range(0, len(message_ids), 100):
        batch = message_ids[offset:offset + 100]
        messages = client.table("discord_messages").select(
            "message_id,author_discord_id,is_deleted,parser_status"
        ).in_("message_id", batch).execute().data or []
        for message in messages:
            message_id = str(message["message_id"])
            author_by_message[message_id] = str(message.get("author_discord_id") or "")
            if not message.get("is_deleted", False) and message.get("parser_status") == "PROCESSED":
                active_message_ids.add(message_id)

    trades = [
        row for row in trades
        if row.get("discord_message_id")
        and str(row["discord_message_id"]) in active_message_ids
    ]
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
    failed = 0
    for unit in units:
        try:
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


        except Exception:
            failed += 1
    return {
        "status": "COMPLETED" if failed == 0 else "PARTIAL",
        "calculation_date": today,
        "units_published": published,
        "units_skipped": skipped,
        "units_failed": failed,
        "units_with_observations": len(observations),
        "model_version": "SI-MARKET-1.0",
    }

def _prediction_value_at_horizon(
    prediction: dict[str, Any], audit_rows: list[dict[str, Any]]
) -> int:
    """Resolve the official value at maturity from the audited value-change timeline."""
    issued = datetime.fromisoformat(str(prediction["issued_at"]).replace("Z", "+00:00"))
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=timezone.utc)
    issued = issued.astimezone(timezone.utc)
    maturity = issued + timedelta(days=int(prediction["horizon_days"]))
    value = int(prediction["official_value_at_issue"])

    # Every official value update is forced through si_update_unit_value(), which
    # writes value_change_audit in the same transaction as the units.valor update.
    eligible: list[tuple[datetime, int, int]] = []
    for audit in audit_rows:
        changed = datetime.fromisoformat(str(audit["changed_at"]).replace("Z", "+00:00"))
        if changed.tzinfo is None:
            changed = changed.replace(tzinfo=timezone.utc)
        changed = changed.astimezone(timezone.utc)
        if issued < changed <= maturity:
            eligible.append((changed, int(audit.get("id", 0)), int(audit["new_value"])))
    if eligible:
        value = max(eligible, key=lambda item: (item[0], item[1]))[2]
    return value


def evaluate_due_predictions(repository: SupabaseRepository, limit: int = 1000) -> dict[str, Any]:
    """Evaluate a bounded batch of matured forecasts; isolate row failures and claim pending rows."""
    client = repository.client
    now = datetime.now(timezone.utc)
    bounded_limit = max(1, min(int(limit), 1000))
    pending = (
        client.table("prediction_history")
        .select("id,prediction_id,unit_id,official_value_at_issue,predicted_value,predicted_trend,horizon_days,issued_at,evaluation_revision")
        .eq("evaluation_status", "PENDING")
        .order("issued_at")
        .range(0, bounded_limit - 1)
        .execute().data or []
    )

    due_rows: list[dict[str, Any]] = []
    not_due = 0
    failed = 0
    for row in pending:
        try:
            issued = datetime.fromisoformat(str(row["issued_at"]).replace("Z", "+00:00"))
            if issued.tzinfo is None:
                issued = issued.replace(tzinfo=timezone.utc)
            if now < issued.astimezone(timezone.utc) + timedelta(days=int(row["horizon_days"])):
                not_due += 1
            else:
                due_rows.append(row)
        except (KeyError, TypeError, ValueError, OverflowError):
            failed += 1

    audit_rows_by_unit: dict[int, list[dict[str, Any]]] = {}
    audit_failed_units: set[int] = set()
    if due_rows:
        unit_ids = sorted({int(row["unit_id"]) for row in due_rows if row.get("unit_id") is not None})
        oldest_issue = min(
            datetime.fromisoformat(str(row["issued_at"]).replace("Z", "+00:00"))
            .replace(tzinfo=timezone.utc)
            if datetime.fromisoformat(str(row["issued_at"]).replace("Z", "+00:00")).tzinfo is None
            else datetime.fromisoformat(str(row["issued_at"]).replace("Z", "+00:00")).astimezone(timezone.utc)
            for row in due_rows
        )
        for offset in range(0, len(unit_ids), 100):
            batch = unit_ids[offset:offset + 100]
            try:
                audits = _pages(
                    client.table("value_change_audit").select("id,unit_id,new_value,changed_at")
                    .in_("unit_id", batch)
                    .gte("changed_at", oldest_issue.isoformat())
                    .lte("changed_at", now.isoformat())
                    .order("changed_at", desc=True)
                    .order("id", desc=True)
                )
                for audit in audits:
                    audit_rows_by_unit.setdefault(int(audit["unit_id"]), []).append(audit)
            except Exception:
                audit_failed_units.update(batch)

    evaluated = 0
    not_evaluable = 0
    already_claimed = 0
    failure_details: list[dict[str, Any]] = []
    for row in due_rows:
        try:
            unit_id = int(row["unit_id"])
            if unit_id in audit_failed_units:
                failed += 1
                failure_details.append({
                    "prediction_history_id": row.get("id"),
                    "error": "Could not read the value-change audit for this unit.",
                })
                continue
            if int(row["official_value_at_issue"]) <= 0:
                update = {
                    "evaluation_status": "NOT_EVALUABLE",
                    "evaluation_date": now.isoformat(),
                    "evaluation_notes": "No había un valor oficial válido al emitir esta predicción.",
                }
            else:
                actual = _prediction_value_at_horizon(row, audit_rows_by_unit.get(unit_id, []))
                base = int(row["official_value_at_issue"])
                delta = (actual - base) / base
                observed = "UP" if delta >= 0.04 else "DOWN" if delta <= -0.04 else "STABLE"
                predicted = int(row["predicted_value"])
                absolute_error = abs(predicted - actual)
                percentage_error = absolute_error / base * 100
                predicted_delta = (predicted - base) / base
                predicted_direction = "UP" if predicted_delta >= 0.04 else "DOWN" if predicted_delta <= -0.04 else "STABLE"
                update = {
                    "evaluation_status": "EVALUATED",
                    "evaluation_date": now.isoformat(),
                    "observed_trend": observed,
                    "actual_value": actual,
                    "absolute_error": absolute_error,
                    "percentage_error": round(percentage_error, 2),
                    "was_correct": predicted_direction == observed,
                    "evaluation_notes": (
                        "Evaluación frente al valor oficial registrado al cumplirse el horizonte; "
                        "los cambios posteriores al vencimiento se excluyen. No implica causalidad."
                    ),
                }

            # Conditional transition prevents concurrent workers from overwriting a completed result.
            saved = (
                client.table("prediction_history").update(update)
                .eq("id", row["id"])
                .eq("evaluation_status", "PENDING")
                .select("id")
                .execute().data or []
            )
            if not saved:
                already_claimed += 1
            elif update["evaluation_status"] == "NOT_EVALUABLE":
                not_evaluable += 1
            else:
                evaluated += 1
        except Exception as exc:
            # Leave this row PENDING so a later bounded run can retry it.
            failed += 1
            failure_details.append({"prediction_history_id": row.get("id"), "error": str(exc)[:300]})

    return {
        "scanned": len(pending),
        "evaluated": evaluated,
        "not_due": not_due,
        "not_evaluable": not_evaluable,
        "already_claimed": already_claimed,
        "failed": failed,
        "failure_details": failure_details,
        "has_more": len(pending) == bounded_limit,
    }
