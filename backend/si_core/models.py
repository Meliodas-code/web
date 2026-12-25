from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Literal

SemanticEmojiType = Literal["UNIT", "TRAIT", "PLUS", "FOR", "IGNORE"]

@dataclass(frozen=True)
class EmojiMapping:
    token: str
    emoji_type: SemanticEmojiType
    unit_id: int | None = None
    display_name: str = ""
    verified: bool = False

@dataclass
class ParseResult:
    message_type: str
    parser_status: str
    confidence: float
    offered_items: list[dict[str, Any]] = field(default_factory=list)
    requested_items: list[dict[str, Any]] = field(default_factory=list)
    unknown_emojis: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    parser_version: str = "1.0.0"

    def as_trade_log_payload(self) -> dict[str, Any]:
        return {"trade_type": self.message_type, "offered_items": self.offered_items,
                "requested_items": self.requested_items, "confidence_score": self.confidence,
                "parser_version": self.parser_version, "is_current_version": True,
                "confirmation_message_ids": [], "confirmed_by_discord_ids": []}
