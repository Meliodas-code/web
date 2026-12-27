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


def test_reaction_snapshot_forwards_gateway_observation_time_and_zero_count(monkeypatch):
    class Query:
        def select(self, *_args): return self
        def eq(self, *_args): return self
        def limit(self, *_args): return self
        def execute(self):
            return SimpleNamespace(data=[{
                "message_id": "m-1", "channel_id": "completed", "is_deleted": False,
            }])

    class Client:
        def table(self, _name): return Query()

    class Repository:
        client = Client()
        def __init__(self):
            self.saved = None
        def save_reaction_snapshot(self, **kwargs):
            self.saved = kwargs
            return "SAVED"
        def get_unit_ids_for_message(self, _message_id):
            return set()

    repository = Repository()
    service = _service(repository)
    monkeypatch.setattr(service_module, "run_incremental_analytics_for_units", lambda *_args: None)

    result = service.handle_reaction_snapshot({
        "message_id": "m-1",
        "guild_id": "guild",
        "channel_id": "completed",
        "emoji_key": "W",
        "count": 0,
        "is_completed_trade_channel": True,
        "captured_at": "2026-12-26T13:00:00+01:00",
    })

    assert result["status"] == "SAVED"
    assert repository.saved == {
        "message_id": "m-1",
        "channel_id": "completed",
        "reaction_key": "W",
        "reaction_count": 0,
        "captured_at": "2026-12-26T12:00:00+00:00",
    }


def test_recovery_candidates_are_bounded_to_configured_channel_and_utc_window():
    class RecoveryRepository(FakeRepository):
        def __init__(self):
            super().__init__()
            self.recovery_args = None
        def list_recovery_candidates(self, *args):
            self.recovery_args = args
            return [{"message_id": "m-2", "channel_id": "trade"}]

    repository = RecoveryRepository()
    service = _service(repository)
    rows = service.get_recovery_candidates(
        "trade",
        "2026-12-26T10:00:00+01:00",
        "2026-12-26T12:00:00+01:00",
        limit=5000,
    )

    assert rows == [{"message_id": "m-2", "channel_id": "trade"}]
    assert repository.recovery_args == (
        "guild", "trade", "2026-12-26T10:00:00+01:00",
        "2026-12-26T12:00:00+01:00", 1000,
    )


def test_recovery_candidates_reject_unconfigured_channel_and_naive_dates():
    service = _service(FakeRepository())
    try:
        service.get_recovery_candidates(
            "random", "2026-12-26T10:00:00+00:00", "2026-12-26T12:00:00+00:00"
        )
    except ValueError as exc:
        assert "not configured" in str(exc)
    else:
        raise AssertionError("Unconfigured recovery channel must be rejected")

    try:
        service.get_recovery_candidates(
            "trade", "2026-12-26T10:00:00", "2026-12-26T12:00:00+00:00"
        )
    except ValueError as exc:
        assert "timezone" in str(exc)
    else:
        raise AssertionError("Timezone-naive recovery window must be rejected")


def test_pending_queue_retries_rows_independently_and_keeps_failures_retryable(monkeypatch):
    class PendingRepository(FakeRepository):
        def list_pending_messages(self, limit):
            assert limit == 50
            return [
                {"message_id": "bad-message", "channel_id": "trade"},
                {"message_id": "good-message", "channel_id": "completed"},
            ]

        def get_unit_ids_for_message(self, message_id):
            return {11} if message_id == "good-message" else set()

        def reprocess_message(self, message_id, source_kind=None):
            if message_id == "bad-message":
                raise RuntimeError("temporary parser persistence failure")
            assert source_kind == "COMPLETED_TRADE"
            return _parsed()

    repository = PendingRepository()
    service = _service(repository)
    analytics_calls = []
    monkeypatch.setattr(
        service_module,
        "run_incremental_analytics_for_units",
        lambda _repo, ids: analytics_calls.append(set(ids)),
    )

    result = service.reprocess_pending_queue(limit=50)

    assert result == {
        "scanned": 2,
        "processed": 1,
        "review": 0,
        "failed": 1,
    }
    assert analytics_calls == [{11, 22}]


def test_stale_reaction_snapshot_is_ignored_without_recalculating_analytics(monkeypatch):
    class Query:
        def select(self, *_args): return self
        def eq(self, *_args): return self
        def limit(self, *_args): return self
        def execute(self):
            return SimpleNamespace(data=[{
                "message_id": "m-1", "channel_id": "completed", "is_deleted": False,
            }])

    class Client:
        def table(self, _name): return Query()

    class Repository:
        client = Client()
        def save_reaction_snapshot(self, **_kwargs):
            return "STALE"

    repository = Repository()
    service = _service(repository)
    analytics_calls = []
    monkeypatch.setattr(
        service_module, "run_incremental_analytics_for_units",
        lambda *_args: analytics_calls.append(True),
    )
    result = service.handle_reaction_snapshot({
        "message_id": "m-1", "guild_id": "guild", "channel_id": "completed",
        "emoji_key": "W", "count": 2, "is_completed_trade_channel": True,
        "captured_at": "2026-12-26T13:00:00+00:00",
    })
    assert result == {"status": "IGNORED", "reason": "stale_reaction_snapshot"}
    assert analytics_calls == []


def test_wfl_snapshot_requests_retry_when_analytics_refresh_is_partial(monkeypatch):
    class Query:
        def select(self, *_args): return self
        def eq(self, *_args): return self
        def limit(self, *_args): return self
        def execute(self):
            return SimpleNamespace(data=[{
                "message_id": "m-1", "channel_id": "completed", "is_deleted": False,
            }])

    class Client:
        def table(self, _name): return Query()

    class Repository:
        client = Client()
        def __init__(self): self.saved = []
        def save_reaction_snapshot(self, **kwargs):
            self.saved.append(kwargs)
            return "SAVED"
        def get_unit_ids_for_message(self, _message_id): return {11}

    repository = Repository()
    service = _service(repository)
    monkeypatch.setattr(
        service_module,
        "run_incremental_analytics_for_units",
        lambda _repo, ids: {
            "units_refreshed": 0, "units_skipped": 0, "units_failed": 1,
        },
    )

    result = service.handle_reaction_snapshot({
        "message_id": "m-1", "guild_id": "guild", "channel_id": "completed",
        "emoji_key": "W", "count": 3, "is_completed_trade_channel": True,
        "captured_at": "2026-12-26T13:00:00+00:00",
    })

    assert result["status"] == "RETRY_ANALYTICS"
    assert result["analytics_refresh"]["units_failed"] == 1
    assert repository.saved[0]["captured_at"] == "2026-12-26T13:00:00+00:00"




def test_reaction_count_rejects_fractional_and_boolean_values():
    from si_core.contracts import validate_reaction_event

    base = {
        "message_id": "m-1",
        "channel_id": "completed",
        "emoji_key": "W",
        "is_completed_trade_channel": True,
    }
    for invalid_count in (1.5, True, "2"):
        try:
            validate_reaction_event({**base, "count": invalid_count})
        except ValueError as exc:
            assert "integer" in str(exc)
        else:
            raise AssertionError(f"Invalid reaction count accepted: {invalid_count!r}")
