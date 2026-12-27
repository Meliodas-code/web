from __future__ import annotations
from datetime import datetime, timezone
from typing import Any

MESSAGE_FIELDS={"message_id","guild_id","channel_id","author_discord_id","author_name","content_original","content_current","discord_created_at"}

def validate_message_event(event: dict[str, Any]) -> dict[str, Any]:
    missing=sorted(MESSAGE_FIELDS-event.keys())
    if missing: raise ValueError(f"Missing message event fields: {', '.join(missing)}")
    for key in ("message_id","channel_id","author_discord_id"):
        if not str(event[key]).strip(): raise ValueError(f"{key} cannot be empty")
    datetime.fromisoformat(str(event["discord_created_at"]).replace("Z","+00:00"))
    if event.get("discord_edited_at") is not None:
        datetime.fromisoformat(str(event["discord_edited_at"]).replace("Z","+00:00"))
    return {**event,"guild_id":str(event["guild_id"]) if event["guild_id"] is not None else None,
            "message_id":str(event["message_id"]),"channel_id":str(event["channel_id"]),
            "author_discord_id":str(event["author_discord_id"])}

def validate_reaction_event(event: dict[str, Any]) -> dict[str, Any]:
    required={"message_id","channel_id","emoji_key","count","is_completed_trade_channel"}
    missing=sorted(required-event.keys())
    if missing: raise ValueError(f"Missing reaction event fields: {', '.join(missing)}")
    if not event["is_completed_trade_channel"]: raise ValueError("W/F/L reactions are only accepted for completed-trade channel posts")
    raw_count = event["count"]
    if isinstance(raw_count, bool) or not isinstance(raw_count, int):
        raise ValueError("Reaction count must be an integer")
    count = raw_count
    if count < 0: raise ValueError("Reaction count cannot be negative")
    captured_at = event.get("captured_at")
    if captured_at is None:
        captured = datetime.now(timezone.utc)
    else:
        captured = datetime.fromisoformat(str(captured_at).replace("Z", "+00:00"))
        if captured.tzinfo is None:
            raise ValueError("captured_at must include a timezone")
        captured = captured.astimezone(timezone.utc)
    return {
        **event,
        "message_id": str(event["message_id"]),
        "channel_id": str(event["channel_id"]),
        "count": count,
        "captured_at": captured.isoformat(),
    }
