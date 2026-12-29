"""News-matched OHLCV backfill job (100% country-agnostic).

Reads each security's earliest news session_date from news.db, subtracts a
buffer (for pre-news Event Study / beta estimation windows), fetches FULL
daily OHLCV bars (+ optional 1h intraday bars for exact-timestamp live news),
and also pulls the market benchmark index (^NSEI, SPY, etc.) into market.db.

Usage:
    python3 -m src.jobs.backfill_prices --market india --buffer-days 45 --include-hourly
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta

from rich.console import Console
from rich.table import Table
from sqlalchemy import func, select

from src.core.adapters.yfinance_adapter import YFinancePriceAdapter
from src.core.config import load_market_config, load_market_securities
from src.core.db import get_market_session, get_news_session, init_all_dbs
from src.core.models import NewsEvent, NewsEventTicker, PriceBar, Security
from src.core.pipeline import seed_securities, upsert_price_bars

console = Console()


def _ensure_benchmark_securities(msession, market_cfg: dict) -> list[Security]:
    """Ensure primary (^NSEI / SPY) and secondary (^BSESN) benchmark indices exist."""
    market_code = market_cfg["market_code"].upper()
    out: list[Security] = []
    for key, label in [
        ("benchmark_ticker", "Primary Benchmark Index"),
        ("secondary_benchmark", "Secondary Benchmark Index"),
    ]:
        bench = market_cfg.get(key)
        if not bench:
            continue
        bench_isin = f"IDX_{market_code}_{bench.replace('^', '').replace('.', '_')}"
        existing = msession.get(Security, bench_isin)
        if existing is None:
            existing = Security(
                isin=bench_isin,
                market_code=market_code,
                primary_ticker=bench,
                exchange="INDEX",
                nse_symbol=None,
                bse_scrip_code=None,
                company_name=f"{market_cfg.get('market_name', market_code)} {label}",
                sector="Index",
                industry="Benchmark",
                benchmark_ticker=bench,
                aliases=[],
                exclude_terms=[],
                tier=0,
                is_active=True,
            )
            msession.add(existing)
            msession.flush()
        out.append(existing)
    return out


def run_backfill(
    market: str = "india",
    buffer_days: int = 45,
    include_hourly: bool = True,
    hourly_days: int = 720,
) -> None:
    market_cfg = load_market_config(market)
    market_code = market_cfg["market_code"].upper()
    init_all_dbs()

    with get_market_session() as msession:
        seed_securities(msession, market_code, load_market_securities(market))
        bench_secs = _ensure_benchmark_securities(msession, market_cfg)
        securities = list(
            msession.execute(
                select(Security).where(
                    Security.market_code == market_code,
                    Security.is_active.is_(True),
                    Security.exchange != "INDEX",
                )
            ).scalars().all()
        )
        msession.commit()
        msession.expunge_all()

    # Query earliest news session_date per ISIN from news.db
    with get_news_session() as nsession:
        rows = nsession.execute(
            select(
                NewsEventTicker.isin,
                func.min(NewsEvent.session_date),
                func.max(NewsEvent.session_date),
                func.count(NewsEvent.event_id),
            )
            .join(NewsEvent, NewsEvent.event_id == NewsEventTicker.event_id)
            .group_by(NewsEventTicker.isin)
        ).all()
    news_span = {isin: (mn, mx, cnt) for isin, mn, mx, cnt in rows}

    # Global earliest date for benchmark index
    all_mins = [date.fromisoformat(v[0]) for v in news_span.values() if v[0]]
    global_start = (min(all_mins) - timedelta(days=buffer_days)) if all_mins else date(2003, 1, 1)
    end_d = date.today() + timedelta(days=1)

    adapter = YFinancePriceAdapter()
    summary: list[tuple[str, str, str, int, int, int]] = []

    with get_market_session() as msession:
        targets = list(securities) + list(bench_secs)

        console.print(
            f"[bold cyan]Backfilling OHLCV[/bold cyan] for [bold]{len(targets)}[/bold] tickers "
            f"(market={market_code}, buffer={buffer_days}d, hourly={include_hourly})"
        )

        for sec in targets:
            if sec.exchange == "INDEX":
                start_d = global_start
                news_min_s = "-"
            elif sec.isin in news_span and news_span[sec.isin][0]:
                news_min_s = news_span[sec.isin][0]
                start_d = date.fromisoformat(news_min_s) - timedelta(days=buffer_days)
            else:
                news_min_s = "-"
                start_d = date.today() - timedelta(days=365 * 2)

            # Daily full-history bars matched to news availability
            bars_1d = adapter.fetch_bars([sec], timeframe="1d", start=start_d, end=end_d)
            ins_1d = upsert_price_bars(msession, bars_1d)

            # Hourly bars (up to 720d — yfinance 1h limit) for exact-timestamp Event Studies
            ins_1h = 0
            fetched_1h = 0
            if include_hourly:
                h_start = date.today() - timedelta(days=min(hourly_days, 725))
                bars_1h = adapter.fetch_bars([sec], timeframe="1h", start=h_start, end=end_d)
                fetched_1h = len(bars_1h)
                ins_1h = upsert_price_bars(msession, bars_1h)

            msession.commit()

            min_p, max_p, total_1d = msession.execute(
                select(
                    func.min(PriceBar.session_date),
                    func.max(PriceBar.session_date),
                    func.count(PriceBar.id),
                ).where(PriceBar.isin == sec.isin, PriceBar.timeframe == "1d")
            ).one()

            summary.append((sec.primary_ticker, news_min_s, f"{min_p} → {max_p}", total_1d, ins_1d, ins_1h))
            console.print(
                f"  [green]OK[/green] {sec.primary_ticker:14s} news_from={news_min_s:10s} "
                f"1d={total_1d:5d} (+{ins_1d:4d})  1h=+{ins_1h:4d}/{fetched_1h:4d}  [{min_p} → {max_p}]"
            )

    tbl = Table(title=f"OHLCV News-Matched Backfill — {market_cfg['market_name']}")
    for c in ("Ticker", "Earliest News", "1d Price Coverage", "Total 1d", "+New 1d", "+New 1h"):
        tbl.add_column(c, justify="right" if c in ("Total 1d", "+New 1d", "+New 1h") else "left")
    for r in summary:
        tbl.add_row(r[0], r[1], r[2], str(r[3]), str(r[4]), str(r[5]))
    console.print()
    console.print(tbl)


def main():
    parser = argparse.ArgumentParser(description="Backfill OHLCV bars to match news availability.")
    parser.add_argument("--market", default="india")
    parser.add_argument("--buffer-days", type=int, default=45, help="Days before earliest news bar")
    parser.add_argument("--no-hourly", action="store_true", help="Skip 1h intraday bars")
    parser.add_argument("--hourly-days", type=int, default=720)
    args = parser.parse_args()
    run_backfill(
        market=args.market,
        buffer_days=args.buffer_days,
        include_hourly=not args.no_hourly,
        hourly_days=args.hourly_days,
    )


if __name__ == "__main__":
    main()
