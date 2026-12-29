"""Unit & integrity tests for core ingestion, dedup, entity matching, and session alignment."""

from __future__ import annotations

from datetime import datetime, timezone

from src.core.db import get_market_session, get_news_session, init_market_db, init_news_db
from src.core.dedup import canonicalize_url
from src.core.entity_matcher import EntityMatcher
from src.core.models import NewsEvent, NewsEventTicker, Security
from src.core.pipeline import NewsIngestor, seed_securities, seed_sources
from src.core.schemas import RawNewsItem
from src.core.session_aligner import SessionAligner


INDIA_CFG = {
    "market_code": "IN",
    "timezone": "Asia/Kolkata",
    "trading_hours": {"open": "09:15", "close": "15:30"},
    "holidays": ["2026-12-25"],
}


def test_canonicalize_url_strips_tracking():
    a = canonicalize_url("https://www.economictimes.indiatimes.com/a/b/?utm_source=x&id=42&fbclid=abc#top")
    b = canonicalize_url("https://economictimes.indiatimes.com/a/b?id=42")
    assert a == b


def test_session_aligner_india_buckets():
    aligner = SessionAligner(INDIA_CFG)
    assert aligner.align(datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)) == ("2026-12-29", "pre_market")
    assert aligner.align(datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)) == ("2026-12-29", "intraday")
    assert aligner.align(datetime(2026, 12, 29, 10, 15, tzinfo=timezone.utc)) == ("2026-12-30", "after_hours")
    assert aligner.align(datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)) == ("2026-12-28", "weekend")
    assert aligner.align(datetime(2023, 7, 14, 0, 0, tzinfo=timezone.utc), precision="date_only") == ("2023-07-14", "date_only")


def test_entity_matcher_exclude_case_and_multi_match():
    secs = [
        Security(
            isin="INE002A01018", market_code="IN", primary_ticker="RELIANCE.NS",
            exchange="NSE", nse_symbol="RELIANCE", company_name="Reliance Industries",
            aliases=["Reliance Industries", "RELIANCE", "RIL", "Reliance Jio"],
            exclude_terms=["Reliance Infra", "Reliance Power", "reliance on"],
        ),
        Security(
            isin="INE062A01020", market_code="IN", primary_ticker="SBIN.NS",
            exchange="NSE", nse_symbol="SBIN", company_name="State Bank of India",
            aliases=["State Bank of India", "SBI"],
            exclude_terms=["SBI Life", "SBI Card"],
        ),
        Security(
            isin="INE467B01029", market_code="IN", primary_ticker="TCS.NS",
            exchange="NSE", nse_symbol="TCS", company_name="Tata Consultancy Services",
            aliases=["Tata Consultancy Services", "TCS"],
        ),
        Security(
            isin="INE009A01021", market_code="IN", primary_ticker="INFY.NS",
            exchange="NSE", nse_symbol="INFY", company_name="Infosys",
            aliases=["Infosys"],
        ),
    ]
    matcher = EntityMatcher(secs)
    # Ordinary English word "reliance" must NOT match RELIANCE.NS
    assert matcher.match("Company reduces heavy reliance on coal imports") == []
    # Anil Ambani group must NOT match Mukesh Ambani's RELIANCE.NS
    assert matcher.match("Reliance Infra shares surge 5% on defense tie-up") == []
    # Valid Reliance Industries match works
    assert [h.ticker for h in matcher.match("Reliance Industries Q3 net profit jumps")] == ["RELIANCE.NS"]
    # Exclusion blocks SBI Life from matching SBIN
    assert matcher.match("SBI Life Q3 profit rises 12%") == []
    # Multi-ticker match returns both TCS and INFY
    hits = matcher.match("TCS and Infosys win major European banking deal")
    assert {h.ticker for h in hits} == {"TCS.NS", "INFY.NS"}


def test_split_dbs_dedup_and_dlq(tmp_path):
    news_url = f"sqlite:///{tmp_path / 'news.db'}"
    mkt_url = f"sqlite:///{tmp_path / 'market.db'}"
    init_news_db(news_url)
    init_market_db(mkt_url)

    with get_market_session(mkt_url) as ms:
        seed_securities(
            ms, "IN",
            [{"isin": "INE002A01018", "primary_ticker": "RELIANCE.NS", "exchange": "NSE",
              "nse_symbol": "RELIANCE", "company_name": "Reliance Industries",
              "aliases": ["Reliance Industries", "RELIANCE"]}],
        )
        secs = list(ms.query(Security).all())
        ms.expunge_all()

    with get_news_session(news_url) as ns:
        seed_sources(
            ns, "IN",
            [{"source_id": "et_markets", "source_name": "ET", "source_type": "business_media",
              "trust_tier": "B", "fetch_mode": "rss"}],
        )
        ing = NewsIngestor(ns, "IN", SessionAligner(INDIA_CFG), EntityMatcher(secs))
        now = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)
        items = [
            RawNewsItem(
                source_id="et_markets", publisher_name="ET",
                title="Reliance Industries announces Rs 1200 crore green energy expansion plan",
                canonical_url="https://et.com/rel-green?utm_source=x",
                published_at_utc=now,
            ),
            RawNewsItem(
                source_id="et_markets", publisher_name="ET",
                title="Reliance Industries announces Rs 1200 crore green energy expansion plan",
                canonical_url="https://et.com/rel-green?fbclid=y",
                published_at_utc=now,
            ),
            RawNewsItem(
                source_id="et_markets", publisher_name="Mint",
                title="Reliance Industries announces Rs 1200 crore green energy expansion plan - Mint",
                canonical_url="https://livemint.com/rel-green-plan",
                published_at_utc=now,
            ),
            RawNewsItem(
                source_id="et_markets", publisher_name="Bad",
                title="Future impossible headline",
                canonical_url="https://bad.com/future",
                published_at_utc=datetime(2099, 1, 1, tzinfo=timezone.utc),
            ),
        ]
        stats = ing.ingest_items("et_markets", items)
        assert stats["inserted"] == 2
        assert stats["url_skip"] == 1
        assert stats["dup"] == 1
        assert stats["dlq"] == 1
        prim = ns.query(NewsEvent).filter(NewsEvent.is_duplicate.is_(False)).one()
        assert prim.coverage_count == 2
        assert ns.query(NewsEventTicker).count() == 2
