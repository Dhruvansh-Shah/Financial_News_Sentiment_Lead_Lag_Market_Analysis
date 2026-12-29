"""Production multi-source ingestion CLI (zero LLM tokens used).

Usage:
    python3 -m src.jobs.ingest --market india --price-period 2y --include-kaggle
    python3 -m src.jobs.ingest --market india --live-only
    python3 -m src.jobs.ingest --market india --gnews-backfill-days 90
"""

from __future__ import annotations

import argparse
import os
import uuid
from datetime import date, datetime, timedelta, timezone

from rich.console import Console
from rich.table import Table
from sqlalchemy import select

from src.core.adapters.gdelt_adapter import GDELTAdapter
from src.core.adapters.gnews_rss_adapter import GoogleNewsRSSAdapter
from src.core.adapters.hackernews_adapter import HackerNewsAdapter
from src.core.adapters.kaggle_download import download_kaggle_dataset, load_archive_items
from src.core.adapters.reddit_adapter import RedditAdapter
from src.core.adapters.rss_adapter import GenericRSSAdapter
from src.core.adapters.wiki_attention_adapter import WikiAttentionAdapter
from src.core.adapters.yfinance_adapter import YFinancePriceAdapter
from src.core.cache import HotCache
from src.core.config import (
    get_market_database_url,
    get_news_database_url,
    load_market_config,
    load_market_securities,
    load_market_sources,
)
from src.core.db import get_market_session, get_news_session, init_all_dbs
from src.core.entity_matcher import EntityMatcher
from src.core.models import IngestionDLQ, Security
from src.core.nlp.relevance_gate import run_deterministic_gate, run_openrouter_batch_gate
from src.core.pipeline import (
    NewsIngestor,
    record_source_run,
    seed_securities,
    seed_sources,
    upsert_attention_points,
    upsert_price_bars,
)
from src.core.session_aligner import SessionAligner
from src.markets.india.bhavcopy_adapter import enrich_delivery_pct
from src.markets.india.bse_nse_adapters import BSEFilingsAdapter, NSEFilingsAdapter

console = Console()


def _make_monthly_windows(days_back: int) -> list[tuple[str, str]]:
    """Build 30-day (after, before) windows for Google News RSS backfill."""
    end = date.today() + timedelta(days=1)
    start = end - timedelta(days=days_back)
    windows: list[tuple[str, str]] = []
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=30), end)
        windows.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt
    return windows


def run_ingestion(
    market: str = "india",
    price_period: str = "2y",
    filing_days: int = 90,
    delivery_days: int = 25,
    gnews_backfill_days: int = 0,
    gdelt_timespan: str = "3m",
    wiki_days: int = 365,
    include_kaggle: bool = True,
    kaggle_max_rows: int = 250000,
    skip_prices: bool = False,
    skip_gdelt: bool = False,
    only_sources: set[str] | None = None,
    max_tier: int = 1,
    tickers_filter: set[str] | None = None,
) -> None:
    market_cfg = load_market_config(market)
    market_code = market_cfg["market_code"]
    sec_cfg = load_market_securities(market)
    src_cfg = load_market_sources(market)
    cache = HotCache()

    console.print(f"[bold cyan]News DB:[/bold cyan]   {get_news_database_url()}")
    console.print(f"[bold cyan]Market DB:[/bold cyan] {get_market_database_url()}")
    if cache.enabled:
        console.print("[bold cyan]Redis:[/bold cyan]     connected (hot-layer publishing ON)")
    init_all_dbs()

    with get_market_session() as msession:
        seed_securities(msession, market_code, sec_cfg)
        q = select(Security).where(
            Security.market_code == market_code,
            Security.is_active.is_(True),
            Security.exchange != "INDEX",
        )
        if tickers_filter:
            upper_tks = {t.upper() for t in tickers_filter}
            q = q.where(Security.primary_ticker.in_(upper_tks))
        else:
            q = q.where(Security.tier <= max_tier)
        securities = list(msession.execute(q).scalars().all())
        console.print(f"[bold cyan]Market:[/bold cyan] {market_cfg['market_name']} | [bold]{len(securities)}[/bold] selected securities (tier<={max_tier})")

        # 1. Price Bars (yfinance) + NSE delivery % -> market.db
        if not skip_prices:
            console.print("\n[bold yellow]▶ Fetching OHLCV price bars...[/bold yellow]")
            price_adapter = YFinancePriceAdapter()
            bars = price_adapter.fetch_bars(securities, timeframe="1d", period=price_period)
            n_bars = upsert_price_bars(msession, bars)
            console.print(f"  Price bars inserted: [green]{n_bars}[/green] (fetched {len(bars)})")

            if market_code == "IN" and delivery_days > 0:
                console.print(f"[bold yellow]▶ Enriching NSE delivery % (last {delivery_days} days)...[/bold yellow]")
                n_deliv = enrich_delivery_pct(msession, securities, days_back=delivery_days)
                console.print(f"  Delivery % updated: [green]{n_deliv}[/green] rows")
            msession.commit()

        # Detach read-only copies of Security objects for matching while writing news.db
        msession.expunge_all()

    with get_news_session() as session:
        seed_sources(session, market_code, src_cfg)
        session.commit()

        aligner = SessionAligner(market_cfg)
        matcher = EntityMatcher(securities)
        ingestor = NewsIngestor(
            session=session,
            market_code=market_code,
            aligner=aligner,
            matcher=matcher,
            keep_unmatched_macro=True,
        )

        summary_rows: list[tuple[str, str, str, int, int, int, int, int]] = []

        for src in src_cfg:
            sid = src["source_id"]
            if not src.get("is_active", True):
                continue
            if only_sources and sid not in only_sources:
                continue
            fmode = src["fetch_mode"]
            if fmode == "kaggle" and not include_kaggle:
                continue
            if fmode == "gdelt" and skip_gdelt:
                continue

            rid = str(uuid.uuid4())
            started = datetime.now(timezone.utc)
            stats = {"fetched": 0, "inserted": 0, "dup": 0, "url_skip": 0, "linked": 0, "dlq": 0}
            status = "ok"
            err_msg: str | None = None

            try:
                if fmode == "filing" and sid == "bse_filings":
                    items = BSEFilingsAdapter().fetch(securities, days_back=filing_days, max_pages=3)
                    stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                elif fmode == "filing" and sid == "nse_filings":
                    items = NSEFilingsAdapter().fetch(securities, days_back=filing_days)
                    stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                elif fmode == "rss":
                    meta = src.get("meta", {})
                    feed_urls = meta.get("feed_urls") or [src["url"]]
                    verify_ssl = bool(meta.get("verify_ssl", True))
                    items = GenericRSSAdapter(sid, src["source_name"], feed_urls, verify_ssl=verify_ssl).fetch(securities)
                    stats = ingestor.ingest_items(sid, items, require_ticker_match=False, run_id=rid)
                elif fmode == "gnews":
                    gn_cfg = market_cfg.get("google_news", {})
                    adapter = GoogleNewsRSSAdapter(
                        source_id=sid,
                        hl=gn_cfg.get("hl", "en-IN"),
                        gl=gn_cfg.get("gl", "IN"),
                        ceid=gn_cfg.get("ceid", "IN:en"),
                        query_suffix=gn_cfg.get("query_suffix", "stock OR share OR earnings"),
                    )
                    windows = _make_monthly_windows(gnews_backfill_days) if gnews_backfill_days > 0 else [("", "")]
                    items = adapter.fetch(securities, date_windows=windows)
                    stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                elif fmode == "gdelt":
                    gd_cfg = market_cfg.get("gdelt", {})
                    adapter = GDELTAdapter(
                        source_id=sid,
                        source_country=gd_cfg.get("source_country"),
                        timespan=gdelt_timespan or gd_cfg.get("timespan", "3m"),
                        maxrecords=int(gd_cfg.get("maxrecords", 100)),
                    )
                    # Keep GDELT respectful of 1 req / 5s limit
                    items = adapter.fetch(securities[:6])
                    stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                elif fmode == "hn":
                    items = HackerNewsAdapter(source_id=sid, hits_per_page=30).fetch(securities)
                    stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                elif fmode == "wiki":
                    pts = WikiAttentionAdapter(source_id=sid).fetch_attention(securities, days_back=wiki_days)
                    with get_market_session() as msession:
                        n_pts = upsert_attention_points(msession, pts)
                    stats = {"fetched": len(pts), "inserted": n_pts, "dup": 0, "url_skip": 0, "linked": n_pts, "dlq": 0}
                elif fmode == "reddit":
                    if not RedditAdapter.is_configured():
                        status = "skipped"
                        err_msg = "REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET not set in .env"
                    else:
                        subs = market_cfg.get("reddit", {}).get("subreddits", [])
                        items = RedditAdapter(sid, subs).fetch(securities)
                        stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                elif fmode == "kaggle":
                    slug = src.get("meta", {}).get("slug")
                    if not slug:
                        status = "skipped"
                        err_msg = "No slug configured"
                    elif not (os.environ.get("KAGGLE_USERNAME") and (os.environ.get("KAGGLE_TOKEN") or os.environ.get("KAGGLE_KEY"))):
                        status = "skipped"
                        err_msg = "Kaggle credentials missing"
                    else:
                        arch_dir = download_kaggle_dataset(sid, slug)
                        items = load_archive_items(sid, src["source_name"], arch_dir, max_rows_per_file=kaggle_max_rows)
                        # Only persist matched Indian company rows from massive archives so DB stays sharp & high-signal!
                        stats = ingestor.ingest_items(sid, items, require_ticker_match=True, run_id=rid)
                else:
                    status = "skipped"
                    err_msg = f"Unsupported fetch_mode={fmode}"
            except Exception as exc:
                session.rollback()
                ingestor.sync_from_db()
                status = "error"
                err_msg = f"{type(exc).__name__}: {exc}"
                session.add(
                    IngestionDLQ(
                        run_id=rid,
                        source_id=sid,
                        error_type=type(exc).__name__,
                        error_message=str(exc)[:1000],
                        raw_snippet=f"source_level_failure:{sid}",
                    )
                )

            record_source_run(session, market_code, sid, status, stats, err_msg, run_id=rid, started_at=started)
            session.commit()
            if cache.enabled and stats["inserted"] > 0:
                cache.publish_event("news.ingested", {"market": market_code, "source_id": sid, "inserted": stats["inserted"]})

            summary_rows.append(
                (sid, src["trust_tier"], status, stats["fetched"], stats["inserted"], stats["dup"], stats["linked"], stats["dlq"])
            )
            color = {"ok": "green", "skipped": "yellow", "error": "red"}.get(status, "white")
            console.print(
                f"  [{color}]{status.upper():7s}[/{color}] [bold]{sid:26s}[/bold] "
                f"fetched={stats['fetched']:6d} inserted={stats['inserted']:6d} dup={stats['dup']:4d} linked={stats['linked']:6d}"
                + (f"  [dim]{err_msg[:90]}[/dim]" if err_msg else "")
            )

        # Run zero-token relevance gate on any newly linked items
        gstats = run_deterministic_gate(session, only_unchecked=True)
        ai_stats = run_openrouter_batch_gate(session, max_items=60)
        session.commit()
        if gstats["total"] > 0:
            console.print(f"\n[bold cyan]Relevance Gate:[/bold cyan] scored={gstats['total']} relevant={gstats['relevant']} filtered_noise={gstats['filtered_noise']}")
        if ai_stats.get("checked", 0) > 0:
            console.print(f"[bold cyan]OpenRouter Gate:[/bold cyan] refined={ai_stats['checked']}")

        # Print final Rich summary table
        tbl = Table(title=f"Ingestion Summary — {market_cfg['market_name']}")
        for col in ("Source", "Tier", "Status", "Fetched", "Inserted", "Dup", "Linked", "DLQ"):
            tbl.add_column(col, justify="right" if col in ("Fetched", "Inserted", "Dup", "Linked", "DLQ") else "left")
        for r in summary_rows:
            tbl.add_row(r[0], r[1], r[2], str(r[3]), str(r[4]), str(r[5]), str(r[6]), str(r[7]))
        console.print()
        console.print(tbl)


def main():
    parser = argparse.ArgumentParser(description="Multi-source financial news & price ingestion runner.")
    parser.add_argument("--market", default="india", help="Market pack (india, us, ...)")
    parser.add_argument("--price-period", default="2y", help="yfinance history period")
    parser.add_argument("--filing-days", type=int, default=90, help="Days back for BSE/NSE filings")
    parser.add_argument("--delivery-days", type=int, default=25, help="Days back for NSE delivery pct")
    parser.add_argument("--gnews-backfill-days", type=int, default=0, help="0 = live only; >0 = 30-day historical windows")
    parser.add_argument("--gdelt-timespan", default="3m", help="GDELT timespan (e.g. 7d, 30d, 3m, 1y)")
    parser.add_argument("--wiki-days", type=int, default=365, help="Days back for Wikipedia pageviews")
    parser.add_argument("--include-kaggle", action="store_true", help="Download & ingest Kaggle historical datasets")
    parser.add_argument("--kaggle-max-rows", type=int, default=250000, help="Cap per Kaggle CSV for fast dev runs")
    parser.add_argument("--skip-prices", action="store_true")
    parser.add_argument("--skip-gdelt", action="store_true")
    parser.add_argument("--sources", default="", help="Comma-separated source_ids to run")
    parser.add_argument("--max-tier", type=int, default=1, help="Max security tier to ingest (1=core 16, 2=NIFTY 50)")
    args = parser.parse_args()

    only = {s.strip() for s in args.sources.split(",") if s.strip()} or None
    run_ingestion(
        market=args.market,
        price_period=args.price_period,
        filing_days=args.filing_days,
        delivery_days=args.delivery_days,
        gnews_backfill_days=args.gnews_backfill_days,
        gdelt_timespan=args.gdelt_timespan,
        wiki_days=args.wiki_days,
        include_kaggle=args.include_kaggle,
        kaggle_max_rows=args.kaggle_max_rows,
        skip_prices=args.skip_prices,
        skip_gdelt=args.skip_gdelt,
        only_sources=only,
        max_tier=args.max_tier,
    )


if __name__ == "__main__":
    main()
