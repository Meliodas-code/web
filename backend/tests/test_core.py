from si_core.models import EmojiMapping
from si_core.parser import parse_trade_message
from si_core.market import calculate_wfl_summary, calculate_market_metrics, classify_trade_recommendation
from si_core.contracts import validate_reaction_event
from si_core.analytics import build_unit_observations, calculate_unit_forecast, build_market_statistics, prediction_history_payload
from si_core.service import SorcererIntelligenceService
from si_core.worker import run_incremental_analytics_for_units, run_daily_analytics, evaluate_due_predictions
from si_core.jobs import main as analytics_job_main

A="<:alpha:111>"; B="<:beta:222>"; C="<:gamma:333>"; PLUS="<:plus:444>"; TRAIT="<:trait:666>"; FOR="<:for:777>"

def mappings():
    return [
        EmojiMapping(A,"UNIT",1,"Alpha",True),
        EmojiMapping(B,"UNIT",2,"Beta",True),
        EmojiMapping(C,"UNIT",3,"Gamma",True),
        EmojiMapping(PLUS,"PLUS",display_name="Plus",verified=True),
        EmojiMapping(TRAIT,"TRAIT",display_name="Trait X",verified=True),
        EmojiMapping(FOR,"FOR",display_name="For",verified=True),
    ]

def test_parse_offer_and_request():
    r=parse_trade_message(f"{A} {PLUS} {B} FOR {C}",mappings())
    assert r.parser_status=="PARSED" and [x["unit_id"] for x in r.offered_items]==[1,2]
    assert [x["unit_id"] for x in r.requested_items]==[3] and r.message_type=="OFFER"

def test_trait_attaches_to_adjacent_previous_unit():
    r=parse_trade_message(f"{A}{TRAIT} FOR {B}",mappings())
    assert r.offered_items[0]["traits"]==["Trait X"]

def test_unknown_custom_emoji_requires_manual_review():
    r=parse_trade_message(f"{A} <:mystery:999> FOR {B}",mappings())
    assert r.parser_status=="NEEDS_REVIEW" and "<:mystery:999>" in r.unknown_emojis

def test_missing_for_never_invents_sides():
    r=parse_trade_message(f"{A} {B}",mappings())
    assert r.parser_status=="NEEDS_REVIEW" and not r.offered_items and not r.requested_items

def test_completed_channel_is_report_not_confirmed():
    assert parse_trade_message(f"{A} FOR {B}",mappings(),"COMPLETED_TRADE").message_type=="AGREEMENT"

def test_wfl_aggregation():
    r=calculate_wfl_summary([{"key":"W","count":3},{"key":"F","count":1},{"key":"L","count":1}],5)
    assert r["w"]==3 and r["win_pct"]==60.0 and r["sufficient_data"]

def test_insufficient_market_sample_no_recommendation():
    r=calculate_market_metrics([{"offers":2,"looking_for":5}],10)
    assert r["status"]=="INSUFFICIENT_SAMPLE" and r["recommendation"]=="NO_RECOMMENDATION"

def test_recommendation_conservative():
    assert classify_trade_recommendation(100,120,1.4,.9,True)["action"]=="ACQUIRE"

def test_wfl_only_completed_channel():
    event={"message_id":"1","channel_id":"2","emoji_key":"W","count":1,"is_completed_trade_channel":False}
    try:
        validate_reaction_event(event)
    except ValueError:
        pass
    else:
        raise AssertionError("W/F/L must be restricted to completed-trade channel")

def test_mapped_for_emoji_can_separate_sides():
    r=parse_trade_message(f"{A} {FOR} {B}",mappings())
    assert r.parser_status=="PARSED"
    assert [x["unit_id"] for x in r.offered_items]==[1]
    assert [x["unit_id"] for x in r.requested_items]==[2]

from si_core.analytics import build_unit_observations, calculate_unit_forecast, build_market_statistics, prediction_history_payload


def test_unit_observations_separate_reported_from_confirmed():
    rows = [
        {"discord_message_id":"m1","trade_type":"OFFER","offered_items":[{"unit_id":7}],"requested_items":[{"unit_id":8}],"confidence_score":0.9,"author_discord_id":"u1"},
        {"discord_message_id":"m2","trade_type":"AGREEMENT","offered_items":[{"unit_id":7}],"requested_items":[{"unit_id":8}],"confidence_score":0.8,"author_discord_id":"u2"},
        {"discord_message_id":"m3","trade_type":"TRADE_CONFIRMED","offered_items":[{"unit_id":7}],"requested_items":[{"unit_id":8}],"confidence_score":1.0,"author_discord_id":"u3"},
    ]
    data = build_unit_observations(rows, {
        "m1": [{"reaction_key":"W","reaction_count":99}],
        "m2": [{"reaction_key":"W","reaction_count":3},{"reaction_key":"L","reaction_count":1}],
    })
    assert data[7]["offers"] == 1
    assert data[7]["reported_agreements"] == 1
    assert data[7]["confirmed_trades"] == 1
    assert data[7]["unique_users"] == 1
    assert data[7]["observation_count"] == 1
    assert data[7]["wfl"]["W"] == 3
    assert data[7]["wfl"]["L"] == 1


def test_insufficient_sample_keeps_official_value_and_observe():
    result = calculate_unit_forecast(7, 100, {"offers":2,"looking_for":5,"observation_count":2,"avg_parser_confidence":1})
    assert result["estimated_value"] == 100
    assert result["sufficient_data"] is False
    assert result["recommendation"]["action"] == "OBSERVE"


def test_forecast_never_exceeds_guardrail():
    result = calculate_unit_forecast(7, 100, {
        "offers":10,"looking_for":100,"observation_count":20,"avg_parser_confidence":1,
        "wfl_summary":{"sufficient_data":True,"win_pct":100,"lose_pct":0,"fair_pct":0}
    })
    assert 85 <= result["estimated_value"] <= 115
    assert result["official_value_at_issue"] == 100


def test_market_statistics_liquidity_uses_confirmed_only():
    result = build_market_statistics({"offers":10,"confirmed_trades":2,"looking_for":20,"observation_count":10})
    assert result["liquidity_index"] == 20.0
    assert result["demand_supply_ratio"] == 2.0


def test_market_statistics_liquidity_is_unknown_without_independent_confirmations():
    result = build_market_statistics({
        "offers": 10, "confirmed_trades": 0, "looking_for": 20, "observation_count": 10
    })
    assert result["liquidity_index"] is None


def test_prediction_history_starts_pending():
    prediction = {"unit_id":7,"trend_direction":"UP","estimated_value":110,"official_value_at_issue":100,"horizon_days":7,"model_version":"test"}
    result = prediction_history_payload(prediction,"Unit Seven")
    assert result["evaluation_status"] == "PENDING"
    assert result["evaluation_revision"] == 1



def test_forecast_trend_matches_rounded_estimate():
    result = calculate_unit_forecast(7, 8, {
        "offers":10,"looking_for":11,"observation_count":20,"avg_parser_confidence":1
    })
    if result["estimated_value"] == 8:
        assert result["trend_direction"] == "STABLE"


def test_custom_emoji_mapping_uses_discord_id_without_raw_token_column():
    id_mappings = [
        EmojiMapping("111", "UNIT", 1, "Alpha", True),
        EmojiMapping("222", "UNIT", 2, "Beta", True),
        EmojiMapping("777", "FOR", display_name="For", verified=True),
    ]
    r = parse_trade_message("<:alpha:111> <:for:777> <:beta:222>", id_mappings)
    assert r.parser_status == "PARSED"
    assert [x["unit_id"] for x in r.offered_items] == [1]
    assert [x["unit_id"] for x in r.requested_items] == [2]


def test_unknown_unicode_emoji_requires_manual_review():
    r = parse_trade_message(f"{A} 🌀 FOR {B}", mappings())
    assert r.parser_status == "NEEDS_REVIEW"
    assert "🌀" in r.unknown_emojis


def test_known_unicode_trait_is_parsed():
    unicode_mappings = mappings() + [EmojiMapping("🔥", "TRAIT", display_name="Flame", verified=True)]
    r = parse_trade_message(f"{A}🔥 FOR {B}", unicode_mappings)
    assert r.parser_status == "PARSED"
    assert r.offered_items[0]["traits"] == ["Flame"]

def test_reaction_snapshot_waits_until_source_message_is_ingested():
    class EmptyQuery:
        def select(self, *_args):
            return self
        def eq(self, *_args):
            return self
        def limit(self, *_args):
            return self
        def execute(self):
            return type("Response", (), {"data": []})()

    class FakeClient:
        def table(self, name):
            assert name == "discord_messages"
            return EmptyQuery()

    class FakeRepository:
        client = FakeClient()

        def save_reaction_snapshot(self, **_kwargs):
            raise AssertionError("Must not save a snapshot without its source message")

    service = SorcererIntelligenceService(
        FakeRepository(),
        type("Config", (), {
            "guild_id": "guild",
            "trade_channel_id": "trade",
            "completed_trades_channel_id": "completed",
        })(),
    )
    result = service.handle_reaction_snapshot({
        "message_id": "message-not-ingested",
        "guild_id": "guild",
        "channel_id": "completed",
        "emoji_key": "W",
        "count": 2,
        "is_completed_trade_channel": True,
    })
    assert result == {
        "status": "RETRY_AFTER_MESSAGE_INGEST",
        "reason": "source_message_not_ingested",
    }


def test_source_kind_is_preserved_from_original_channel():
    service = SorcererIntelligenceService(
        type("Repo", (), {"client": None})(),
        type("Config", (), {
            "guild_id": "guild",
            "trade_channel_id": "trade",
            "completed_trades_channel_id": "completed",
        })(),
    )
    assert service._source_kind_for_channel("trade") == "TRADE_OFFER"
    assert service._source_kind_for_channel("completed") == "COMPLETED_TRADE"
    try:
        service._source_kind_for_channel("unconfigured")
    except ValueError:
        pass
    else:
        raise AssertionError("Unconfigured channels must not be reprocessed")


def test_review_queue_reprocesses_completed_channel_as_agreement_source():
    class Query:
        def __init__(self):
            self.filters = {}
        def select(self, *_args):
            return self
        def eq(self, key, value):
            self.filters[key] = value
            return self
        def order(self, *_args, **_kwargs):
            return self
        def limit(self, *_args):
            return self
        def execute(self):
            return type("Response", (), {"data": [{
                "message_id": "completed-message",
                "channel_id": "completed",
            }]})()

    class Client:
        def table(self, name):
            assert name == "discord_messages"
            return Query()

    class Repository:
        client = Client()
        def __init__(self):
            self.reprocessed = []
        def get_unit_ids_for_message(self, _message_id):
            return set()
        def reprocess_message(self, message_id, source_kind=None):
            self.reprocessed.append((message_id, source_kind))
            return type("Parsed", (), {
                "parser_status": "PARSED",
                "offered_items": [],
                "requested_items": [],
            })()

    repository = Repository()
    service = SorcererIntelligenceService(
        repository,
        type("Config", (), {
            "guild_id": "guild",
            "trade_channel_id": "trade",
            "completed_trades_channel_id": "completed",
        })(),
    )
    result = service.reprocess_review_queue(limit=10)
    assert result == {"scanned": 1, "processed": 1, "still_review": 0, "failed": 0}
    assert repository.reprocessed == [("completed-message", "COMPLETED_TRADE")]


def test_review_queue_isolates_one_failed_message(monkeypatch):
    import si_core.service as service_module

    class Query:
        def select(self, *_args): return self
        def eq(self, *_args): return self
        def order(self, *_args, **_kwargs): return self
        def limit(self, *_args): return self
        def execute(self):
            return type("Response", (), {"data": [
                {"message_id": "bad", "channel_id": "trade"},
                {"message_id": "good", "channel_id": "trade"},
            ]})()

    class Client:
        def table(self, _name): return Query()

    class Repository:
        client = Client()
        def __init__(self): self.calls = []
        def get_unit_ids_for_message(self, _message_id): return set()
        def reprocess_message(self, message_id, source_kind=None):
            self.calls.append((message_id, source_kind))
            if message_id == "bad":
                raise RuntimeError("temporary failure")
            return type("Parsed", (), {
                "parser_status": "PARSED",
                "offered_items": [{"unit_id": 4}],
                "requested_items": [],
            })()

    repository = Repository()
    service = SorcererIntelligenceService(
        repository,
        type("Config", (), {
            "guild_id": "guild",
            "trade_channel_id": "trade",
            "completed_trades_channel_id": "completed",
        })(),
    )
    analytics = []
    monkeypatch.setattr(
        service_module, "run_incremental_analytics_for_units",
        lambda _repo, ids: analytics.append(set(ids)),
    )

    result = service.reprocess_review_queue(limit=10)

    assert result == {
        "scanned": 2, "processed": 1, "still_review": 0, "failed": 1,
    }
    assert repository.calls == [("bad", "TRADE_OFFER"), ("good", "TRADE_OFFER")]
    assert analytics == [{4}]


def test_incremental_analytics_isolates_failed_unit_and_continues():
    class Query:
        def __init__(self, table):
            self.table = table
            self.filters = {}
        def select(self, *_args): return self
        def in_(self, key, values):
            self.filters[key] = values
            return self
        def eq(self, key, value):
            self.filters[key] = value
            return self
        def contains(self, key, value):
            self.filters[key] = value
            return self
        def range(self, *_args): return self
        def order(self, *_args, **_kwargs): return self
        def execute(self):
            if self.table == "units":
                return type("Response", (), {"data": [
                    {"id": 1, "nombre": "Unit 1", "nombre_en": "Unit 1", "valor": 10},
                    {"id": 2, "nombre": "Unit 2", "nombre_en": "Unit 2", "valor": 20},
                ]})()
            if self.table == "trades_log":
                offered = self.filters.get("offered_items")
                if offered == [{"unit_id": 1}]:
                    raise RuntimeError("temporary read failure")
                return type("Response", (), {"data": []})()
            raise AssertionError(f"Unexpected table: {self.table}")

    class Client:
        def table(self, name): return Query(name)

    class Repository:
        client = Client()
        def __init__(self): self.persisted = []
        def persist_unit_analytics(self, unit, observation, forecast, calculation_date):
            self.persisted.append(int(unit["id"]))

    repository = Repository()
    result = run_incremental_analytics_for_units(repository, {1, 2})

    assert result == {"units_refreshed": 1, "units_skipped": 0, "units_failed": 1}
    assert repository.persisted == [2]


def test_reaction_snapshot_rejects_message_from_different_channel():
    class Query:
        def select(self, *_args): return self
        def eq(self, *_args): return self
        def limit(self, *_args): return self
        def execute(self):
            return type("Response", (), {"data": [{
                "message_id": "m1", "channel_id": "another-channel", "is_deleted": False,
            }]})()
    class Client:
        def table(self, _name): return Query()
    class Repository:
        client = Client()
    service = SorcererIntelligenceService(
        Repository(),
        type("Config", (), {
            "guild_id": "guild", "trade_channel_id": "trade",
            "completed_trades_channel_id": "completed",
        })(),
    )
    event = {
        "message_id": "m1", "guild_id": "guild", "channel_id": "completed",
        "emoji_key": "W", "count": 1, "is_completed_trade_channel": True,
    }
    try:
        service.handle_reaction_snapshot(event)
    except ValueError as exc:
        assert "does not match" in str(exc)
    else:
        raise AssertionError("A reaction must not be attached to a message in another channel")


def test_reaction_snapshot_ignores_deleted_source_message():
    class Query:
        def select(self, *_args): return self
        def eq(self, *_args): return self
        def limit(self, *_args): return self
        def execute(self):
            return type("Response", (), {"data": [{
                "message_id": "m1", "channel_id": "completed", "is_deleted": True,
            }]})()
    class Client:
        def table(self, _name): return Query()
    class Repository:
        client = Client()
        def save_reaction_snapshot(self, **_kwargs):
            raise AssertionError("Deleted source messages must not receive new reaction snapshots")
    service = SorcererIntelligenceService(
        Repository(),
        type("Config", (), {
            "guild_id": "guild", "trade_channel_id": "trade",
            "completed_trades_channel_id": "completed",
        })(),
    )
    result = service.handle_reaction_snapshot({
        "message_id": "m1", "guild_id": "guild", "channel_id": "completed",
        "emoji_key": "W", "count": 0, "is_completed_trade_channel": True,
    })
    assert result == {"status": "IGNORED", "reason": "source_message_deleted"}


def test_message_event_rejects_invalid_edit_timestamp():
    from si_core.contracts import validate_message_event
    event = {
        "message_id": "m1", "guild_id": "guild", "channel_id": "trade",
        "author_discord_id": "u1", "author_name": "User",
        "content_original": "first", "content_current": "edited",
        "discord_created_at": "2026-01-01T00:00:00+00:00",
        "discord_edited_at": "not-a-timestamp",
    }
    try:
        validate_message_event(event)
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid edit timestamps must be rejected")


def test_stale_edit_comparison_uses_utc_and_rejects_equal_timestamp():
    from si_core.repository import _as_utc_datetime
    latest = _as_utc_datetime("2026-12-25T20:00:00+01:00")
    stale = _as_utc_datetime("2026-12-25T18:59:59Z")
    equal = _as_utc_datetime("2026-12-25T19:00:00Z")
    assert stale < latest
    assert equal == latest


def test_atomic_repository_save_uses_database_rpc_and_returns_locked_row():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def __init__(self, response):
            self.response = response
            self.args = None
        def execute(self):
            return type("Response", (), {"data": self.response})()

    class Client:
        def __init__(self):
            self.call = RpcCall({
                "status": "UPDATED",
                "message": {
                    "message_id": "m-atomic", "content_current": "latest",
                    "edit_count": 2, "is_deleted": False,
                },
            })
        def rpc(self, name, args):
            assert name == "si_save_discord_message"
            self.call.args = args
            return self.call

    client = Client()
    repository = SupabaseRepository(client)
    result = repository.save_message({"message_id": "m-atomic", "content_current": "latest"})
    assert result["content_current"] == "latest"
    assert result["edit_count"] == 2
    assert result["_si_write_status"] == "UPDATED"
    assert client.call.args["p_event"]["message_id"] == "m-atomic"


def test_atomic_parser_persistence_passes_edit_version_and_trade_payload():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {"status": "STALE", "edit_count": 3}})()

    class Client:
        def rpc(self, name, args):
            assert name == "si_persist_message_parse"
            assert args["p_message_id"] == "m-atomic"
            assert args["p_expected_edit_count"] == 2
            assert args["p_trade_payload"]["trade_type"] == "OFFER"
            return RpcCall()

    repository = SupabaseRepository(Client())
    parsed = parse_trade_message(f"{A} FOR {B}", mappings())
    status = repository.persist_parse("m-atomic", parsed, expected_edit_count=2)
    assert status == "STALE"



def test_unknown_emoji_discovery_uses_atomic_idempotent_rpc():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def __init__(self, response):
            self.response = response
        def execute(self):
            return type("Response", (), {"data": self.response})()

    class Client:
        def __init__(self):
            self.calls = []
        def rpc(self, name, args):
            assert name == "si_record_unknown_emoji"
            self.calls.append(args)
            return RpcCall({"status": "COUNTED", "discovery_id": 9, "frequency_count": 4})

    client = Client()
    repository = SupabaseRepository(client)
    repository.record_unknown_emojis(["<:mystery:999>", "🌀", "<:mystery:999>"], "message-42")

    assert len(client.calls) == 2
    by_type = {call["p_emoji_type"]: call for call in client.calls}
    assert by_type["CUSTOM"]["p_discord_emoji_id"] == "999"
    assert by_type["CUSTOM"]["p_raw_emoji_string"] is None
    assert by_type["CUSTOM"]["p_normalized_unicode"] is None
    assert by_type["UNICODE"]["p_discord_emoji_id"] is None
    assert by_type["UNICODE"]["p_raw_emoji_string"] == "🌀"
    assert by_type["UNICODE"]["p_normalized_unicode"] == "🌀"
    assert all(call["p_message_id"] == "message-42" for call in client.calls)


def test_unknown_emoji_discovery_rejects_unexpected_rpc_response():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {"status": "FAILED"}})()

    class Client:
        def rpc(self, *_args):
            return RpcCall()

    try:
        SupabaseRepository(Client()).record_unknown_emojis(["<:mystery:999>"], "message-42")
    except RuntimeError as exc:
        assert "si_record_unknown_emoji" in str(exc)
    else:
        raise AssertionError("Unexpected RPC responses must fail loudly")



def test_prediction_expiry_uses_full_horizon_from_publication_time():
    from datetime import datetime, timezone
    from si_core.repository import _prediction_expiry

    issued = datetime(2026, 12, 26, 3, 20, tzinfo=timezone.utc)
    expiry = _prediction_expiry(7, issued)
    assert expiry == "2027-01-02T03:20:00+00:00"
    assert expiry != "2027-01-02T00:00:00+00:00"


def test_prediction_expiry_normalizes_naive_timestamp_to_utc():
    from datetime import datetime
    from si_core.repository import _prediction_expiry

    expiry = _prediction_expiry(1, datetime(2026, 12, 26, 3, 20))
    assert expiry == "2026-12-27T03:20:00+00:00"


def test_due_prediction_evaluation_is_bounded_and_isolates_failed_rows():
    from types import SimpleNamespace
    from datetime import datetime, timedelta, timezone
    from si_core.worker import evaluate_due_predictions

    issued = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    rows = [
        {"id": 1, "unit_id": 7, "official_value_at_issue": 100,
         "predicted_value": 110, "predicted_trend": "UP", "horizon_days": 7,
         "issued_at": issued, "evaluation_revision": 1},
        {"id": 2, "unit_id": 8, "official_value_at_issue": 100,
         "predicted_value": 100, "predicted_trend": "STABLE", "horizon_days": 7,
         "issued_at": issued, "evaluation_revision": 1},
    ]

    class Query:
        def __init__(self, table):
            self.table = table
            self.filters = []
            self.update_payload = None
        def select(self, *_args): return self
        def eq(self, key, value):
            self.filters.append((key, value)); return self
        def order(self, *_args, **_kwargs): return self
        def range(self, start, end):
            if self.table == "prediction_history":
                assert start == 0 and end == 1
            return self
        def in_(self, *_args): return self
        def gte(self, *_args): return self
        def lte(self, *_args): return self
        def update(self, payload):
            self.update_payload = payload
            return self
        def execute(self):
            if self.table == "prediction_history" and self.update_payload is None:
                return SimpleNamespace(data=rows)
            if self.table == "value_change_audit":
                return SimpleNamespace(data=[])
            if self.table == "prediction_history":
                row_id = dict(self.filters).get("id")
                if row_id == 1:
                    raise RuntimeError("temporary write failure")
                assert dict(self.filters).get("evaluation_status") == "PENDING"
                return SimpleNamespace(data=[{"id": row_id}])
            raise AssertionError(self.table)

    class Client:
        def table(self, name): return Query(name)

    result = evaluate_due_predictions(SimpleNamespace(client=Client()), limit=2)

    assert result == {
        "scanned": 2, "evaluated": 1, "not_due": 0, "not_evaluable": 0,
        "already_claimed": 0, "failed": 1,
        "failure_details": [{"prediction_history_id": 1, "error": "temporary write failure"}],
        "has_more": True,
    }


def test_due_prediction_evaluation_does_not_overwrite_concurrently_evaluated_row():
    from types import SimpleNamespace
    from datetime import datetime, timedelta, timezone
    from si_core.worker import evaluate_due_predictions

    issued = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    row = {"id": 3, "unit_id": 9, "official_value_at_issue": 100,
           "predicted_value": 100, "predicted_trend": "STABLE", "horizon_days": 7,
           "issued_at": issued, "evaluation_revision": 1}

    class Query:
        def __init__(self, table):
            self.table = table
            self.filters = []
            self.payload = None
        def select(self, *_args): return self
        def eq(self, key, value): self.filters.append((key, value)); return self
        def order(self, *_args, **_kwargs): return self
        def range(self, *_args): return self
        def in_(self, *_args): return self
        def gte(self, *_args): return self
        def lte(self, *_args): return self
        def update(self, payload): self.payload = payload; return self
        def execute(self):
            if self.table == "prediction_history" and self.payload is None:
                return SimpleNamespace(data=[row])
            if self.table == "value_change_audit":
                return SimpleNamespace(data=[])
            assert dict(self.filters).get("evaluation_status") == "PENDING"
            return SimpleNamespace(data=[])

    class Client:
        def table(self, name): return Query(name)

    result = evaluate_due_predictions(SimpleNamespace(client=Client()))
    assert result["already_claimed"] == 1
    assert result["evaluated"] == 0
    assert result["failed"] == 0


def test_prediction_evaluation_uses_value_at_maturity_not_later_current_value():
    from si_core.worker import _prediction_value_at_horizon

    prediction = {
        "issued_at": "2026-01-01T12:00:00+00:00",
        "horizon_days": 7,
        "official_value_at_issue": 100,
    }
    audits = [
        {"id": 4, "new_value": 160, "changed_at": "2026-01-10T12:00:00+00:00"},
        {"id": 3, "new_value": 120, "changed_at": "2026-01-08T12:00:00+00:00"},
        {"id": 2, "new_value": 90, "changed_at": "2026-01-01T11:00:00+00:00"},
    ]
    assert _prediction_value_at_horizon(prediction, audits) == 120


def test_prediction_evaluation_uses_issue_value_when_no_change_before_maturity():
    from si_core.worker import _prediction_value_at_horizon

    prediction = {
        "issued_at": "2026-01-01T12:00:00+00:00",
        "horizon_days": 7,
        "official_value_at_issue": 100,
    }
    audits = [
        {"id": 5, "new_value": 130, "changed_at": "2026-01-09T12:00:01+00:00"},
        {"id": 2, "new_value": 80, "changed_at": "2026-01-01T11:00:00+00:00"},
    ]
    assert _prediction_value_at_horizon(prediction, audits) == 100


def test_prediction_evaluation_accepts_value_change_exactly_at_maturity():
    from si_core.worker import _prediction_value_at_horizon

    prediction = {
        "issued_at": "2026-01-01T12:00:00+00:00",
        "horizon_days": 7,
        "official_value_at_issue": 100,
    }
    audits = [
        {"id": 7, "new_value": 125, "changed_at": "2026-01-08T12:00:00+00:00"},
    ]
    assert _prediction_value_at_horizon(prediction, audits) == 125


def test_reaction_snapshot_timestamp_is_normalized_and_preserved():
    event = validate_reaction_event({
        "message_id": "m-time", "channel_id": "completed", "emoji_key": "W",
        "count": 4, "is_completed_trade_channel": True,
        "captured_at": "2026-12-26T13:00:00+01:00",
    })
    assert event["captured_at"] == "2026-12-26T12:00:00+00:00"


def test_reaction_snapshot_rejects_timezone_naive_timestamp():
    try:
        validate_reaction_event({
            "message_id": "m-time", "channel_id": "completed", "emoji_key": "W",
            "count": 4, "is_completed_trade_channel": True,
            "captured_at": "2026-12-26T12:00:00",
        })
    except ValueError as exc:
        assert "timezone" in str(exc)
    else:
        raise AssertionError("Naive reaction timestamps must be rejected")


def test_repository_persists_supplied_reaction_capture_time():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {"status": "SAVED", "snapshot_id": 1}})()

    class Client:
        def __init__(self):
            self.args = None
        def rpc(self, name, args):
            assert name == "si_save_reaction_snapshot"
            self.args = args
            return RpcCall()

    client = Client()
    status = SupabaseRepository(client).save_reaction_snapshot(
        "m1", "completed", "W", 3, "2026-12-26T12:00:00+01:00"
    )
    assert status == "SAVED"
    assert client.args["p_captured_at"] == "2026-12-26T11:00:00+00:00"

def test_idempotent_retry_retries_transient_database_code_with_jitter():
    from si_core.resilience import execute_idempotent

    class TemporaryDatabaseError(Exception):
        code = "57P03"

    calls = []
    delays = []
    def operation():
        calls.append(True)
        if len(calls) < 3:
            raise TemporaryDatabaseError("database restarting")
        return "ok"

    result = execute_idempotent(
        operation,
        max_attempts=3,
        base_delay=0.1,
        max_delay=1.0,
        sleep=delays.append,
        jitter=lambda low, high: high,
    )

    assert result == "ok"
    assert len(calls) == 3
    assert delays == [0.1, 0.2]


def test_idempotent_retry_does_not_retry_permanent_database_error():
    from si_core.resilience import execute_idempotent

    class PermanentDatabaseError(Exception):
        code = "42501"

    calls = []
    def operation():
        calls.append(True)
        raise PermanentDatabaseError("permission denied")

    try:
        execute_idempotent(operation, sleep=lambda _delay: None)
    except PermanentDatabaseError:
        pass
    else:
        raise AssertionError("Permanent database errors must be raised immediately")

    assert len(calls) == 1


def test_idempotent_retry_recognizes_http_503_but_not_bad_request():
    from si_core.resilience import is_transient_database_error

    class HttpError(Exception):
        def __init__(self, status_code):
            self.status_code = status_code

    assert is_transient_database_error(HttpError(503))
    assert not is_transient_database_error(HttpError(400))


def test_idempotent_retry_stops_after_configured_attempt_limit():
    from si_core.resilience import execute_idempotent

    class TemporaryDatabaseError(Exception):
        code = "53300"

    calls = []
    try:
        execute_idempotent(
            lambda: (calls.append(True), (_ for _ in ()).throw(TemporaryDatabaseError()))[1],
            max_attempts=2,
            sleep=lambda _delay: None,
            jitter=lambda low, high: low,
        )
    except TemporaryDatabaseError:
        pass
    else:
        raise AssertionError("Retry limit must propagate the final error")

    assert len(calls) == 2


def test_analytics_publication_uses_single_atomic_rpc_and_stable_daily_key():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {
                "status": "PUBLISHED", "unit_id": 7, "prediction_id": 91,
                "history_action": "INSERTED",
            }})()

    class Client:
        def __init__(self):
            self.calls = []
        def rpc(self, name, args):
            self.calls.append((name, args))
            return RpcCall()

    client = Client()
    repository = SupabaseRepository(client)
    forecast = calculate_unit_forecast(7, 100, {
        "offers": 12, "looking_for": 15, "observation_count": 12,
        "avg_parser_confidence": 0.9,
    })
    repository.persist_unit_analytics(
        {"id": 7, "nombre": "Unit Seven", "valor": 100},
        {"offers": 12, "looking_for": 15, "confirmed_trades": 2,
         "unique_users": 5, "observation_count": 12, "avg_parser_confidence": 0.9},
        forecast,
        "2026-12-26",
    )

    assert len(client.calls) == 1
    name, args = client.calls[0]
    assert name == "si_publish_unit_analytics"
    assert args["p_unit_id"] == 7
    assert args["p_calculation_date"] == "2026-12-26"
    assert set(args) == {
        "p_unit_id", "p_calculation_date", "p_market_history",
        "p_market_statistics", "p_prediction", "p_prediction_history",
        "p_recommendation",
    }
    assert args["p_market_history"]["period_start"] == "2026-12-26"
    assert args["p_prediction"]["estimated_value"] == forecast["estimated_value"]
    assert args["p_prediction_history"]["evaluation_status"] == "PENDING"


def test_analytics_publication_rejects_invalid_atomic_rpc_response():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {"status": "PARTIAL"}})()

    class Client:
        def rpc(self, name, _args):
            assert name == "si_publish_unit_analytics"
            return RpcCall()

    forecast = calculate_unit_forecast(7, 100, {
        "offers": 0, "looking_for": 0, "observation_count": 0,
        "avg_parser_confidence": 0.0,
    })
    try:
        SupabaseRepository(Client()).persist_unit_analytics(
            {"id": 7, "nombre": "Unit Seven", "valor": 100},
            {"offers": 0, "looking_for": 0, "confirmed_trades": 0,
             "unique_users": 0, "observation_count": 0, "avg_parser_confidence": 0.0},
            forecast,
            "2026-12-26",
        )
    except RuntimeError as exc:
        assert "si_publish_unit_analytics" in str(exc)
    else:
        raise AssertionError("Invalid publication responses must fail loudly")


def test_wfl_snapshot_repository_uses_atomic_idempotent_rpc():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {"status": "SAVED", "snapshot_id": 12}})()

    class Client:
        def __init__(self):
            self.call = None
        def rpc(self, name, args):
            self.call = (name, args)
            return RpcCall()

    client = Client()
    status = SupabaseRepository(client).save_reaction_snapshot(
        "message-1", "completed", "W", 0, "2026-12-26T13:00:00+01:00"
    )
    assert status == "SAVED"
    name, args = client.call
    assert name == "si_save_reaction_snapshot"
    assert args["p_message_id"] == "message-1"
    assert args["p_channel_id"] == "completed"
    assert args["p_reaction_key"] == "W"
    assert args["p_reaction_count"] == 0
    assert args["p_captured_at"] == "2026-12-26T12:00:00+00:00"


def test_wfl_snapshot_repository_rejects_unknown_rpc_status():
    from si_core.repository import SupabaseRepository

    class RpcCall:
        def execute(self):
            return type("Response", (), {"data": {"status": "BROKEN"}})()

    class Client:
        def rpc(self, *_args):
            return RpcCall()

    try:
        SupabaseRepository(Client()).save_reaction_snapshot(
            "message-1", "completed", "L", 1, "2026-12-26T12:00:00+00:00"
        )
    except RuntimeError as exc:
        assert "si_save_reaction_snapshot" in str(exc)
    else:
        raise AssertionError("Unexpected snapshot RPC status must fail loudly")


def test_unit_observations_count_standalone_looking_for_without_mixing_trade_reports():
    rows = [
        {
            "discord_message_id": "offer-1",
            "trade_type": "OFFER",
            "offered_items": [{"unit_id": 7}],
            "requested_items": [{"unit_id": 8}],
            "confidence_score": 0.9,
            "author_discord_id": "u1",
        },
        {
            "discord_message_id": "lf-1",
            "trade_type": "LOOKING_FOR",
            "offered_items": [],
            "requested_items": [{"unit_id": 7}],
            "confidence_score": 0.8,
            "author_discord_id": "u2",
        },
        {
            "discord_message_id": "agreement-1",
            "trade_type": "AGREEMENT",
            "offered_items": [{"unit_id": 7}],
            "requested_items": [{"unit_id": 8}],
            "confidence_score": 1.0,
            "author_discord_id": "u3",
        },
        {
            "discord_message_id": "confirmed-1",
            "trade_type": "TRADE_CONFIRMED",
            "offered_items": [{"unit_id": 7}],
            "requested_items": [{"unit_id": 8}],
            "confidence_score": 1.0,
            "author_discord_id": "u4",
        },
    ]

    data = build_unit_observations(rows)
    assert data[7]["offers"] == 1
    assert data[7]["looking_for"] == 1
    assert data[7]["observation_count"] == 2
    assert data[7]["unique_users"] == 2
    assert data[7]["reported_agreements"] == 1
    assert data[7]["confirmed_trades"] == 1
