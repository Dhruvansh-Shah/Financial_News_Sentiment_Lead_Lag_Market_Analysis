"""Run full zero-lookahead Event Study + Model-Weight Optimization and emit JSON outputs.

Reads ``data/news.db`` strictly READ-ONLY (``?mode=ro``) and ``data/market.db``,
and writes sanitized JSON (zero NaN/Infinity) to ``outputs/analytics/``:
  - proof_overview.json
  - tickers/<TICKER>.json
  - model_weights.json
  - publishers.json

Usage:
    python -m src.jobs.run_event_study \
      --news-db "/Users/dhruvansh/Documents/Claude/Projects/Lead Lag-2/data/news.db" \
      --market-db "/Users/dhruvansh/Documents/Claude/Projects/Lead Lag-2/data/market.db" \
      --output-dir "/Users/dhruvansh/Documents/Claude/Projects/Lead Lag-2/outputs/analytics"
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from src.core.analytics.event_study import (
    DAILY_EST_END_OFFSET,
    DAILY_EST_START_OFFSET,
    INTRADAY_EST_END_OFFSET,
    INTRADAY_EST_START_OFFSET,
    MIN_EVENT_TYPE_EVENTS,
    MIN_PUBLISHER_EVENTS,
    build_car_curves,
    compute_daily_event_cars,
    compute_intraday_event_cars,
    compute_news_following_scores,
    compute_publisher_leaderboard,
    compute_sentiment_channels,
    load_all_daily_returns,
    load_all_intraday_returns,
    load_event_records,
    load_sentiment_records,
    sanitize_for_json,
)
from src.core.analytics.weight_optimizer import compare_and_optimize_models
from src.core.config import DEFAULT_MARKET_SQLITE_PATH, DEFAULT_NEWS_SQLITE_PATH, PROJECT_ROOT
from src.core.models import NewsEvent, NewsEventTicker, PriceBar, Security, Source


def _ro_sqlite_session(db_path: Path) -> sessionmaker[Session]:
    uri = f"sqlite:///file:{db_path.resolve()}?mode=ro&uri=true"
    engine = create_engine(uri, future=True)
    return sessionmaker(bind=engine, autoflush=False, future=True)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = sanitize_for_json(payload)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(cleaned, fh, allow_nan=False, indent=2)
    tmp.replace(path)


def _pick_primary_sentiment(sentiment_df: pd.DataFrame, best_model: str | None) -> pd.DataFrame:
    if sentiment_df.empty:
        return pd.DataFrame(columns=["event_id", "sentiment_label", "sentiment_score", "sentiment_confidence"])
    chosen = best_model
    available = sorted(sentiment_df["model_name"].unique())
    if chosen not in available:
        chosen = available[0]
    sub = sentiment_df[sentiment_df["model_name"] == chosen].copy()
    # Keep latest version per event_id
    sub = sub.sort_values("model_version").drop_duplicates(subset=["event_id"], keep="last")
    return sub[["event_id", "label", "score", "confidence"]].rename(
        columns={
            "label": "sentiment_label",
            "score": "sentiment_score",
            "confidence": "sentiment_confidence",
        }
    )


def _load_latest_closes(msession: Session, tickers: list[str]) -> dict[str, float | None]:
    out: dict[str, float | None] = {t: None for t in tickers}
    subq = (
        select(PriceBar.ticker, func.max(PriceBar.bar_time_utc).label("max_bt"))
        .where(PriceBar.timeframe == "1d", PriceBar.ticker.in_(tickers))
        .group_by(PriceBar.ticker)
        .subquery()
    )
    rows = msession.execute(
        select(PriceBar.ticker, PriceBar.adj_close, PriceBar.close).join(
            subq,
            (PriceBar.ticker == subq.c.ticker) & (PriceBar.bar_time_utc == subq.c.max_bt),
        )
    ).all()
    for t, adj, cl in rows:
        px = adj if (adj is not None and adj > 0) else cl
        out[str(t)] = round(float(px), 2) if px is not None else None
    return out


def run_event_study(
    news_db: Path,
    market_db: Path,
    output_dir: Path,
    min_publisher_events: int = MIN_PUBLISHER_EVENTS,
    min_event_type_events: int = MIN_EVENT_TYPE_EVENTS,
) -> dict[str, Any]:
    t0 = time.time()
    generated_at = datetime.now(timezone.utc).isoformat()

    NewsSession = _ro_sqlite_session(news_db)
    MarketSession = _ro_sqlite_session(market_db)

    with MarketSession() as msession:
        secs = list(
            msession.execute(
                select(Security)
                .where(Security.is_active.is_(True), Security.exchange != "INDEX")
                .order_by(Security.tier.asc(), Security.primary_ticker.asc())
            ).scalars().all()
        )
        securities_meta = {
            s.primary_ticker: {
                "ticker": s.primary_ticker,
                "isin": s.isin,
                "company_name": s.company_name,
                "sector": s.sector,
                "tier": s.tier,
            }
            for s in secs
        }
        nifty_tickers = list(securities_meta.keys())
        latest_closes = _load_latest_closes(msession, nifty_tickers)

        min_bt, max_bt = msession.execute(
            select(func.min(PriceBar.bar_time_utc), func.max(PriceBar.bar_time_utc)).where(
                PriceBar.timeframe == "1d"
            )
        ).one()
        from zoneinfo import ZoneInfo
        _ist = ZoneInfo("Asia/Kolkata")
        def _to_ist_d(bt):
            if bt is None:
                return None
            if isinstance(bt, str):
                bt = datetime.fromisoformat(bt.replace("Z", "+00:00"))
            if bt.tzinfo is None:
                bt = bt.replace(tzinfo=timezone.utc)
            return bt.astimezone(_ist).date().isoformat()
        min_d = _to_ist_d(min_bt)
        max_d = _to_ist_d(max_bt)
        years_ohlcv = None
        if min_d and max_d:
            d0 = datetime.fromisoformat(min_d)
            d1 = datetime.fromisoformat(max_d)
            years_ohlcv = round((d1 - d0).days / 365.25, 1)

        daily_stock_rets, daily_bench_ret = load_all_daily_returns(
            msession, nifty_tickers, benchmark_ticker="^NSEI", secondary_benchmark="^BSESN"
        )
        hourly_stock_rets, hourly_bench_ret = load_all_intraday_returns(
            msession, nifty_tickers, benchmark_ticker="^NSEI"
        )

    with NewsSession() as nsession:
        events_df = load_event_records(nsession, set(nifty_tickers))
        sentiment_df = load_sentiment_records(nsession)

        events_total = int(
            nsession.execute(select(func.count(NewsEvent.event_id)).where(NewsEvent.is_duplicate.is_(False))).scalar() or 0
        )
        relevant_events = int(
            nsession.execute(
                select(func.count(func.distinct(NewsEvent.event_id)))
                .join(NewsEventTicker, NewsEventTicker.event_id == NewsEvent.event_id)
                .where(NewsEvent.is_duplicate.is_(False), NewsEventTicker.is_relevant.is_(True))
            ).scalar() or 0
        )
        exact_events = int(
            nsession.execute(
                select(func.count(NewsEvent.event_id)).where(
                    NewsEvent.is_duplicate.is_(False), NewsEvent.timestamp_precision == "exact"
                )
            ).scalar() or 0
        )
        date_only_events = int(
            nsession.execute(
                select(func.count(NewsEvent.event_id)).where(
                    NewsEvent.is_duplicate.is_(False), NewsEvent.timestamp_precision == "date_only"
                )
            ).scalar() or 0
        )
        official_filings = int(
            nsession.execute(
                select(func.count(NewsEvent.event_id))
                .join(Source, Source.source_id == NewsEvent.source_id)
                .where(NewsEvent.is_duplicate.is_(False), Source.trust_tier == "A")
            ).scalar() or 0
        )
        sources_active = int(
            nsession.execute(select(func.count(Source.source_id)).where(Source.is_active.is_(True))).scalar() or 0
        )

    sentiment_scored_count = int(len(sentiment_df))
    print(
        f"[event-study] Loaded {len(events_df)} relevant event-ticker pairs, "
        f"{sentiment_scored_count} sentiment rows across "
        f"{sorted(sentiment_df['model_name'].unique()) if not sentiment_df.empty else []}"
    )

    # 1. Daily + Intraday CAR computation (zero lookahead)
    daily_cars_df = compute_daily_event_cars(events_df, daily_stock_rets, daily_bench_ret)
    intraday_cars_df = compute_intraday_event_cars(events_df, hourly_stock_rets, hourly_bench_ret)
    print(
        f"[event-study] Computed daily CARs: {len(daily_cars_df)} event-ticker rows; "
        f"intraday 1h CARs (exact-only): {len(intraday_cars_df)} rows"
    )

    # 2. Empirical Model Comparison & Walk-Forward Weight Optimization
    # Primary target = strictly tradable post-t0-close CAR[+1,+5] (immune to ex-post intraday headlines).
    # Also compute CAR[0,+5] reaction+drift comparison for full transparency.
    model_weights_payload = compare_and_optimize_models(
        daily_cars_df, sentiment_df, target_col="car_post_1_p5"
    )
    reaction_0_5_payload = compare_and_optimize_models(
        daily_cars_df, sentiment_df, target_col="car_post_0_p5"
    )
    model_weights_payload["target_window"] = "car_post_1_p5"
    model_weights_payload["reaction_0_5_comparison"] = reaction_0_5_payload
    model_weights_payload["generated_at_utc"] = generated_at
    best_model = model_weights_payload.get("best_model")
    models_comp = model_weights_payload.get("models", [])
    learned_weights = model_weights_payload.get("learned_weights", {})

    # 3. Join primary (winning) model sentiment onto CAR rows
    prim_sent = _pick_primary_sentiment(sentiment_df, best_model)
    has_sentiment = not prim_sent.empty

    if has_sentiment and not daily_cars_df.empty:
        labeled_daily = daily_cars_df.merge(prim_sent, on="event_id", how="inner")
    else:
        labeled_daily = pd.DataFrame()

    if has_sentiment and not intraday_cars_df.empty:
        labeled_intraday = intraday_cars_df.merge(prim_sent, on="event_id", how="inner")
    else:
        labeled_intraday = pd.DataFrame()

    # 4. Aggregate Daily CAR curves by precision (all / exact / date_only)
    if not labeled_daily.empty:
        agg_all = build_car_curves(labeled_daily, is_intraday=False, precision_label="all")
        agg_exact = build_car_curves(
            labeled_daily[labeled_daily["timestamp_precision"] == "exact"],
            is_intraday=False,
            precision_label="exact",
        )
        agg_date_only = build_car_curves(
            labeled_daily[labeled_daily["timestamp_precision"] == "date_only"],
            is_intraday=False,
            precision_label="date_only",
        )
        agg_by_precision = {
            "all": agg_all,
            "exact": agg_exact,
            "date_only": agg_date_only,
        }
    else:
        agg_all = None
        agg_by_precision = {"all": None, "exact": None, "date_only": None}

    # 5. Per-ticker News-Following Score & Behavioral Classification
    ticker_scores = compute_news_following_scores(
        labeled_daily, securities_meta, latest_closes, min_directional_events=10
    )
    scored_list = [v for v in ticker_scores.values() if v.get("t_stat") is not None]
    top_followers = sorted(
        [v for v in scored_list if v["classification"] == "follows_news"],
        key=lambda x: (x["t_stat"] if x["t_stat"] is not None else -999.0),
        reverse=True,
    )[:10]
    top_priced_in = sorted(
        [v for v in scored_list if v["classification"] == "priced_in"],
        key=lambda x: (x["t_stat"] if x["t_stat"] is not None else 999.0),
    )[:10]

    # Session-bucket breakdown (separates ex-post intraday commentary from overnight/pre-market!)
    by_session_bucket: dict[str, Any] = {}
    if not labeled_daily.empty:
        for bkt in ("intraday", "after_hours", "pre_market", "weekend", "date_only"):
            sub_b = labeled_daily[labeled_daily["session_bucket"] == bkt]
            if sub_b.empty:
                continue
            pos_b = sub_b[sub_b["sentiment_label"] == "positive"]
            neg_b = sub_b[sub_b["sentiment_label"] == "negative"]
            by_session_bucket[bkt] = {
                "n_events": int(len(sub_b)),
                "n_positive": int(len(pos_b)),
                "n_negative": int(len(neg_b)),
                "ev0_pos_neg_spread": round(
                    float(pos_b["car_event_0"].mean() - neg_b["car_event_0"].mean()), 6
                )
                if len(pos_b) >= 3 and len(neg_b) >= 3
                else None,
                "post_1_5_pos_mean": round(float(pos_b["car_post_1_p5"].mean()), 6)
                if len(pos_b) >= 3
                else None,
                "post_1_5_neg_mean": round(float(neg_b["car_post_1_p5"].mean()), 6)
                if len(neg_b) >= 3
                else None,
                "post_1_5_pos_neg_spread": round(
                    float(pos_b["car_post_1_p5"].mean() - neg_b["car_post_1_p5"].mean()), 6
                )
                if len(pos_b) >= 3 and len(neg_b) >= 3
                else None,
            }

    # 6. Publisher Speed/Edge Leaderboard
    publishers = compute_publisher_leaderboard(
        labeled_daily, all_events_df=events_df, min_events=min_publisher_events
    )
    publishers_payload = {
        "status": "ready" if publishers else ("ready" if has_sentiment else "warming_up"),
        "generated_at_utc": generated_at,
        "min_events_threshold": min_publisher_events,
        "primary_model": best_model,
        "publishers": publishers,
    }

    # 7. Write proof_overview.json, model_weights.json, publishers.json
    output_dir.mkdir(parents=True, exist_ok=True)
    proof_payload = {
        "status": "ready" if has_sentiment else "warming_up",
        "generated_at_utc": generated_at,
        "primary_model": best_model,
        "methodology": {
            "daily_estimation_window": [DAILY_EST_START_OFFSET, DAILY_EST_END_OFFSET],
            "daily_event_window": [-5, 5],
            "intraday_estimation_window": [INTRADAY_EST_START_OFFSET, INTRADAY_EST_END_OFFSET],
            "intraday_event_window": [-6, 12],
            "date_only_anchor": "conservative_T_plus_1",
            "intraday_precision": "exact_only",
            "bar_date_tz": "Asia/Kolkata",
        },
        "totals": {
            "events_total": events_total,
            "relevant_events": relevant_events,
            "exact_events": exact_events,
            "date_only_events": date_only_events,
            "official_filings": official_filings,
            "sources_active": sources_active,
            "securities_count": len(nifty_tickers),
            "years_ohlcv": years_ohlcv,
            "ohlcv_start_date": min_d,
            "ohlcv_end_date": max_d,
            "sentiment_scored_count": sentiment_scored_count,
            "daily_car_events": int(len(daily_cars_df)),
            "intraday_car_events": int(len(intraday_cars_df)),
        },
        "aggregate_car": agg_all,
        "aggregate_car_by_precision": agg_by_precision,
        "by_session_bucket": by_session_bucket,
        "top_news_followers": top_followers,
        "top_priced_in": top_priced_in,
        "ticker_scores": ticker_scores,
        "publishers": publishers[:20],
        "model_summary": {
            "best_model": best_model,
            "learned_weights": learned_weights,
            "models": models_comp,
        }
        if has_sentiment
        else None,
        "note": (
            f"OLS market model estimated strictly on pre-event bars [{DAILY_EST_START_OFFSET}, {DAILY_EST_END_OFFSET}]. "
            f"date_only events anchored conservatively at T+1; intraday 1h uses exact timestamps only. "
            f"News-Following Scores, publisher edge, and primary learned weights use strictly tradable CAR[+1,+5] "
            f"(post-t0-close) to eliminate ex-post intraday commentary bias."
        ),
    }

    _write_json(output_dir / "proof_overview.json", proof_payload)
    _write_json(output_dir / "model_weights.json", model_weights_payload)
    _write_json(output_dir / "publishers.json", publishers_payload)

    # 8. Write per-ticker JSON files
    tickers_dir = output_dir / "tickers"
    tickers_dir.mkdir(parents=True, exist_ok=True)
    for ticker in nifty_tickers:
        t_daily = labeled_daily[labeled_daily["ticker"] == ticker] if not labeled_daily.empty else pd.DataFrame()
        t_intra = (
            labeled_intraday[labeled_intraday["ticker"] == ticker]
            if not labeled_intraday.empty
            else pd.DataFrame()
        )

        if not t_daily.empty:
            t_daily_all = build_car_curves(t_daily, is_intraday=False, precision_label="all")
            t_daily_exact = build_car_curves(
                t_daily[t_daily["timestamp_precision"] == "exact"],
                is_intraday=False,
                precision_label="exact",
            )
            t_daily_date_only = build_car_curves(
                t_daily[t_daily["timestamp_precision"] == "date_only"],
                is_intraday=False,
                precision_label="date_only",
            )
            by_source_tier = {}
            for tier in ("A", "B", "C", "D"):
                sub_t = t_daily[t_daily["trust_tier"] == tier]
                by_source_tier[tier] = (
                    build_car_curves(sub_t, is_intraday=False, precision_label="all")
                    if len(sub_t) > 0
                    else None
                )
            by_event_type = {}
            for etype, sub_e in t_daily.groupby("event_type"):
                if len(sub_e) >= min_event_type_events:
                    by_event_type[str(etype)] = build_car_curves(
                        sub_e, is_intraday=False, precision_label="all"
                    )
        else:
            t_daily_all = None
            t_daily_exact = None
            t_daily_date_only = None
            by_source_tier = {"A": None, "B": None, "C": None, "D": None}
            by_event_type = {}

        t_intraday_car = (
            build_car_curves(
                t_intra,
                is_intraday=True,
                note="Exact-timestamp events only (1h NSE bars, h=0 opens strictly >= published_at_utc).",
            )
            if not t_intra.empty
            else None
        )

        sentiment_channels = compute_sentiment_channels(
            events_df, sentiment_df, ticker, primary_model=best_model or ""
        )

        ticker_payload = {
            "ticker": ticker,
            "status": "ready" if has_sentiment else "warming_up",
            "generated_at_utc": generated_at,
            "primary_model": best_model,
            "news_following": ticker_scores.get(ticker),
            "daily_car": t_daily_all,
            "daily_car_by_precision": {
                "all": t_daily_all,
                "exact": t_daily_exact,
                "date_only": t_daily_date_only,
            },
            "intraday_car": t_intraday_car,
            "by_source_tier": by_source_tier,
            "by_event_type": by_event_type,
            "sentiment_channels": sentiment_channels,
            "model_comparison": models_comp,
            "learned_weights": learned_weights if has_sentiment else None,
            "best_model": best_model,
        }
        _write_json(tickers_dir / f"{ticker}.json", ticker_payload)

    elapsed = round(time.time() - t0, 2)
    print(f"[event-study] Wrote analytics JSON to {output_dir} in {elapsed}s (status={proof_payload['status']})")
    return {
        "status": proof_payload["status"],
        "elapsed_s": elapsed,
        "daily_car_events": len(daily_cars_df),
        "intraday_car_events": len(intraday_cars_df),
        "best_model": best_model,
        "learned_weights": learned_weights,
        "n_publishers": len(publishers),
        "n_followers": len([v for v in ticker_scores.values() if v["classification"] == "follows_news"]),
        "n_priced_in": len([v for v in ticker_scores.values() if v["classification"] == "priced_in"]),
        "n_overnight_gap": len([v for v in ticker_scores.values() if v["classification"] == "overnight_gap"]),
        "n_mixed": len([v for v in ticker_scores.values() if v["classification"] == "mixed"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run zero-lookahead Event Study & weight optimization.")
    parser.add_argument("--news-db", type=Path, default=DEFAULT_NEWS_SQLITE_PATH)
    parser.add_argument("--market-db", type=Path, default=DEFAULT_MARKET_SQLITE_PATH)
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "outputs" / "analytics")
    parser.add_argument("--min-publisher-events", type=int, default=MIN_PUBLISHER_EVENTS)
    parser.add_argument("--min-event-type-events", type=int, default=MIN_EVENT_TYPE_EVENTS)
    args = parser.parse_args()
    summary = run_event_study(
        news_db=args.news_db,
        market_db=args.market_db,
        output_dir=args.output_dir,
        min_publisher_events=args.min_publisher_events,
        min_event_type_events=args.min_event_type_events,
    )
    print(json.dumps(sanitize_for_json(summary), indent=2))


if __name__ == "__main__":
    main()
