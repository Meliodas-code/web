from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .contracts import validate_message_event, validate_reaction_event
from .market import calculate_wfl_summary
from .repository import SupabaseRepository
from .worker import run_incremental_analytics_for_units


@dataclass(frozen=True)
class DiscordSourceConfig:
    guild_id: str
    trade_channel_id: str
    completed_trades_channel_id: str


class SorcererIntelligenceService:
    """Application boundary used by a Discord adapter; contains no Discord SDK code."""

    def __init__(self, repository: SupabaseRepository, config: DiscordSourceConfig):
        self.repository = repository
        self.config = config

    def handle_message(self, raw_event: dict[str, Any]) -> dict[str, Any]:
        event = validate_message_event(raw_event)
        if str(event.get("guild_id")) != self.config.guild_id:
            return {"status": "IGNORED", "reason": "guild_not_configured"}
        channel_id = str(event["channel_id"])
        if channel_id == self.config.trade_channel_id:
            source_kind = "TRADE_OFFER"
        elif channel_id == self.config.completed_trades_channel_id:
            source_kind = "COMPLETED_TRADE"
        else:
            return {"status": "IGNORED", "reason": "channel_not_configured"}

        previous_unit_ids = self.repository.get_unit_ids_for_message(str(event["message_id"]))
        parsed, persistence_status = self.repository.process_message(event, source_kind)
        if persistence_status == "IGNORED_DELETED":
            return {"status": "IGNORED", "reason": "source_message_deleted"}
        if persistence_status != "PERSISTED" or parsed is None:
            return {"status": "RETRY", "reason": "message_changed_during_parse"}
        affected_unit_ids = set(previous_unit_ids)
        affected_unit_ids.update(item["unit_id"] for item in parsed.offered_items + parsed.requested_items)
        analytics_refresh = run_incremental_analytics_for_units(self.repository, affected_unit_ids) or {} or {}
        return {
            "status": (
                "RETRY_ANALYTICS" if analytics_refresh.get("units_failed", 0)
                else "REVIEW" if parsed.parser_status != "PARSED" else "PROCESSED"
            ),
            **({"analytics_refresh": analytics_refresh} if analytics_refresh.get("units_failed", 0) else {}),
            "message_type": parsed.message_type,
            "confidence": parsed.confidence,
            "unknown_emojis": parsed.unknown_emojis,
            "warnings": parsed.warnings,
        }

    def handle_message_deleted(self, message_id: str, guild_id: str, channel_id: str) -> dict[str, Any]:
        if str(guild_id) != self.config.guild_id:
            return {"status": "IGNORED", "reason": "guild_not_configured"}
        if str(channel_id) not in {self.config.trade_channel_id, self.config.completed_trades_channel_id}:
            return {"status": "IGNORED", "reason": "channel_not_configured"}
        affected_unit_ids = self.repository.get_unit_ids_for_message(str(message_id))
        self.repository.mark_message_deleted(str(message_id))
        analytics_refresh = run_incremental_analytics_for_units(self.repository, affected_unit_ids) or {} or {}
        return {
            "status": "RETRY_ANALYTICS" if analytics_refresh.get("units_failed", 0) else "DELETED_FLAGGED",
            **({"analytics_refresh": analytics_refresh} if analytics_refresh.get("units_failed", 0) else {}),
        }

    def get_recovery_candidates(
        self, channel_id: str, after: str, before: str, limit: int = 500
    ) -> list[dict[str, Any]]:
        """Return stored, non-deleted messages for bounded Discord reconciliation."""
        channel_id = str(channel_id)
        if channel_id not in {self.config.trade_channel_id, self.config.completed_trades_channel_id}:
            raise ValueError("Recovery channel is not configured for Sorcerer Intelligence")
        start = datetime.fromisoformat(str(after).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(before).replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("Recovery window timestamps must include a timezone")
        if start >= end:
            raise ValueError("Recovery window start must be earlier than its end")
        bounded_limit = max(1, min(int(limit), 1000))
        return self.repository.list_recovery_candidates(
            self.config.guild_id, channel_id, start.isoformat(), end.isoformat(), bounded_limit
        )

    def _source_kind_for_channel(self, channel_id: str) -> str:
        if str(channel_id) == self.config.trade_channel_id:
            return "TRADE_OFFER"
        if str(channel_id) == self.config.completed_trades_channel_id:
            return "COMPLETED_TRADE"
        raise ValueError("Message channel is not configured for Sorcerer Intelligence")

    def reprocess_after_manual_emoji_mapping(self, message_id: str) -> dict[str, Any]:
        rows = (self.repository.client.table("discord_messages").select("channel_id")
            .eq("message_id", str(message_id)).limit(1).execute().data or [])
        if not rows:
            raise ValueError(f"Discord message {message_id} was not found")
        source_kind = self._source_kind_for_channel(str(rows[0]["channel_id"]))
        affected_unit_ids = self.repository.get_unit_ids_for_message(message_id)
        parsed = self.repository.reprocess_message(message_id, source_kind=source_kind)
        affected_unit_ids.update(item["unit_id"] for item in parsed.offered_items + parsed.requested_items)
        analytics_refresh = run_incremental_analytics_for_units(self.repository, affected_unit_ids) or {} or {}
        return {
            "status": (
                "RETRY_ANALYTICS" if analytics_refresh.get("units_failed", 0)
                else "REVIEW" if parsed.parser_status != "PARSED" else "PROCESSED"
            ),
            **({"analytics_refresh": analytics_refresh} if analytics_refresh.get("units_failed", 0) else {}),
            "message_type": parsed.message_type,
            "unknown_emojis": parsed.unknown_emojis,
            "warnings": parsed.warnings,
        }

    def reprocess_pending_queue(self, limit: int = 200) -> dict[str, Any]:
        """Retry durable PENDING parser rows left by interrupted/failed processing.

        Each row is isolated: one poison message cannot block later messages.
        PostgreSQL edit_count locking makes a concurrent edit safe to re-read.
        """
        rows = self.repository.list_pending_messages(limit=limit)
        affected_unit_ids: set[int] = set()
        processed = 0
        review = 0
        failed = 0
        for row in rows:
            message_id = str(row["message_id"])
            try:
                affected_unit_ids.update(self.repository.get_unit_ids_for_message(message_id))
                source_kind = self._source_kind_for_channel(str(row["channel_id"]))
                parsed = self.repository.reprocess_message(message_id, source_kind=source_kind)
                affected_unit_ids.update(
                    item["unit_id"] for item in parsed.offered_items + parsed.requested_items
                )
                if parsed.parser_status == "PARSED":
                    processed += 1
                else:
                    review += 1
            except Exception:
                # Keep the database row PENDING; a later bounded pass can retry it.
                failed += 1
        analytics_refresh = run_incremental_analytics_for_units(self.repository, affected_unit_ids) or {}
        return {
            "scanned": len(rows),
            **({"analytics_refresh": analytics_refresh} if analytics_refresh.get("units_failed", 0) else {}),
            "processed": processed,
            "review": review,
            "failed": failed,
        }

    def reprocess_review_queue(self, limit: int = 200) -> dict[str, Any]:
        rows = (self.repository.client.table("discord_messages").select("message_id,channel_id")
            .eq("parser_status", "REVIEW").eq("is_deleted", False)
            .order("received_at").limit(max(1, min(int(limit), 1000))).execute().data or [])
        affected_unit_ids: set[int] = set()
        processed = 0
        still_review = 0
        failed = 0
        for row in rows:
            message_id = str(row["message_id"])
            try:
                affected_unit_ids.update(self.repository.get_unit_ids_for_message(message_id))
                source_kind = self._source_kind_for_channel(str(row["channel_id"]))
                parsed = self.repository.reprocess_message(message_id, source_kind=source_kind)
                affected_unit_ids.update(
                    item["unit_id"] for item in parsed.offered_items + parsed.requested_items
                )
                if parsed.parser_status == "PARSED":
                    processed += 1
                else:
                    still_review += 1
            except Exception:
                # A single malformed/stale row must not stop the rest of the manual queue.
                failed += 1
        analytics_refresh = run_incremental_analytics_for_units(self.repository, affected_unit_ids) or {}
        return {
            "scanned": len(rows),
            **({"analytics_refresh": analytics_refresh} if analytics_refresh.get("units_failed", 0) else {}),
            "processed": processed,
            "still_review": still_review,
            "failed": failed,
        }

    def handle_reaction_snapshot(self, raw_event: dict[str, Any]) -> dict[str, Any]:
        event = validate_reaction_event(raw_event)
        if str(event["channel_id"]) != self.config.completed_trades_channel_id:
            raise ValueError("W/F/L snapshots are restricted to the configured completed-trades channel")
        if event.get("guild_id") and str(event["guild_id"]) != self.config.guild_id:
            raise ValueError("Reaction belongs to an unexpected Discord guild")

        category = str(event["emoji_key"]).upper()
        if category not in {"W", "F", "L"}:
            return {"status": "IGNORED", "reason": "not_a_wfl_reaction"}

        # trade_reaction_snapshots.message_id references discord_messages.message_id.
        # Gateway reaction events can arrive before this process has ingested the source post.
        message_rows = (self.repository.client.table("discord_messages")
            .select("message_id,channel_id,is_deleted").eq("message_id", event["message_id"])
            .limit(1).execute().data or [])
        if not message_rows:
            return {
                "status": "RETRY_AFTER_MESSAGE_INGEST",
                "reason": "source_message_not_ingested",
            }
        source_message = message_rows[0]
        if str(source_message.get("channel_id")) != str(event["channel_id"]):
            raise ValueError("Reaction channel does not match the stored source message channel")
        if source_message.get("is_deleted", False):
            return {"status": "IGNORED", "reason": "source_message_deleted"}

        summary = calculate_wfl_summary(
            [{"key": category, "count": event["count"]}],
            min_votes=1,
        )
        snapshot_status = self.repository.save_reaction_snapshot(
            message_id=event["message_id"],
            channel_id=event["channel_id"],
            reaction_key=category,
            reaction_count=event["count"],
            captured_at=event["captured_at"],
        )
        if snapshot_status == "SOURCE_NOT_READY":
            return {
                "status": "RETRY_AFTER_MESSAGE_INGEST",
                "reason": "source_message_not_ingested",
            }
        if snapshot_status == "SOURCE_DELETED":
            return {"status": "IGNORED", "reason": "source_message_deleted"}
        if snapshot_status == "STALE":
            return {"status": "IGNORED", "reason": "stale_reaction_snapshot"}

        affected_unit_ids = self.repository.get_unit_ids_for_message(str(event["message_id"]))
        analytics_refresh = run_incremental_analytics_for_units(self.repository, affected_unit_ids) or {}
        return {
            "status": "RETRY_ANALYTICS" if analytics_refresh.get("units_failed", 0) else "SAVED",
            **({"analytics_refresh": analytics_refresh} if analytics_refresh.get("units_failed", 0) else {}),
            "reaction_summary": summary,
        }
