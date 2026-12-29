"""Audit both dedicated databases: data/news.db and data/market.db."""

from __future__ import annotations

from rich.console import Console
from rich.table import Table
from sqlalchemy import Integer, func, select

from src.core.config import get_market_database_url, get_news_database_url
from src.core.db import get_market_session, get_news_session
from src.core.models import (
    AttentionMetric,
    IngestionDLQ,
    IngestionRun,
    NewsEvent,
    NewsEventTicker,
    NewsSentiment,
    PriceBar,
    Security,
    Source,
)

console = Console()


def main():
    console.print(f"[bold cyan]News DB:[/bold cyan]   {get_news_database_url()}")
    console.print(f"[bold cyan]Market DB:[/bold cyan] {get_market_database_url()}\n")

    # 1. NEWS DB
    with get_news_session() as ns:
        t_news = Table(title="NEWS DB (news.db) — Table Row Counts")
        t_news.add_column("Table")
        t_news.add_column("Rows", justify="right")
        for label, model in [
            ("sources", Source),
            ("news_events", NewsEvent),
            ("news_event_tickers", NewsEventTicker),
            ("news_sentiment", NewsSentiment),
            ("ingestion_runs", IngestionRun),
            ("ingestion_dlq", IngestionDLQ),
        ]:
            t_news.add_row(label, str(ns.scalar(select(func.count()).select_from(model)) or 0))
        console.print(t_news)

        by_src = ns.execute(
            select(
                NewsEvent.source_id,
                Source.trust_tier,
                func.count(NewsEvent.event_id),
                func.sum(NewsEvent.is_duplicate.cast(Integer)),
                func.min(NewsEvent.session_date),
                func.max(NewsEvent.session_date),
            )
            .join(Source, Source.source_id == NewsEvent.source_id)
            .group_by(NewsEvent.source_id, Source.trust_tier)
            .order_by(func.count(NewsEvent.event_id).desc())
        ).all()
        ts = Table(title="\nnews.db — Events by Source")
        for c in ("Source", "Tier", "Events", "Dupes", "Min Date", "Max Date"):
            ts.add_column(c, justify="right" if c in ("Events", "Dupes") else "left")
        for sid, tier, cnt, dupes, mn, mx in by_src:
            ts.add_row(sid, tier, str(cnt), str(int(dupes or 0)), str(mn), str(mx))
        console.print(ts)

        by_tk = ns.execute(
            select(NewsEventTicker.ticker, func.count(NewsEventTicker.id))
            .group_by(NewsEventTicker.ticker)
            .order_by(func.count(NewsEventTicker.id).desc())
        ).all()
        ttk = Table(title="\nnews.db — Links by Ticker")
        ttk.add_column("Ticker")
        ttk.add_column("Linked Events", justify="right")
        for tk, cnt in by_tk:
            ttk.add_row(tk, str(cnt))
        console.print(ttk)

        by_bkt = ns.execute(
            select(NewsEvent.session_bucket, func.count(NewsEvent.event_id))
            .group_by(NewsEvent.session_bucket)
            .order_by(func.count(NewsEvent.event_id).desc())
        ).all()
        tb = Table(title="\nnews.db — Timestamp Precision & Session Buckets")
        tb.add_column("Bucket")
        tb.add_column("Count", justify="right")
        for bkt, cnt in by_bkt:
            tb.add_row(str(bkt), str(cnt))
        console.print(tb)

    # 2. MARKET DB
    with get_market_session() as ms:
        t_mkt = Table(title="\nMARKET DB (market.db) — Table Row Counts")
        t_mkt.add_column("Table")
        t_mkt.add_column("Rows", justify="right")
        for label, model in [
            ("securities", Security),
            ("price_bars", PriceBar),
            ("attention_metrics", AttentionMetric),
        ]:
            t_mkt.add_row(label, str(ms.scalar(select(func.count()).select_from(model)) or 0))
        console.print(t_mkt)


if __name__ == "__main__":
    main()
