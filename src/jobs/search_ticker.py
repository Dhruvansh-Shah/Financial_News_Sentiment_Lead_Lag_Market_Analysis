"""On-demand stock lookup & enrichment CLI (foundation for Search API endpoint).

Usage:
    python3 -m src.jobs.search_ticker RELIANCE.NS --limit 10
    python3 -m src.jobs.search_ticker MARUTI.NS --enrich
"""

from __future__ import annotations

import argparse

from rich.console import Console
from rich.table import Table
from sqlalchemy import desc, func, or_, select

from src.core.db import get_market_session, get_news_session, init_all_dbs
from src.core.models import AttentionMetric, NewsEvent, NewsEventTicker, PriceBar, Security, Source

console = Console()


def search_ticker(query: str, limit: int = 12, only_relevant: bool = True, enrich: bool = False) -> None:
    init_all_dbs()
    q = query.strip()

    with get_market_session() as ms:
        sec = ms.execute(
            select(Security).where(
                or_(
                    func.upper(Security.primary_ticker) == q.upper(),
                    func.upper(Security.nse_symbol) == q.upper(),
                    Security.isin == q.upper(),
                    Security.company_name.ilike(f"%{q}%"),
                )
            )
        ).scalars().first()

        if sec is None:
            console.print(f"[red]Ticker '{query}' not found in market.db security master.[/red]")
            return

        last_bar = ms.execute(
            select(PriceBar)
            .where(PriceBar.isin == sec.isin, PriceBar.timeframe == "1d")
            .order_by(desc(PriceBar.session_date))
            .limit(1)
        ).scalars().first()
        bar_cnt = ms.scalar(
            select(func.count(PriceBar.id)).where(PriceBar.isin == sec.isin, PriceBar.timeframe == "1d")
        ) or 0
        last_att = ms.execute(
            select(AttentionMetric)
            .where(AttentionMetric.isin == sec.isin)
            .order_by(desc(AttentionMetric.metric_date))
            .limit(1)
        ).scalars().first()

        console.print(f"\n[bold cyan]{sec.company_name}[/bold cyan] ({sec.primary_ticker} | ISIN: {sec.isin} | Tier {sec.tier} | {sec.sector})")
        if last_bar:
            console.print(
                f"  Latest Close: [bold]{last_bar.close:.2f}[/bold] ({last_bar.session_date}) "
                f"| Bars: {bar_cnt} | Delivery %: {last_bar.delivery_pct}"
            )
        if last_att:
            console.print(f"  Latest Wiki Views: {int(last_att.value)} ({last_att.metric_date})")
        isin, ticker = sec.isin, sec.primary_ticker

    if enrich:
        from src.jobs.backfill_prices import run_backfill
        from src.jobs.ingest import run_ingestion

        console.print(f"\n[yellow]▶ Running on-demand enrichment for {ticker}...[/yellow]")
        run_ingestion(market="india", skip_prices=True, skip_gdelt=True, only_sources={"gnews_rss", "bse_filings", "nse_filings", "wiki_views"}, tickers_filter={ticker})
        run_backfill(market="india", buffer_days=45, include_hourly=True)

    with get_news_session() as ns:
        stmt = (
            select(NewsEvent, NewsEventTicker, Source.trust_tier)
            .join(NewsEventTicker, NewsEventTicker.event_id == NewsEvent.event_id)
            .join(Source, Source.source_id == NewsEvent.source_id)
            .where(NewsEventTicker.isin == isin, NewsEvent.is_duplicate.is_(False))
        )
        if only_relevant:
            stmt = stmt.where(or_(NewsEventTicker.is_relevant.is_(True), NewsEventTicker.is_relevant.is_(None)))
        rows = ns.execute(stmt.order_by(desc(NewsEvent.published_at_utc)).limit(limit)).all()

        tbl = Table(title=f"Latest Relevant News & Exact Sources — {ticker}")
        for col in ("Published UTC", "Bucket", "Tier", "Type", "Mat.", "Publisher", "Title", "URL"):
            tbl.add_column(col, overflow="fold")
        for evt, lnk, tier in rows:
            tbl.add_row(
                str(evt.published_at_utc)[:16],
                evt.session_bucket,
                tier,
                lnk.event_type or "-",
                f"{lnk.materiality:.2f}" if lnk.materiality is not None else "-",
                evt.publisher_name[:18],
                evt.title[:68],
                evt.canonical_url[:48],
            )
        console.print()
        console.print(tbl)


def main():
    parser = argparse.ArgumentParser(description="Search any ticker in news.db + market.db.")
    parser.add_argument("query", help="Ticker, NSE symbol, ISIN, or company name")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--include-noise", action="store_true")
    parser.add_argument("--enrich", action="store_true", help="Trigger on-demand live fetch")
    args = parser.parse_args()
    search_ticker(args.query, limit=args.limit, only_relevant=not args.include_noise, enrich=args.enrich)


if __name__ == "__main__":
    main()
