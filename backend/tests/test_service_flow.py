from __future__ import annotations

from types import SimpleNamespace

import si_core.service as service_module
from si_core.service import DiscordSourceConfig, SorcererIntelligenceService


def _event(*, guild_id="guild", channel_id="trade", message_id="m-1"):
    return {
        "message_id": message_id,
        "guild_id": guild_id,
        "channel_id": channel_id,
        "author_discord_id": "user-1",
        "author_name": "Trader",
        "content_original": "<:unit_a:101> FOR <:unit_b:102>",
        "content_current": "<:unit_a:101> FOR <:unit_b:102>",
        "discord_created_at": "2026-12-26T10:00:00+00:00",
    }


def _parsed():
    return SimpleNamespace(
        parser_status="PARSED",
        message_type="OFFER",
        confidence=0.98,
        unknown_emojis=[],
        warnings=[],
        offered_items=[{"unit_id": 11}],
        requested_items=[{"unit_id": 22}],
    )


class FakeRepository:
    def __init__(self):
        self.processed = []
        self.previous_units = {11, 33}

    def get_unit_ids_for_message(self, message_id):
        assert message_id == "m-1"
        return set(self.previous_units)

    def process_message(self, event, source_kind):
        self.processed.append((event, source_kind))
        return _parsed(), "PERSISTED"


def _service(repository):
    return SorcererIntelligenceService(
        repository,
        DiscordSourceConfig(
            guild_id="guild",
            trade_channel_id="trade",
            completed_trades_channel_id="completed",
        ),
    )


def test_message_from_unconfigured_guild_or_channel_is_ignored(monkeypatch):
    repository = FakeRepository()
    service = _service(repository)
    analytics_calls = []
    monkeypatch.setattr(
        service_module,
        "run_incremental_analytics_for_units",
        lambda _repo, ids: analytics_calls.append(set(ids)),
    )

    wrong_guild = service.handle_message(_event(guild_id="other-guild"))
    wrong_channel = service.handle_message(_event(channel_id="random"))

    assert wrong_guild == {"status": "IGNORED", "reason": "guild_not_configured"}
    assert wrong_channel == {"status": "IGNORED", "reason": "channel_not_configured"}
    assert repository.processed == []
    assert analytics_calls == []


def test_trade_channel_message_routes_to_core_and_refreshes_old_and_new_units(monkeypatch):
    repository = FakeRepository()
    service = _service(repository)
    analytics_calls = []
    monkeypatch.setattr(
        service_module,
        "run_incremental_analytics_for_units",
        lambda _repo, ids: analytics_calls.append(set(ids)),
    )

    result = service.handle_message(_event())

    assert repository.processed[0][1] == "TRADE_OFFER"
    assert result == {
        "status": "PROCESSED",
        "message_type": "OFFER",
        "confidence": 0.98,
        "unknown_emojis": [],
        "warnings": [],
    }
    # Unit 33 was in the old parse; 11 and 22 are in the new parse.
    assert analytics_calls == [{11, 22, 33}]


def test_completed_channel_message_is_reported_agreement_source(monkeypatch):
    repository = FakeRepository()
    service = _service(repository)
    monkeypatch.setattr(
        service_module,
        "run_incremental_analytics_for_units",
        lambda *_args: None,
    )

    result = service.handle_message(_event(channel_id="completed"))

    assert repository.processed[0][1] == "COMPLETED_TRADE"
    assert result["status"] == "PROCESSED"
