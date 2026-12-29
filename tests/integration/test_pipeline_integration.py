"""Integration tests verifying dual-DB contracts, relevance gate, returns, and scheduler."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.core.cache import HotCache
from src.core.config import load_market_config, load_market_securities
from src.core.db import get_market_session, get_news_session, init_market_db, init_news_db
from src.core.entity_matcher import EntityMatcher
from src.core.models import NewsEventTicker, PriceBar, Security
from src.core.nlp.relevance_gate import classify_deterministic, run_deterministic_gate
from src.core.pipeline import NewsIngestor, seed_securities, seed_sources, upsert_price_bars
from src.core.returns import load_composite_benchmark_returns, load_return_series
from src.core.schemas import RawNewsItem, RawPriceBar
from src.core.session_aligner import SessionAligner
from src.jobs.scheduler import is_market_open


def test_india_nifty50_security_master_has_unique_isins_and_tickers():
    secs = load_market_securities("india")
    assert len(secs) >= 48
    isins = [s["isin"] for s in secs]
    tickers = [s["primary_ticker"] for s in secs]
    assert len(isins) == len(set(isins)), "Duplicate ISIN detected"
    assert len(tickers) == len(set(tickers)), "Duplicate ticker detected"


def test_relevance_gate_filters_market_wraps_and_keeps_catalysts():
    wrap = classify_deterministic(
        "Sensex today | Stock Market Live: Nifty drops 200 pts",
        None, "business_media", True, "alias_exact", 2,
    )
    assert wrap.is_relevant is False
    assert wrap.event_type == "market_wrap_noise"

    earn = classify_deterministic(
        "Infosys Q3 net profit rises 11%, raises FY26 revenue guidance",
        None, "business_media", True, "alias_exact", 1,
    )
    assert earn.is_relevant is True
    assert earn.event_type == "earnings"
    assert earn.materiality >= 0.85

    filing = classify_deterministic(
        "Announcement under Regulation 30 (LODR) - Credit Rating",
        None, "official_filing", True, "scrip_code", 1,
    )
    assert filing.is_relevant is True
    assert filing.event_type == "credit_rating"


def test_returns_prefer_adj_close_and_composite_benchmark(tmp_path):
    mkt_url = f"sqlite:///{tmp_path / 'market.db'}"
    init_market_db(mkt_url)
    with get_market_session(mkt_url) as ms:
        seed_securities(ms, "IN", [
            {"isin": "INE002A01018", "primary_ticker": "RELIANCE.NS", "exchange": "NSE", "company_name": "Reliance Industries"},
            {"isin": "IDX_IN_NSEI", "primary_ticker": "^NSEI", "exchange": "INDEX", "company_name": "NIFTY"},
            {"isin": "IDX_IN_BSESN", "primary_ticker": "^BSESN", "exchange": "INDEX", "company_name": "SENSEX"},
        ])
        # Simulate a 2:1 split where raw close halves (100 -> 50) but adj_close is flat (50 -> 50)
        bars = [
            RawPriceBar(isin="INE002A01018", ticker="RELIANCE.NS", market_code="IN", timeframe="1d",
                        bar_time_utc=datetime(2026, 1, 1, tzinfo=timezone.utc), session_date="2026-01-01",
                        open=100, high=100, low=100, close=100, adj_close=50, volume=1000),
            RawPriceBar(isin="INE002A01018", ticker="RELIANCE.NS", market_code="IN", timeframe="1d",
                        bar_time_utc=datetime(2026, 1, 2, tzinfo=timezone.utc), session_date="2026-01-02",
                        open=50, high=50, low=50, close=50, adj_close=50, volume=2000),
            # ^BSESN covers 2005; ^NSEI covers 2008+
            RawPriceBar(isin="IDX_IN_BSESN", ticker="^BSESN", market_code="IN", timeframe="1d",
                        bar_time_utc=datetime(2005, 1, 1, tzinfo=timezone.utc), session_date="2005-01-01",
                        open=6000, high=6000, low=6000, close=6000, adj_close=6000, volume=0),
            RawPriceBar(isin="IDX_IN_BSESN", ticker="^BSESN", market_code="IN", timeframe="1d",
                        bar_time_utc=datetime(2005, 1, 2, tzinfo=timezone.utc), session_date="2005-01-02",
                        open=6060, high=6060, low=6060, close=6060, adj_close=6060, volume=0),
            RawPriceBar(isin="IDX_IN_NSEI", ticker="^NSEI", market_code="IN", timeframe="1d",
                        bar_time_utc=datetime(2008, 1, 1, tzinfo=timezone.utc), session_date="2008-01-01",
                        open=6000, high=6000, low=6000, close=6000, adj_close=6000, volume=0),
            RawPriceBar(isin="IDX_IN_NSEI", ticker="^NSEI", market_code="IN", timeframe="1d",
                        bar_time_utc=datetime(2008, 1, 2, tzinfo=timezone.utc), session_date="2008-01-02",
                        open=6120, high=6120, low=6120, close=6120, adj_close=6120, volume=0),
        ]
        upsert_price_bars(ms, bars)
        rets = load_return_series(ms, "RELIANCE.NS")
        assert abs(rets.iloc[0]) < 1e-9, "Split should yield 0 return using adj_close"
        comp = load_composite_benchmark_returns(ms, "^NSEI", "^BSESN")
        assert "2005-01-02" in comp.index
        assert "2008-01-02" in comp.index


def test_end_to_end_ingest_idempotency_and_gate(tmp_path):
    news_url = f"sqlite:///{tmp_path / 'news.db'}"
    mkt_url = f"sqlite:///{tmp_path / 'market.db'}"
    init_news_db(news_url)
    init_market_db(mkt_url)
    cfg = load_market_config("india")

    with get_market_session(mkt_url) as ms:
        seed_securities(ms, "IN", [load_market_securities("india")[0]])
        secs = list(ms.query(Security).all())
        ms.expunge_all()

    with get_news_session(news_url) as ns:
        seed_sources(ns, "IN", [{"source_id": "et_markets", "source_name": "ET", "source_type": "business_media", "trust_tier": "B", "fetch_mode": "rss"}])
        item = RawNewsItem(
            source_id="et_markets", publisher_name="ET",
            title="Reliance Industries acquires solar startup for Rs 500 crore",
            canonical_url="https://economictimes.indiatimes.com/ril-solar-deal",
            published_at_utc=datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc),
        )
        ing = NewsIngestor(ns, "IN", SessionAligner(cfg), EntityMatcher(secs))
        s1 = ing.ingest_items("et_markets", [item])
        s2 = ing.ingest_items("et_markets", [item])
        assert s1["inserted"] == 1
        assert s2["inserted"] == 0 and s2["url_skip"] == 1
        gs = run_deterministic_gate(ns, only_unchecked=True)
        assert gs["relevant"] == 1
        lnk = ns.query(NewsEventTicker).one()
        assert lnk.event_type == "mna"


def test_scheduler_market_hours_and_hotcache_noop():
    cfg = load_market_config("india")
    # Tuesday 05:00 UTC = 10:30 IST -> OPEN
    assert is_market_open(cfg, datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)) is True
    # Tuesday 12:00 UTC = 17:30 IST -> CLOSED
    assert is_market_open(cfg, datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)) is False
    # Sunday -> CLOSED
    assert is_market_open(cfg, datetime(2026, 12, 27, 5, 0, tzinfo=timezone.utc)) is False
    # HotCache with no REDIS_URL gracefully disables itself
    cache = HotCache(redis_url="")
    assert cache.enabled is False
    assert cache.publish_event("ch", {"ok": True}) is False
