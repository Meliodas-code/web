from si_core.models import EmojiMapping
from si_core.parser import parse_trade_message
from si_core.market import calculate_wfl_summary, calculate_market_metrics, classify_trade_recommendation
from si_core.contracts import validate_reaction_event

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
