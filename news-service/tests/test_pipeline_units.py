"""Offline tests for the parts where a silent mistake would corrupt research:
timestamps, ticker validation, routing and de-duplication."""
from datetime import datetime, timedelta

import pytest

from app import extract
from app.sources import IST, RawItem, parse_nse_announcements, parse_nse_deals, parse_rss
from app.store import dedupe_key, known_at
from app.symbols import Universe, company_key, parse_equity_list

UNI = Universe({
    "KESORAMIND": "Kesoram Industries Limited",
    "INFY": "Infosys Limited",
    "TATASTEEL": "Tata Steel Limited",
    "TATAMOTORS": "Tata Motors Limited",
    "RELIANCE": "Reliance Industries Limited",
    "RELINFRA": "Reliance Infrastructure Limited",
    "COALINDIA": "Coal India Limited",
    "TCS": "Tata Consultancy Services Limited",
})

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Infosys wins &amp;#36;1 bn deal from European bank</title>
<link>https://x/1</link><description>&lt;p&gt;Large &lt;b&gt;deal&lt;/b&gt;&lt;/p&gt;</description>
<pubDate>Wed, 16 Dec 2026 09:05:00 +0530</pubDate><guid>g1</guid></item>
<item><title></title></item>
<item><title>Tata Steel shares fall 3% - Moneycontrol</title><link>https://x/2</link>
<pubDate>Wed, 16 Dec 2026 03:35:00 GMT</pubDate></item>
</channel></rss>"""


def test_parse_rss_cleans_html_and_skips_empty_titles():
    items = parse_rss("et_stocks", RSS)
    assert len(items) == 2
    assert items[0].summary == "Large deal"
    assert items[0].published_at == datetime(2026, 12, 16, 9, 5, tzinfo=IST)
    assert items[1].published_at.astimezone(IST).hour == 9          # 03:35 GMT = 09:05 IST


def test_google_news_publisher_suffix_is_stripped():
    items = parse_rss("gnews_nse", RSS)
    assert items[1].title == "Tata Steel shares fall 3%"


def test_parse_rss_survives_garbage():
    assert parse_rss("x", "<html>not a feed") == []


def test_nse_announcement_uses_exchange_dissemination_time():
    rows = parse_nse_announcements([{
        "symbol": "KESORAMIND", "desc": "Outcome of Board Meeting", "sm_name": "Kesoram Industries Limited",
        "attchmntText": "informed the Exchange", "exchdisstime": "16-Dec-2026 12:48:10",
        "an_dt": "16-Dec-2026 12:48:09", "seq_id": "106888527",
        "attchmntFile": "https://nsearchives.nseindia.in/corporate/K.pdf"}])
    assert rows[0].published_at == datetime(2026, 12, 16, 12, 48, 10, tzinfo=IST)
    assert rows[0].symbol_hint == "KESORAMIND" and rows[0].external_id == "106888527"


def test_deals_are_dated_after_the_close_never_earlier():
    items = parse_nse_deals({"BULK_DEALS_DATA": [
        {"buySell": "BUY", "clientName": "X CAPITAL", "date": "15-Dec-2026", "qty": "1400000",
         "symbol": "INFY", "watp": "505"}], "BLOCK_DEALS_DATA": [
        {"buySell": "HOLD", "date": "15-Dec-2026", "qty": "1", "symbol": "INFY", "watp": "1"}]})
    assert len(items) == 1                                           # invalid side dropped
    assert items[0].published_at == datetime(2026, 12, 15, 18, 0, tzinfo=IST)
    assert items[0].extra["value_cr"] == pytest.approx(70.7)


def test_rss_known_at_is_first_seen_not_feed_date():
    seen = datetime(2026, 12, 16, 10, 0, tzinfo=IST)
    backdated = seen - timedelta(hours=6)
    assert known_at("et_stocks", backdated, seen) == seen
    assert known_at("nse_ann", backdated, seen) == backdated


def test_dedupe_merges_same_headline_across_outlets_but_not_nse_ids():
    a = RawItem(source="et_stocks", title="Infosys wins $1 bn deal!")
    b = RawItem(source="mint_markets", title="infosys wins $1 BN deal")
    assert dedupe_key(a) == dedupe_key(b)
    n1 = RawItem(source="nse_ann", title="same", external_id="1")
    n2 = RawItem(source="nse_ann", title="same", external_id="2")
    assert dedupe_key(n1) != dedupe_key(n2)


def test_company_names_match_without_suffixes():
    assert company_key("Kesoram Industries Limited") == "kesoram industries"
    assert UNI.candidates("Kesoram Industries board approves fund raise") == ["KESORAMIND"]
    assert UNI.candidates("Infosys shares rise") == ["INFY"]          # unique first word


def test_ambiguous_first_word_is_not_a_match():
    # 'Reliance' names two listed companies; neither is guessed.
    assert UNI.candidates("Reliance shares rise in early trade") == []
    assert UNI.candidates("Reliance Infrastructure wins order") == ["RELINFRA"]


def test_longest_name_wins_and_tickers_count_as_words():
    assert UNI.candidates("Tata Steel and TCS lead gains; NSE IT index up") == ["TATASTEEL", "TCS"]


def test_generic_first_words_do_not_alias():
    assert UNI.candidates("Coal output rises") == []
    assert UNI.candidates("Coal India output rises") == ["COALINDIA"]


def test_validate_facts_drops_invented_tickers_and_unknown_ids():
    raw = {"items": [
        {"id": "1", "relevant": True, "event_type": "order_win", "novelty": "new",
         "companies": [{"symbol": "infy", "role": "primary", "direction": "positive", "materiality": 3},
                       {"symbol": "MADEUPCO", "role": "secondary", "direction": "neutral", "materiality": 1}],
         "summary": "s", "confidence": "high"},
        {"id": "99", "relevant": True, "event_type": "other", "novelty": "new", "companies": [],
         "summary": "s", "confidence": "low"}]}
    facts, rejected = extract.validate_facts(raw, {"1"}, UNI)
    assert [f["id"] for f in facts] == ["1"]
    assert [c["symbol"] for c in facts[0]["companies"]] == ["INFY"]
    assert rejected == 1


def test_validate_facts_rejects_out_of_schema_values():
    from pydantic import ValidationError
    raw = {"items": [{"id": "1", "relevant": True, "event_type": "moonshot", "novelty": "new",
                      "companies": [], "summary": "s", "confidence": "high"}]}
    with pytest.raises(ValidationError):
        extract.validate_facts(raw, {"1"}, UNI)


@pytest.mark.parametrize("category,route", [
    ("Copy of Newspaper Publication", "routine"),
    ("Trading Window", "routine"),
    ("Analysts/Institutional Investor Meet/Con. Call Updates", "routine"),
    ("Outcome of Board Meeting", "pdf"),
    ("Financial Result Updates", "pdf"),
    ("Bagging/Receiving of orders/contracts", "pdf"),
    ("General Updates", "text"),
    ("Change in Management", "text"),
])
def test_nse_routing(category, route):
    assert extract.nse_route(category) == route


def test_deal_materiality_scales_with_value():
    f = extract.deal_facts({"value_cr": 150, "side": "SELL", "kind": "block", "client": "Y"}, "INFY")
    c = f["companies"][0]
    assert (c["materiality"], c["direction"]) == (4, "negative")
    assert extract.deal_facts({"value_cr": 2, "side": "BUY"}, "INFY")["companies"][0]["materiality"] == 1


def test_schema_and_models_agree_on_event_types():
    assert extract._schema()["properties"]["items"]["items"]["properties"]["event_type"]["enum"] == extract.EVENT_TYPES


def test_equity_list_parser():
    csv_text = "SYMBOL,NAME OF COMPANY, SERIES\nINFY,Infosys Limited,EQ\n,blank,EQ\n"
    assert parse_equity_list(csv_text) == {"INFY": "Infosys Limited"}


def test_integrated_results_filing_goes_to_the_pdf_reader():
    assert extract.nse_route("Integrated Filing- Financial") == "pdf"


def test_backfilled_history_is_parked_away_from_the_llm():
    from app.pipeline import park_route
    assert park_route("rule") == "rule"
    assert park_route("text") == "hist_text"
    assert park_route("pdf") == "hist_pdf"


def test_bracketed_name_part_is_optional_and_title_matches_come_first():
    uni = Universe({"DATAPATTNS": "Data Patterns (India) Limited", "INFY": "Infosys Limited",
                    **{f"X{i}": f"Filler Company{i} Limited" for i in range(20)}})
    assert uni.candidates("Data Patterns to raise dividend") == ["DATAPATTNS"]
    crowd = " ".join(f"Filler Company{i}" for i in range(20))
    assert uni.candidates("Infosys wins deal", crowd)[0] == "INFY"


def test_scanned_pdf_has_no_text_layer():
    assert extract.pdf_to_text(b"%PDF-1.4 not really a pdf") == ""


def test_a_filing_is_never_labelled_a_price_recap():
    f = {"event_type": "price_recap", "novelty": "price_recap", "summary": "s"}
    assert extract.settle_filing("nse_ann", "Updates", f) == {
        "event_type": "other", "novelty": "new", "summary": "s"}
    assert extract.settle_filing("et_markets", None, f) == f      # a press recap stays a recap


def test_nse_category_replaces_a_vague_event_type_only():
    def settled(category, event, materiality=1):
        return extract.settle_filing("nse_ann", category, {
            "event_type": event, "novelty": "new",
            "companies": [{"symbol": "X", "materiality": materiality}]})["event_type"]
    assert settled("Buyback", "routine") == "dividend_buyback"
    assert settled("Bagging/Receiving of orders/contracts", "other") == "order_win"
    assert settled("Acquisition", "regulatory_action") == "regulatory_action"   # specific: kept
    assert settled("Outcome of Board Meeting", "routine", 3) == "other"
    assert settled("Updates", "routine", 1) == "routine"


def test_feed_rejects_an_unknown_view():
    import asyncio

    import pytest
    from fastapi import HTTPException

    from app import main
    with pytest.raises(HTTPException) as e:
        asyncio.run(main.feed(view="1=1) OR (true", hours=24, symbol=None, direction=None, q=None, limit=10))
    assert e.value.status_code == 400
