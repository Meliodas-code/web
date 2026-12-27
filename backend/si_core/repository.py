from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from supabase import Client

from .models import EmojiMapping, ParseResult
from .parser import parse_trade_message
from .resilience import execute_idempotent


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prediction_expiry(horizon_days: int, issued_at: datetime | None = None) -> str:
    """Return expiry exactly horizon_days after the UTC publication timestamp."""
    issued = issued_at or datetime.now(timezone.utc)
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=timezone.utc)
    return (issued.astimezone(timezone.utc) + timedelta(days=int(horizon_days))).isoformat()


def _as_utc_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _unit_ids(row: dict[str, Any], key: str) -> set[int]:
    items = row.get(key) or []
    found: set[int] = set()
    if isinstance(items, list):
        for item in items:
            try:
                found.add(int(item["unit_id"]))
            except (KeyError, TypeError, ValueError):
                continue
    return found


def _custom_parts(token: str) -> tuple[str | None, str | None]:
    # Discord format: <:name:id> or <a:name:id>
    if token.startswith("<") and token.endswith(">") and ":" in token:
        parts = token[1:-1].split(":")
        if len(parts) == 3 and parts[2].isdigit():
            return parts[2], None
    return None, token


class SupabaseRepository:
    """Persistence adapter. Instantiate only in a trusted backend using service_role."""

    def __init__(self, client: Client):
        self.client = client

    def load_verified_emoji_mappings(self) -> list[EmojiMapping]:
        rows = (self.client.table("emoji_mapping")
                .select("emoji_type,discord_emoji_id,raw_emoji_string,normalized_unicode,unit_id,display_name,is_verified,semantic_type")
                .eq("is_verified", True).execute().data)
        result: list[EmojiMapping] = []
        for row in rows:
            if row.get("emoji_type") == "CUSTOM":
                token = str(row.get("discord_emoji_id") or "")
            else:
                token = row.get("normalized_unicode") or row.get("raw_emoji_string")
            if not token:
                continue
            result.append(EmojiMapping(
                token=token,
                emoji_type=row["semantic_type"],
                unit_id=row.get("unit_id"),
                display_name=row.get("display_name") or "",
                verified=True,
            ))
        return result

    def save_message(self, event: dict[str, Any]) -> dict[str, Any]:
        """Serialize message creation/edits in PostgreSQL under a row lock."""
        response = execute_idempotent(lambda: self.client.rpc(
            "si_save_discord_message", {"p_event": event}
        ).execute()).data
        if isinstance(response, list):
            response = response[0] if response else None
        if not isinstance(response, dict) or not isinstance(response.get("message"), dict):
            raise RuntimeError("si_save_discord_message returned an invalid response")
        message = dict(response["message"])
        message["_si_write_status"] = response.get("status", "UNKNOWN")
        return message

    def record_unknown_emojis(self, tokens: Iterable[str], message_id: str) -> None:
        """Record each unknown emoji/message pair exactly once in PostgreSQL."""
        for token in set(tokens):
            emoji_id, unicode_token = _custom_parts(token)
            emoji_type = "CUSTOM" if emoji_id else "UNICODE"
            response = execute_idempotent(lambda: self.client.rpc("si_record_unknown_emoji", {
                "p_emoji_type": emoji_type,
                "p_discord_emoji_id": emoji_id,
                "p_raw_emoji_string": None if emoji_id else token,
                "p_normalized_unicode": None if emoji_id else unicode_token,
                "p_message_id": str(message_id),
            }).execute()).data
            if isinstance(response, list):
                response = response[0] if response else None
            if not isinstance(response, dict) or response.get("status") not in {
                "CREATED", "COUNTED", "ALREADY_SEEN"
            }:
                raise RuntimeError("si_record_unknown_emoji returned an invalid response")

    def persist_parse(self, message_id: str, result: ParseResult,
                      expected_edit_count: int) -> str:
        """Atomically persist parser metadata and its current trades_log row."""
        parser_status = "PROCESSED" if result.parser_status == "PARSED" else "REVIEW"
        response = execute_idempotent(lambda: self.client.rpc("si_persist_message_parse", {
            "p_message_id": str(message_id),
            "p_expected_edit_count": int(expected_edit_count),
            "p_message_type": result.message_type,
            "p_parser_status": parser_status,
            "p_confidence": result.confidence,
            "p_parser_version": result.parser_version,
            "p_trade_payload": result.as_trade_log_payload(),
        }).execute()).data
        if isinstance(response, list):
            response = response[0] if response else None
        if not isinstance(response, dict):
            raise RuntimeError("si_persist_message_parse returned an invalid response")
        return str(response.get("status", "UNKNOWN"))

    def _parse_and_persist_current(self, message_id: str, source_kind: str,
                                   initial_row: dict[str, Any] | None = None) -> ParseResult:
        row = initial_row
        for _attempt in range(3):
            if row is None:
                rows = (self.client.table("discord_messages").select(
                    "message_id,content_current,edit_count,is_deleted,message_type"
                ).eq("message_id", str(message_id)).limit(1).execute().data or [])
                if not rows:
                    raise ValueError(f"Discord message {message_id} was not found")
                row = rows[0]
            if row.get("is_deleted", False):
                raise ValueError(f"Discord message {message_id} has been deleted")

            parsed = parse_trade_message(
                row.get("content_current") or "",
                self.load_verified_emoji_mappings(),
                source_kind=source_kind,
            )
            self.record_unknown_emojis(parsed.unknown_emojis, str(message_id))
            status = self.persist_parse(
                str(message_id), parsed, expected_edit_count=int(row.get("edit_count") or 0)
            )
            if status == "PERSISTED":
                return parsed
            if status == "IGNORED_DELETED":
                raise ValueError(f"Discord message {message_id} was deleted while parsing")
            if status != "STALE":
                raise RuntimeError(f"Unexpected parser persistence status: {status}")
            row = None

        raise RuntimeError(
            f"Discord message {message_id} kept changing during parsing; retry the event"
        )

    def reprocess_message(self, message_id: str, source_kind: str | None = None) -> ParseResult:
        rows = (self.client.table("discord_messages").select(
            "message_id,channel_id,content_current,edit_count,is_deleted,message_type"
        ).eq("message_id", str(message_id)).limit(1).execute().data or [])
        if not rows:
            raise ValueError(f"Discord message {message_id} was not found")
        row = rows[0]
        if source_kind is None:
            source_kind = "COMPLETED_TRADE" if row.get("message_type") == "AGREEMENT" else "TRADE_OFFER"
        if source_kind not in {"TRADE_OFFER", "COMPLETED_TRADE"}:
            raise ValueError("Unsupported source_kind")
        return self._parse_and_persist_current(str(message_id), source_kind, row)

    def get_unit_ids_for_message(self, message_id: str) -> set[int]:
        rows = (self.client.table("trades_log").select("offered_items,requested_items")
            .eq("discord_message_id", str(message_id)).eq("is_current_version", True)
            .limit(1).execute().data or [])
        if not rows:
            return set()
        row = rows[0]
        return _unit_ids(row, "offered_items") | _unit_ids(row, "requested_items")

    def list_pending_messages(self, limit: int = 200) -> list[dict[str, Any]]:
        """Return a bounded oldest-first batch of persisted messages awaiting parsing."""
        bounded_limit = max(1, min(int(limit), 1000))
        return (
            self.client.table("discord_messages")
            .select("message_id,channel_id,received_at")
            .eq("parser_status", "PENDING")
            .eq("is_deleted", False)
            .order("received_at")
            .limit(bounded_limit)
            .execute().data or []
        )

    def list_recovery_candidates(
        self, guild_id: str, channel_id: str, after: str, before: str, limit: int
    ) -> list[dict[str, Any]]:
        """List non-deleted stored messages in a bounded Discord recovery window."""
        rows = (
            self.client.table("discord_messages")
            .select("message_id,guild_id,channel_id,discord_created_at")
            .eq("guild_id", str(guild_id))
            .eq("channel_id", str(channel_id))
            .eq("is_deleted", False)
            .gte("discord_created_at", after)
            .lte("discord_created_at", before)
            .order("discord_created_at")
            .limit(max(1, min(int(limit), 1000)))
            .execute().data or []
        )
        return rows

    def reprocess_review_queue(self, limit: int = 200) -> dict[str, int]:
        """Re-run messages awaiting manual emoji/format review after mappings change."""
        rows = (self.client.table("discord_messages").select("message_id")
            .eq("parser_status", "REVIEW").eq("is_deleted", False)
            .order("received_at").limit(max(1, min(int(limit), 1000))).execute().data or [])
        processed = 0
        still_review = 0
        for row in rows:
            result = self.reprocess_message(str(row["message_id"]))
            if result.parser_status == "PARSED":
                processed += 1
            else:
                still_review += 1
        return {"scanned": len(rows), "processed": processed, "still_review": still_review}

    def mark_message_deleted(self, message_id: str, deleted_at: str | None = None) -> None:
        self.client.table("discord_messages").update({
            "is_deleted": True,
            "discord_deleted_at": deleted_at or _utc_now(),
            "deleted_recorded_at": _utc_now(),
        }).eq("message_id", str(message_id)).execute()

    def save_reaction_snapshot(self, message_id: str, channel_id: str,
                               reaction_key: str, reaction_count: int,
                               captured_at: str | None = None) -> str:
        """Persist a W/F/L full-count snapshot idempotently in PostgreSQL."""
        if reaction_key not in {"W", "F", "L"}:
            raise ValueError("Only W/F/L reaction snapshots can be stored")
        if isinstance(reaction_count, bool) or not isinstance(reaction_count, int):
            raise ValueError("Reaction count must be an integer")
        if reaction_count < 0:
            raise ValueError("Reaction count cannot be negative")
        observed_at = _as_utc_datetime(captured_at) if captured_at else datetime.now(timezone.utc)
        response = execute_idempotent(lambda: self.client.rpc(
            "si_save_reaction_snapshot",
            {
                "p_message_id": str(message_id),
                "p_channel_id": str(channel_id),
                "p_reaction_key": reaction_key,
                "p_reaction_count": reaction_count,
                "p_captured_at": observed_at.isoformat(),
            },
        ).execute()).data
        if isinstance(response, list):
            response = response[0] if response else None
        if not isinstance(response, dict) or response.get("status") not in {
            "SAVED", "STALE", "SOURCE_NOT_READY", "SOURCE_DELETED"
        }:
            raise RuntimeError("si_save_reaction_snapshot returned an invalid response")
        return str(response["status"])


    def persist_unit_analytics(self, unit: dict[str, Any], observation: dict[str, Any],
                               forecast: dict[str, Any], calculation_date: str | None = None) -> None:
        """Atomically publish all analytics rows for one unit through PostgreSQL."""
        from datetime import date, datetime, timezone
        from .analytics import FORMULA_VERSION, MIN_MARKET_OBSERVATIONS, prediction_history_payload, build_market_statistics

        day = calculation_date or datetime.now(timezone.utc).date().isoformat()
        unit_id = int(unit["id"])
        offers = int(observation.get("offers", 0))
        looking = int(observation.get("looking_for", 0))
        confirmed = int(observation.get("confirmed_trades", 0))
        users = int(observation.get("unique_users", 0))
        obs_count = int(observation.get("observation_count", 0))
        avg_confidence = float(observation.get("avg_parser_confidence", 0.0))

        market_history_payload = {
            "period_start": day,
            "period_end": day,
            "granularity": "DAILY",
            "total_offers": offers,
            "total_lookings_for": looking,
            "unique_users_active": users,
            "confirmed_trades": confirmed,
            "avg_confidence_score": avg_confidence,
            "sufficient_data": obs_count >= MIN_MARKET_OBSERVATIONS,
            "formula_version": FORMULA_VERSION,
        }
        market_statistics_payload = build_market_statistics(observation)
        prediction_payload = {
            "trend_direction": forecast["trend_direction"],
            "estimated_value": int(forecast["estimated_value"]),
            "confidence_score": float(forecast["confidence_score"]),
            "horizon_days": int(forecast["horizon_days"]),
            "model_version": forecast["model_version"],
            "reasoning": forecast["reasoning"],
            "sufficient_data": bool(forecast["sufficient_data"]),
        }
        history_payload = prediction_history_payload(
            forecast, str(unit.get("nombre") or unit.get("nombre_en") or unit_id)
        )
        recommendation = forecast["recommendation"]
        recommendation_payload = {
            "action": recommendation["action"],
            "explanation": recommendation["explanation"],
            "confidence": float(recommendation["confidence"]),
            "sufficient_data": bool(forecast["sufficient_data"]),
            "model_version": forecast["model_version"],
        }

        # This RPC is transactionally idempotent by (unit, calculation day,
        # model version). Retrying after an ambiguous network timeout cannot
        # create a second daily publication.
        response = execute_idempotent(lambda: self.client.rpc(
            "si_publish_unit_analytics",
            {
                "p_unit_id": unit_id,
                "p_calculation_date": day,
                "p_market_history": market_history_payload,
                "p_market_statistics": market_statistics_payload,
                "p_prediction": prediction_payload,
                "p_prediction_history": history_payload,
                "p_recommendation": recommendation_payload,
            },
        ).execute()).data
        if isinstance(response, list):
            response = response[0] if response else None
        if not isinstance(response, dict) or response.get("status") != "PUBLISHED":
            raise RuntimeError("si_publish_unit_analytics returned an invalid response")

    def process_message(self, event: dict[str, Any], source_kind: str) -> tuple[ParseResult | None, str]:
        saved = self.save_message(event)
        write_status = str(saved.get("_si_write_status", "UNKNOWN"))
        if write_status == "IGNORED_DELETED" or saved.get("is_deleted", False):
            return None, "IGNORED_DELETED"
        parsed = self._parse_and_persist_current(
            str(saved["message_id"]), source_kind, saved
        )
        return parsed, "PERSISTED"
