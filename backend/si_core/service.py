from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contracts import validate_message_event, validate_reaction_event
from .market import calculate_wfl_summary
from .repository import SupabaseRepository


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

        parsed = self.repository.process_message(event, source_kind)
        return {
            "status": "REVIEW" if parsed.parser_status != "PARSED" else "PROCESSED",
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
        self.repository.mark_message_deleted(str(message_id))
        return {"status": "DELETED_FLAGGED"}

    def reprocess_after_manual_emoji_mapping(self, message_id: str) -> dict[str, Any]:
        parsed = self.repository.reprocess_message(str(message_id))
        return {
            "status": "REVIEW" if parsed.parser_status != "PARSED" else "PROCESSED",
            "message_type": parsed.message_type,
            "unknown_emojis": parsed.unknown_emojis,
            "warnings": parsed.warnings,
        }


    def reprocess_review_queue(self, limit: int = 200) -> dict[str, int]:
        return self.repository.reprocess_review_queue(limit=limit)

    def handle_reaction_snapshot(self, raw_event: dict[str, Any]) -> dict[str, Any]:
        event = validate_reaction_event(raw_event)
        if str(event["channel_id"]) != self.config.completed_trades_channel_id:
            raise ValueError("W/F/L snapshots are restricted to the configured completed-trades channel")
        if event.get("guild_id") and str(event["guild_id"]) != self.config.guild_id:
            raise ValueError("Reaction belongs to an unexpected Discord guild")
        summary = calculate_wfl_summary(
            [{"key": event["emoji_key"], "count": event["count"]}],
            min_votes=1,
        )
        category = str(event["emoji_key"]).upper()
        if category not in {"W", "F", "L"}:
            return {"status": "IGNORED", "reason": "not_a_wfl_reaction"}
        self.repository.save_reaction_snapshot(
            message_id=event["message_id"],
            channel_id=event["channel_id"],
            reaction_key=category,
            reaction_count=event["count"],
        )
        return {"status": "SAVED", "reaction_summary": summary}
