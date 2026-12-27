from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from discord_adapter.__main__ import SorcererBot, _emoji_matches, load_config


def test_missing_secret_fails_without_exposing_any_secret(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "do-not-print-this")
    with pytest.raises(ValueError) as error:
        load_config()
    assert "DISCORD_TOKEN" in str(error.value)
    assert "do-not-print-this" not in str(error.value)


def test_config_uses_existing_discord_ids_and_default_reaction_labels(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "dummy-token")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "dummy-service-key")
    config = load_config()
    assert config["guild_id"] == "1231455183632994384"
    assert config["trade_channel_id"] == "1231458151514247168"
    assert config["completed_channel_id"] == "1231458313259188224"
    assert (config["w_emoji"], config["f_emoji"], config["l_emoji"]) == ("W", "F", "L")
    assert config["recovery_enabled"] is True
    assert config["recovery_lookback_hours"] == 24
    assert config["recovery_max_messages"] == 500


def test_emoji_match_accepts_configured_name_or_custom_emoji_id():
    emoji = SimpleNamespace(name="W", id=987654, __str__=lambda self: "<:win:987654>")
    assert _emoji_matches(emoji, "W")
    assert _emoji_matches(emoji, "987654")
    assert not _emoji_matches(emoji, "F")


def test_adapter_ignores_unconfigured_guild_and_channels():
    config = {
        "guild_id": "1",
        "trade_channel_id": "2",
        "completed_channel_id": "3",
        "w_emoji": "W",
        "f_emoji": "F",
        "l_emoji": "L",
    }
    bot = SorcererBot(config, service=object())
    assert bot._allowed(1, 2)
    assert bot._allowed(1, 3)
    assert not bot._allowed(9, 2)
    assert not bot._allowed(1, 99)
    assert not bot._allowed(None, 2)


def test_message_event_keeps_discord_custom_emoji_markup():
    created = SimpleNamespace(
        id=100,
        guild=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=2),
        author=SimpleNamespace(id=3, display_name="Trader", name="trader"),
        content="<:unit:123> FOR <a:other:456>",
        created_at=SimpleNamespace(astimezone=lambda _tz: SimpleNamespace(isoformat=lambda: "2026-12-27T10:00:00+00:00")),
        edited_at=None,
    )
    event = SorcererBot._message_event(created)
    assert event["content_current"] == "<:unit:123> FOR <a:other:456>"
    assert event["content_original"] == event["content_current"]
    assert event["message_id"] == "100"
    assert event["discord_edited_at"] is None


def test_service_call_runs_sync_core_without_blocking_call_contract():
    class FakeBot:
        async def _service_call(self, callback, *args, **kwargs):
            return await asyncio.to_thread(callback, *args, **kwargs)

    result = asyncio.run(FakeBot()._service_call(lambda *, limit: {"limit": limit}, limit=200))
    assert result == {"limit": 200}
