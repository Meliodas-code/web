from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from supabase import Client

from .models import EmojiMapping, ParseResult
from .parser import parse_trade_message


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
        existing = (self.client.table("discord_messages").select("*")
                    .eq("message_id", event["message_id"]).limit(1).execute().data)
        now = _utc_now()
        payload = {
            "message_id": str(event["message_id"]),
            "guild_id": str(event["guild_id"]) if event.get("guild_id") else None,
            "channel_id": str(event["channel_id"]),
            "author_discord_id": str(event["author_discord_id"]),
            "author_name": event.get("author_name") or "",
            "content_original": event.get("content_original", event.get("content_current", "")),
            "content_current": event.get("content_current", ""),
            "discord_created_at": event["discord_created_at"],
            "discord_edited_at": event.get("discord_edited_at"),
            "last_received_at": now,
            "message_type": event.get("message_type", "UNKNOWN"),
        }
        if not existing:
            payload["received_at"] = now
            payload["parser_status"] = "PENDING"
            return self.client.table("discord_messages").insert(payload).execute().data[0]

        old = existing[0]
        # Discord can deliver an older cached edit after a newer edit or delete.
        # Never let that stale event overwrite the latest stored body.
        if old.get("is_deleted", False):
            return old
        old_edited_at = _as_utc_datetime(old.get("discord_edited_at"))
        incoming_edited_at = _as_utc_datetime(event.get("discord_edited_at"))
        if old_edited_at and (
            incoming_edited_at is None or incoming_edited_at <= old_edited_at
        ) and old.get("content_current") != payload["content_current"]:
            self.client.table("discord_messages").update({
                "last_received_at": now
            }).eq("message_id", payload["message_id"]).execute()
            return old

        if old.get("content_current") != payload["content_current"]:
            # The first-seen content is immutable; only content_current changes.
            payload["content_original"] = old.get("content_original") or payload["content_original"]
            revision = {
                "message_id": payload["message_id"],
                "revision_number": int(old.get("edit_count") or 0) + 1,
                "content_text": old.get("content_current") or "",
                "discord_edited_at": event.get("discord_edited_at"),
            }
            self.client.table("message_revisions").insert(revision).execute()
            payload["edit_count"] = revision["revision_number"]
            payload["parser_status"] = "PENDING"
        else:
            # Duplicate gateway delivery: update receipt time only, do not create a revision.
            payload = {"last_received_at": now}
        return (self.client.table("discord_messages").update(payload)
                .eq("message_id", payload.get("message_id", old["message_id"]))
                .execute().data[0])

    def record_unknown_emojis(self, tokens: Iterable[str], message_id: str) -> None:
        for token in set(tokens):
            emoji_id, unicode_token = _custom_parts(token)
            if emoji_id:
                query = self.client.table("emoji_discovery_log").select("id,frequency_count,sample_message_ids").eq("discord_emoji_id", emoji_id).limit(1).execute().data
            else:
                query = self.client.table("emoji_discovery_log").select("id,frequency_count,sample_message_ids").eq("normalized_unicode", unicode_token).limit(1).execute().data
            if query:
                row = query[0]
                ids = list(row.get("sample_message_ids") or [])
                is_new_message = message_id not in ids
                if is_new_message and len(ids) < 100:
                    ids.append(message_id)
                self.client.table("emoji_discovery_log").update({
                    "last_seen_at": _utc_now(),
                    "frequency_count": int(row.get("frequency_count") or 0) + (1 if is_new_message else 0),
                    "sample_message_ids": ids,
                }).eq("id", row["id"]).execute()
            else:
                payload = {
                    "emoji_type": "CUSTOM" if emoji_id else "UNICODE",
                    "discord_emoji_id": emoji_id,
                    "raw_emoji_string": None if emoji_id else token,
                    "normalized_unicode": unicode_token if not emoji_id else None,
                    "sample_message_ids": [message_id],
                    "status": "UNMAPPED",
                }
                self.client.table("emoji_discovery_log").insert(payload).execute()

    def persist_parse(self, message_id: str, result: ParseResult) -> None:
        parser_status = "PROCESSED" if result.parser_status == "PARSED" else "REVIEW"
        self.client.table("discord_messages").update({
            "message_type": result.message_type,
            "parser_status": parser_status,
            "parser_confidence": result.confidence,
            "parser_version": result.parser_version,
        }).eq("message_id", str(message_id)).execute()

        # Keep older parser-version rows for audit, but only one version is current.
        self.client.table("trades_log").update({"is_current_version": False}).eq(
            "discord_message_id", str(message_id)).eq("is_current_version", True).execute()
        current = (self.client.table("trades_log").select("id")
                   .eq("discord_message_id", str(message_id))
                   .eq("parser_version", result.parser_version)
                   .limit(1).execute().data)
        payload = result.as_trade_log_payload()
        payload["discord_message_id"] = str(message_id)
        if current:
            self.client.table("trades_log").update(payload).eq("id", current[0]["id"]).execute()
        else:
            self.client.table("trades_log").insert(payload).execute()

    def reprocess_message(self, message_id: str, source_kind: str | None = None) -> ParseResult:
        rows = (self.client.table("discord_messages").select("*")
                .eq("message_id", str(message_id)).limit(1).execute().data)
        if not rows:
            raise ValueError(f"Discord message {message_id} was not found")
        row = rows[0]
        # The channel is authoritative. message_type is parser output and may be
        # UNKNOWN while a completed-trade post awaits manual emoji mapping.
        if source_kind is None:
            source_kind = "COMPLETED_TRADE" if row.get("message_type") == "AGREEMENT" else "TRADE_OFFER"
        if source_kind not in {"TRADE_OFFER", "COMPLETED_TRADE"}:
            raise ValueError("Unsupported source_kind")
        parsed = parse_trade_message(
            row.get("content_current") or "",
            self.load_verified_emoji_mappings(),
            source_kind=source_kind,
        )
        self.record_unknown_emojis(parsed.unknown_emojis, str(message_id))
        self.persist_parse(str(message_id), parsed)
        return parsed



    def get_unit_ids_for_message(self, message_id: str) -> set[int]:
        rows = (self.client.table("trades_log").select("offered_items,requested_items")
            .eq("discord_message_id", str(message_id)).eq("is_current_version", True)
            .limit(1).execute().data or [])
        if not rows:
            return set()
        row = rows[0]
        return _unit_ids(row, "offered_items") | _unit_ids(row, "requested_items")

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
                               reaction_key: str, reaction_count: int) -> None:
        if reaction_key not in {"W", "F", "L"}:
            raise ValueError("Only W/F/L reaction snapshots can be stored")
        self.client.table("trade_reaction_snapshots").insert({
            "message_id": str(message_id),
            "channel_id": str(channel_id),
            "reaction_key": reaction_key,
            "reaction_count": int(reaction_count),
            "captured_at": _utc_now(),
        }).execute()


    def persist_unit_analytics(self, unit: dict[str, Any], observation: dict[str, Any],
                               forecast: dict[str, Any], calculation_date: str | None = None) -> None:
        """Persist daily aggregates and forecasts. Never writes units.valor."""
        from datetime import date, datetime, timedelta, timezone
        from .analytics import (FORMULA_VERSION, MIN_MARKET_OBSERVATIONS, prediction_history_payload, build_market_statistics)

        day = calculation_date or datetime.now(timezone.utc).date().isoformat()
        next_day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        unit_id = int(unit["id"])
        offers = int(observation.get("offers", 0))
        looking = int(observation.get("looking_for", 0))
        confirmed = int(observation.get("confirmed_trades", 0))
        users = int(observation.get("unique_users", 0))
        obs_count = int(observation.get("observation_count", 0))
        avg_confidence = float(observation.get("avg_parser_confidence", 0.0))

        self.client.table("market_history").upsert({
            "unit_id": unit_id, "period_start": day, "period_end": day,
            "granularity": "DAILY", "total_offers": offers,
            "total_lookings_for": looking, "unique_users_active": users,
            "confirmed_trades": confirmed, "avg_confidence_score": avg_confidence,
            "sufficient_data": obs_count >= MIN_MARKET_OBSERVATIONS, "formula_version": FORMULA_VERSION,
        }, on_conflict="unit_id,period_start,granularity").execute()

        stats = build_market_statistics(observation)
        self.client.table("market_statistics").upsert({
            "unit_id": unit_id, "calculation_date": day, **stats,
        }, on_conflict="unit_id,calculation_date").execute()

        expiry = datetime.combine(
            date.fromisoformat(day) + timedelta(days=int(forecast["horizon_days"])),
            datetime.min.time(), tzinfo=timezone.utc
        ).isoformat()
        prediction_payload = {
            "unit_id": unit_id,
            "trend_direction": forecast["trend_direction"],
            "estimated_value": int(forecast["estimated_value"]),
            "confidence_score": float(forecast["confidence_score"]),
            "horizon_days": int(forecast["horizon_days"]),
            "model_version": forecast["model_version"],
            "reasoning": forecast["reasoning"],
            "sufficient_data": bool(forecast["sufficient_data"]),
            "is_active": True, "expires_at": expiry,
        }
        same_day = (self.client.table("predictions").select("id")
            .eq("unit_id", unit_id).eq("model_version", forecast["model_version"])
            .gte("created_at", day + "T00:00:00+00:00")
            .lt("created_at", next_day + "T00:00:00+00:00")
            .limit(1).execute().data)
        self.client.table("predictions").update({"is_active": False}).eq(
            "unit_id", unit_id).eq("is_active", True).execute()
        if same_day:
            prediction = self.client.table("predictions").update(prediction_payload).eq(
                "id", same_day[0]["id"]).execute().data[0]
        else:
            prediction = self.client.table("predictions").insert(prediction_payload).execute().data[0]

        history_payload = prediction_history_payload(
            forecast, str(unit.get("nombre") or unit.get("nombre_en") or unit_id)
        )
        history_rows = (self.client.table("prediction_history").select(
            "id,evaluation_revision,predicted_value,predicted_trend,official_value_at_issue,horizon_days,model_version"
        ).eq("prediction_id", prediction["id"])
         .order("evaluation_revision", desc=True).limit(1).execute().data)
        latest_history = history_rows[0] if history_rows else None
        same_forecast = bool(latest_history) and (
            int(latest_history["predicted_value"]) == int(history_payload["predicted_value"])
            and latest_history["predicted_trend"] == history_payload["predicted_trend"]
            and int(latest_history["official_value_at_issue"]) == int(history_payload["official_value_at_issue"])
            and int(latest_history["horizon_days"]) == int(history_payload["horizon_days"])
            and latest_history["model_version"] == history_payload["model_version"]
        )
        if not same_forecast:
            history_payload["prediction_id"] = prediction["id"]
            history_payload["evaluation_revision"] = (
                int(latest_history["evaluation_revision"]) + 1 if latest_history else 1
            )
            self.client.table("prediction_history").insert(history_payload).execute()


        recommendation = forecast["recommendation"]
        recommendation_payload = {
            "unit_id": unit_id, "action": recommendation["action"],
            "explanation": recommendation["explanation"],
            "confidence": float(recommendation["confidence"]),
            "sufficient_data": bool(forecast["sufficient_data"]),
            "model_version": forecast["model_version"],
            "is_active": True, "expires_at": expiry,
        }
        same_day_recommendation = (self.client.table("trade_recommendations").select("id")
            .eq("unit_id", unit_id).eq("model_version", forecast["model_version"])
            .gte("created_at", day + "T00:00:00+00:00")
            .lt("created_at", next_day + "T00:00:00+00:00")
            .limit(1).execute().data)
        self.client.table("trade_recommendations").update({"is_active": False}).eq(
            "unit_id", unit_id).eq("is_active", True).execute()
        if same_day_recommendation:
            self.client.table("trade_recommendations").update(recommendation_payload).eq(
                "id", same_day_recommendation[0]["id"]).execute()
        else:
            self.client.table("trade_recommendations").insert(recommendation_payload).execute()

    def process_message(self, event: dict[str, Any], source_kind: str) -> ParseResult:
        saved = self.save_message(event)
        mappings = self.load_verified_emoji_mappings()
        # Parse the persisted body, not the incoming event body: save_message may
        # have rejected a stale edit or a delayed event for an already deleted post.
        parsed = parse_trade_message(
            saved.get("content_current") or "",
            mappings,
            source_kind=source_kind,
        )
        self.record_unknown_emojis(parsed.unknown_emojis, str(event["message_id"]))
        self.persist_parse(str(saved["message_id"]), parsed)
        return parsed
