"""Live market-hours scheduler + stale-feed / error alerting (zero external daemon required).

Usage:
    python3 -m src.jobs.scheduler --market india --once      # single health check + alert report
    python3 -m src.jobs.scheduler --market india             # continuous polling loop
"""

from __future__ import annotations

import argparse
import time
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

from rich.console import Console
from sqlalchemy import select

from src.core.config import load_market_config
from src.core.db import get_news_session, init_all_dbs
from src.core.models import Source

console = Console()


def is_market_open(market_cfg: dict, now_utc: datetime | None = None) -> bool:
    now = now_utc or datetime.now(timezone.utc)
    tz = ZoneInfo(market_cfg.get("timezone", "Asia/Kolkata"))
    local_dt = now.astimezone(tz)
    if local_dt.weekday() >= 5 or local_dt.date().isoformat() in set(market_cfg.get("holidays", [])):
        return False
    hrs = market_cfg.get("trading_hours", {})
    oh, om = [int(x) for x in hrs.get("pre_open", hrs.get("open", "09:15")).split(":")]
    ch, cm = [int(x) for x in hrs.get("close", "15:30").split(":")]
    t = local_dt.time()
    # Slight buffer after close for post-market filings
    return dtime(oh, om) <= t <= dtime(ch, min(59, cm + 15))


def check_stale_feeds(stale_minutes: int = 120, now_utc: datetime | None = None) -> list[dict]:
    """Return active non-archive, non-key-gated feeds that are stale or errored."""
    now = now_utc or datetime.now(timezone.utc)
    alerts: list[dict] = []
    with get_news_session() as ns:
        sources = ns.execute(
            select(Source).where(
                Source.is_active.is_(True),
                Source.speed_class.in_(("realtime", "fast")),
                Source.requires_key.is_(False),
            )
        ).scalars().all()
        for src in sources:
            if src.last_status == "error":
                alerts.append({"source_id": src.source_id, "level": "ERROR", "reason": "last_status=error"})
                continue
            if src.last_fetch_utc is None:
                alerts.append({"source_id": src.source_id, "level": "WARN", "reason": "never_fetched"})
                continue
            last_dt = src.last_fetch_utc
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            age_min = (now - last_dt).total_seconds() / 60.0
            if age_min > stale_minutes:
                alerts.append({
                    "source_id": src.source_id,
                    "level": "WARN",
                    "reason": f"stale ({age_min:.0f}m > {stale_minutes}m)",
                })
    return alerts


def run_scheduler(market: str = "india", once: bool = False, market_interval_sec: int = 300, offhours_interval_sec: int = 1800) -> None:
    from src.jobs.ingest import run_ingestion

    init_all_dbs()
    cfg = load_market_config(market)

    while True:
        open_now = is_market_open(cfg)
        console.print(
            f"\n[bold cyan][Scheduler][/bold cyan] {datetime.now(timezone.utc).isoformat()[:19]}Z | "
            f"market={market} open={open_now}"
        )
        alerts = check_stale_feeds(stale_minutes=120)
        if alerts:
            for a in alerts:
                color = "red" if a["level"] == "ERROR" else "yellow"
                console.print(f"  [{color}]ALERT[{a['level']}][/{color}] {a['source_id']}: {a['reason']}")
        else:
            console.print("  [green]All active zero-key realtime feeds healthy.[/green]")

        if once:
            break

        run_ingestion(
            market=market,
            price_period="5d",
            filing_days=3,
            delivery_days=3 if not open_now else 0,
            skip_prices=open_now,
            skip_gdelt=True,  # GDELT runs on slower cadence
        )
        sleep_s = market_interval_sec if open_now else offhours_interval_sec
        console.print(f"  Sleeping {sleep_s}s...")
        time.sleep(sleep_s)


def main():
    parser = argparse.ArgumentParser(description="Market-hours news scheduler & stale-feed monitor.")
    parser.add_argument("--market", default="india")
    parser.add_argument("--once", action="store_true", help="Run stale-feed health check once and exit")
    parser.add_argument("--market-interval", type=int, default=300)
    parser.add_argument("--offhours-interval", type=int, default=1800)
    args = parser.parse_args()
    run_scheduler(args.market, args.once, args.market_interval, args.offhours_interval)


if __name__ == "__main__":
    main()
