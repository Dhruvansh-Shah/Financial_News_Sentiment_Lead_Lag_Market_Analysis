"""Zero-lookahead Pre- vs Post-News Event Study engine (Daily + 1h Intraday).

Strict bias safeguards enforced by design:
1. Always loads split/dividend-adjusted log returns via ``src/core/returns.py``
   (``adj_close`` preferred over raw ``close``; ``^NSEI`` backfilled with
   ``^BSESN`` for pre-2007 dates).
2. Normalizes daily ``PriceBar.bar_time_utc`` to ``Asia/Kolkata`` trading date
   on load to fix yfinance's ``18:30:00 UTC`` (= ``00:00 IST`` next day) offset
   without mutating ``market.db``. This fix is idempotent if DB dates are ever
   corrected upstream.
3. OLS market-model ``(alpha, beta)`` is estimated strictly on pre-event bars
   ``[idx0 - 120, idx0 - 10]`` inclusive (ends 10 bars strictly before t=0).
4. Strictly separates ``timestamp_precision == "exact"`` from ``"date_only"``:
   - ``date_only`` events are anchored conservatively at T+1 (first trading
     bar strictly AFTER ``session_date``).
   - ``date_only`` events are NEVER permitted in the 1h intraday Event Study.
   - ``after_hours`` / ``pre_market`` / ``weekend`` exact events already map to
     their next valid trading ``session_date`` via ``SessionAligner``.
5. Every JSON output is sanitized to eliminate ``NaN`` / ``Infinity``.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy import stats
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.models import (
    NewsEvent,
    NewsEventTicker,
    NewsSentiment,
    PriceBar,
    Security,
    Source,
)
from src.core.returns import load_composite_benchmark_returns, load_return_series

IST = ZoneInfo("Asia/Kolkata")

# Estimation and event window parameters (strictly pre-event estimation!)
DAILY_EST_START_OFFSET = -120
DAILY_EST_END_OFFSET = -10  # inclusive; strictly < 0
DAILY_MIN_EST_OBS = 60
DAILY_WINDOW = (-5, 5)
DAILY_DAYS = list(range(DAILY_WINDOW[0], DAILY_WINDOW[1] + 1))

INTRADAY_EST_START_OFFSET = -120
INTRADAY_EST_END_OFFSET = -10  # inclusive; strictly < 0
INTRADAY_MIN_EST_OBS = 60
INTRADAY_WINDOW = (-6, 12)
INTRADAY_HOURS = list(range(INTRADAY_WINDOW[0], INTRADAY_WINDOW[1] + 1))

MIN_PUBLISHER_EVENTS = 25
MIN_EVENT_TYPE_EVENTS = 20
DEFAULT_MAX_DAILY_GAP_DAYS = 10
DEFAULT_MAX_INTRADAY_GAP_HOURS = 96.0


def sanitize_for_json(obj: Any) -> Any:
    """Recursively convert numpy types and replace NaN/Inf/-Inf with None."""
    if obj is None:
        return None
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, int):
        return obj
    if isinstance(obj, str):
        return obj
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_for_json(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [sanitize_for_json(v) for v in obj.tolist()]
    return obj


def _to_utc(dt: datetime | str) -> datetime:
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _ist_date_from_bar_time(bar_time_utc: datetime | str) -> str:
    return _to_utc(bar_time_utc).astimezone(IST).date().isoformat()


def _build_raw_to_ist_date_map(
    msession: Session,
    tickers: list[str],
    timeframe: str = "1d",
) -> dict[str, dict[str, str]]:
    """Map raw PriceBar.session_date -> true IST trading session_date per ticker."""
    if not tickers:
        return {}
    rows = msession.execute(
        select(PriceBar.ticker, PriceBar.session_date, PriceBar.bar_time_utc).where(
            PriceBar.timeframe == timeframe,
            PriceBar.ticker.in_(tickers),
        )
    ).all()
    mapping: dict[str, dict[str, str]] = {t: {} for t in tickers}
    for ticker, raw_sd, bt in rows:
        if bt is None or raw_sd is None:
            continue
        mapping.setdefault(ticker, {})[str(raw_sd)] = _ist_date_from_bar_time(bt)
    return mapping


def _reindex_series_to_ist(series: pd.Series, raw_to_ist: dict[str, str]) -> pd.Series:
    if series.empty or not raw_to_ist:
        return series
    new_idx = [raw_to_ist.get(str(d), str(d)) for d in series.index]
    out = pd.Series(series.to_numpy(dtype=float), index=new_idx, name=series.name, dtype=float)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def load_ist_adjusted_daily_returns(
    msession: Session,
    ticker: str,
    benchmark_ticker: str = "^NSEI",
    secondary_benchmark: str | None = "^BSESN",
    _bench_cache: pd.Series | None = None,
) -> tuple[pd.Series, pd.Series]:
    """Load split-safe daily log returns via ``src/core/returns.py`` with IST dates.

    Returns ``(stock_returns, benchmark_returns)`` both indexed by true IST
    ``YYYY-MM-DD`` trading session dates.
    """
    stock_raw = load_return_series(msession, ticker, timeframe="1d", use_log_return=True)
    stock_map = _build_raw_to_ist_date_map(msession, [ticker], timeframe="1d").get(ticker, {})
    stock_ret = _reindex_series_to_ist(stock_raw, stock_map)

    if _bench_cache is not None:
        bench_ret = _bench_cache
    else:
        bench_raw = load_composite_benchmark_returns(
            msession,
            primary_ticker=benchmark_ticker,
            secondary_ticker=secondary_benchmark,
            timeframe="1d",
        )
        bench_tickers = [t for t in [benchmark_ticker, secondary_benchmark] if t]
        b_maps = _build_raw_to_ist_date_map(msession, bench_tickers, timeframe="1d")
        merged_map: dict[str, str] = {}
        for t in reversed(bench_tickers):  # primary overrides secondary if same raw date
            merged_map.update(b_maps.get(t, {}))
        bench_ret = _reindex_series_to_ist(bench_raw, merged_map)

    return stock_ret, bench_ret


def load_all_daily_returns(
    msession: Session,
    tickers: list[str],
    benchmark_ticker: str = "^NSEI",
    secondary_benchmark: str | None = "^BSESN",
) -> tuple[dict[str, pd.Series], pd.Series]:
    """Batch-load IST-adjusted daily log returns for all tickers + composite benchmark."""
    bench_tickers = [t for t in [benchmark_ticker, secondary_benchmark] if t]
    all_maps = _build_raw_to_ist_date_map(msession, tickers + bench_tickers, timeframe="1d")

    bench_raw = load_composite_benchmark_returns(
        msession,
        primary_ticker=benchmark_ticker,
        secondary_ticker=secondary_benchmark,
        timeframe="1d",
    )
    merged_bmap: dict[str, str] = {}
    for t in reversed(bench_tickers):
        merged_bmap.update(all_maps.get(t, {}))
    bench_ret = _reindex_series_to_ist(bench_raw, merged_bmap)

    stock_map: dict[str, pd.Series] = {}
    for t in tickers:
        s_raw = load_return_series(msession, t, timeframe="1d", use_log_return=True)
        stock_map[t] = _reindex_series_to_ist(s_raw, all_maps.get(t, {}))
    return stock_map, bench_ret


def load_all_intraday_returns(
    msession: Session,
    tickers: list[str],
    benchmark_ticker: str = "^NSEI",
) -> tuple[dict[str, pd.Series], pd.Series]:
    """Load split-safe 1h log returns keyed by timezone-aware UTC datetime."""
    bench_raw = load_return_series(msession, benchmark_ticker, timeframe="1h", use_log_return=True)
    if not bench_raw.empty:
        bench_raw = pd.Series(
            bench_raw.to_numpy(dtype=float),
            index=[_to_utc(dt) for dt in bench_raw.index],
            name=benchmark_ticker,
            dtype=float,
        )
        bench_raw = bench_raw[~bench_raw.index.duplicated(keep="last")].sort_index()

    stock_map: dict[str, pd.Series] = {}
    for t in tickers:
        s_raw = load_return_series(msession, t, timeframe="1h", use_log_return=True)
        if not s_raw.empty:
            s_raw = pd.Series(
                s_raw.to_numpy(dtype=float),
                index=[_to_utc(dt) for dt in s_raw.index],
                name=t,
                dtype=float,
            )
            s_raw = s_raw[~s_raw.index.duplicated(keep="last")].sort_index()
        stock_map[t] = s_raw
    return stock_map, bench_raw


def fit_market_model(
    stock_returns: np.ndarray,
    bench_returns: np.ndarray,
    idx0: int,
    est_start_offset: int = DAILY_EST_START_OFFSET,
    est_end_offset: int = DAILY_EST_END_OFFSET,
    min_obs: int = DAILY_MIN_EST_OBS,
) -> tuple[float, float] | None:
    """Fit OLS market model ``r_i = alpha + beta * r_m`` strictly pre-event.

    The estimation slice is ``[idx0 + est_start_offset, idx0 + est_end_offset]``
    inclusive. Raises ``ValueError`` if ``est_end_offset >= 0`` (lookahead guard).
    """
    if est_end_offset >= 0:
        raise ValueError(
            f"Lookahead violation: est_end_offset must be strictly < 0, got {est_end_offset}"
        )
    if est_start_offset > est_end_offset:
        raise ValueError("est_start_offset must be <= est_end_offset")

    start = idx0 + est_start_offset
    end = idx0 + est_end_offset + 1  # inclusive end
    if start < 0 or end <= start or end > len(stock_returns):
        return None

    y = stock_returns[start:end]
    x = bench_returns[start:end]
    mask = np.isfinite(x) & np.isfinite(y)
    n = int(mask.sum())
    if n < min_obs:
        return None

    xv = x[mask]
    yv = y[mask]
    x_mean = float(xv.mean())
    y_mean = float(yv.mean())
    dx = xv - x_mean
    var_x = float(np.dot(dx, dx))
    if not math.isfinite(var_x) or var_x < 1e-12:
        return None

    beta = float(np.dot(dx, yv - y_mean) / var_x)
    alpha = y_mean - beta * x_mean
    if not (math.isfinite(alpha) and math.isfinite(beta)):
        return None
    return alpha, beta


def resolve_daily_event_index(
    sorted_dates: list[str],
    session_date: str,
    timestamp_precision: str,
    max_calendar_gap_days: int = DEFAULT_MAX_DAILY_GAP_DAYS,
) -> int | None:
    """Resolve event ``t=0`` trading-bar index with zero lookahead.

    - ``exact``: first trading bar ``>= session_date`` (``after_hours`` /
      ``pre_market`` / ``weekend`` are already shifted to next session_date by
      ``SessionAligner``).
    - ``date_only``: conservative **T+1** — first trading bar strictly
      ``> session_date``.
    """
    if not sorted_dates or not session_date:
        return None
    if timestamp_precision == "exact":
        idx = bisect_left(sorted_dates, session_date)
    elif timestamp_precision == "date_only":
        idx = bisect_right(sorted_dates, session_date)
    else:
        return None

    if idx >= len(sorted_dates):
        return None

    try:
        gap = (date.fromisoformat(sorted_dates[idx]) - date.fromisoformat(session_date)).days
    except ValueError:
        return None
    if gap < 0 or gap > max_calendar_gap_days:
        return None
    return idx


def resolve_intraday_event_index(
    sorted_bar_times_utc: list[datetime],
    published_at_utc: datetime,
    timestamp_precision: str,
    max_gap_hours: float = DEFAULT_MAX_INTRADAY_GAP_HOURS,
) -> int | None:
    """Resolve event ``h=0`` 1h bar index — STRICTLY ``exact`` timestamps only.

    Always returns ``None`` for ``date_only`` (or any non-exact precision).
    Anchors at the first 1h bar whose open timestamp is ``>= published_at_utc``
    so the ``h=0`` return occurs strictly post-publication (no intra-bar lookahead).
    """
    if timestamp_precision != "exact":
        return None
    if not sorted_bar_times_utc:
        return None

    pub = _to_utc(published_at_utc)
    idx = bisect_left(sorted_bar_times_utc, pub)
    if idx >= len(sorted_bar_times_utc):
        return None

    gap_hours = (sorted_bar_times_utc[idx] - pub).total_seconds() / 3600.0
    if gap_hours < 0 or gap_hours > max_gap_hours:
        return None
    return idx


def load_event_records(nsession: Session, nifty_tickers: set[str]) -> pd.DataFrame:
    """Load deduplicated, relevant NSE/BSE news events with source metadata."""
    rows = nsession.execute(
        select(
            NewsEvent.event_id,
            NewsEvent.source_id,
            NewsEvent.publisher_name,
            NewsEvent.published_at_utc,
            NewsEvent.session_date,
            NewsEvent.session_bucket,
            NewsEvent.timestamp_precision,
            NewsEvent.cluster_id,
            NewsEvent.coverage_count,
            NewsEventTicker.ticker,
            NewsEventTicker.isin,
            NewsEventTicker.event_type,
            NewsEventTicker.materiality,
            NewsEventTicker.is_primary,
            Source.trust_tier,
            Source.source_type,
        )
        .join(NewsEventTicker, NewsEventTicker.event_id == NewsEvent.event_id)
        .join(Source, Source.source_id == NewsEvent.source_id)
        .where(
            NewsEvent.is_duplicate.is_(False),
            NewsEventTicker.is_relevant.is_(True),
            NewsEventTicker.ticker.in_(list(nifty_tickers)),
        )
    ).all()

    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(
        rows,
        columns=[
            "event_id",
            "source_id",
            "publisher_name",
            "published_at_utc",
            "session_date",
            "session_bucket",
            "timestamp_precision",
            "cluster_id",
            "coverage_count",
            "ticker",
            "isin",
            "event_type",
            "materiality",
            "is_primary",
            "trust_tier",
            "source_type",
        ],
    )
    df["published_at_utc"] = df["published_at_utc"].map(_to_utc)
    df["event_type"] = df["event_type"].fillna("general_news").astype(str)
    df["trust_tier"] = df["trust_tier"].fillna("D").astype(str)
    df["coverage_count"] = df["coverage_count"].fillna(1).astype(int)
    df["materiality"] = df["materiality"].astype(float)
    return df


def load_sentiment_records(nsession: Session) -> pd.DataFrame:
    """Load all model-versioned sentiment scores from ``news_sentiment``."""
    rows = nsession.execute(
        select(
            NewsSentiment.event_id,
            NewsSentiment.model_name,
            NewsSentiment.model_version,
            NewsSentiment.label,
            NewsSentiment.score,
            NewsSentiment.confidence,
        )
    ).all()
    if not rows:
        return pd.DataFrame(
            columns=["event_id", "model_name", "model_version", "label", "score", "confidence"]
        )
    df = pd.DataFrame(
        rows,
        columns=["event_id", "model_name", "model_version", "label", "score", "confidence"],
    )
    df["score"] = pd.to_numeric(df["score"], errors="coerce")
    df["confidence"] = pd.to_numeric(df["confidence"], errors="coerce")
    df = df[np.isfinite(df["score"])].copy()
    df["label"] = df["label"].astype(str).str.lower().str.strip()
    return df


def compute_daily_event_cars(
    events_df: pd.DataFrame,
    daily_stock_returns: dict[str, pd.Series],
    daily_bench_returns: pd.Series,
    est_start_offset: int = DAILY_EST_START_OFFSET,
    est_end_offset: int = DAILY_EST_END_OFFSET,
    min_obs: int = DAILY_MIN_EST_OBS,
) -> pd.DataFrame:
    """Compute daily AR/CAR matrices ``[t-5..t+5]`` for every valid event-ticker pair.

    Caches pre-event OLS ``(alpha, beta)`` per ``(ticker, idx0)`` for speed.
    """
    if events_df.empty or daily_bench_returns.empty:
        return pd.DataFrame()

    if est_end_offset >= 0:
        raise ValueError("est_end_offset must be strictly < 0")

    w_lo, w_hi = DAILY_WINDOW
    w_len = w_hi - w_lo + 1

    # Align every ticker to its own sorted trading-date list + aligned benchmark array
    ticker_arrays: dict[str, tuple[list[str], np.ndarray, np.ndarray]] = {}
    for ticker, s_ret in daily_stock_returns.items():
        if s_ret.empty:
            continue
        aligned = pd.concat(
            [s_ret.rename("s"), daily_bench_returns.rename("m")], axis=1, join="inner"
        ).sort_index()
        if len(aligned) < abs(est_start_offset) + w_len:
            continue
        ticker_arrays[ticker] = (
            list(aligned.index.astype(str)),
            aligned["s"].to_numpy(dtype=float),
            aligned["m"].to_numpy(dtype=float),
        )

    ols_cache: dict[tuple[str, int], tuple[float, float] | None] = {}
    records: list[dict[str, Any]] = []
    ar_rows: list[np.ndarray] = []
    car_rows: list[np.ndarray] = []

    for row in events_df.itertuples(index=False):
        t_data = ticker_arrays.get(row.ticker)
        if t_data is None:
            continue
        dates, s_arr, m_arr = t_data

        idx0 = resolve_daily_event_index(dates, row.session_date, row.timestamp_precision)
        if idx0 is None:
            continue
        if idx0 + w_lo < 0 or idx0 + w_hi >= len(dates):
            continue

        cache_key = (row.ticker, idx0)
        if cache_key in ols_cache:
            ab = ols_cache[cache_key]
        else:
            ab = fit_market_model(
                s_arr,
                m_arr,
                idx0,
                est_start_offset=est_start_offset,
                est_end_offset=est_end_offset,
                min_obs=min_obs,
            )
            ols_cache[cache_key] = ab
        if ab is None:
            continue

        alpha, beta = ab
        win_s = s_arr[idx0 + w_lo : idx0 + w_hi + 1]
        win_m = m_arr[idx0 + w_lo : idx0 + w_hi + 1]
        if not (np.all(np.isfinite(win_s)) and np.all(np.isfinite(win_m))):
            continue

        ar = win_s - (alpha + beta * win_m)
        car = np.cumsum(ar)

        # Indices within window [-5..+5]:
        # -5..-1 -> indices 0..4 (strictly pre-event)
        # 0      -> index 5
        # +1..+5 -> indices 6..10 (strictly post-t0)
        car_pre_m5_m1 = float(ar[0:5].sum())
        ar_0 = float(ar[5])
        car_post_0_p5 = float(ar[5:11].sum())
        car_post_1_p5 = float(ar[6:11].sum())

        records.append(
            {
                "event_id": row.event_id,
                "ticker": row.ticker,
                "source_id": row.source_id,
                "publisher_name": row.publisher_name,
                "published_at_utc": row.published_at_utc,
                "session_date": row.session_date,
                "session_bucket": row.session_bucket,
                "anchor_bar_date": dates[idx0],
                "est_end_date": dates[idx0 + est_end_offset],
                "timestamp_precision": row.timestamp_precision,
                "trust_tier": row.trust_tier,
                "event_type": row.event_type,
                "cluster_id": row.cluster_id,
                "coverage_count": int(row.coverage_count),
                "materiality": row.materiality,
                "alpha": alpha,
                "beta": beta,
                "car_pre_m5_0": car_pre_m5_m1,
                "car_event_0": ar_0,
                "car_post_0_p5": car_post_0_p5,
                "car_post_1_p5": car_post_1_p5,
            }
        )
        ar_rows.append(ar)
        car_rows.append(car)

    if not records:
        return pd.DataFrame()

    out = pd.DataFrame(records)
    car_mat = np.vstack(car_rows)
    ar_mat = np.vstack(ar_rows)
    for j, d in enumerate(DAILY_DAYS):
        out[f"ar_{d:+d}"] = ar_mat[:, j]
        out[f"car_{d:+d}"] = car_mat[:, j]
    return out


def compute_intraday_event_cars(
    events_df: pd.DataFrame,
    hourly_stock_returns: dict[str, pd.Series],
    hourly_bench_returns: pd.Series,
    est_start_offset: int = INTRADAY_EST_START_OFFSET,
    est_end_offset: int = INTRADAY_EST_END_OFFSET,
    min_obs: int = INTRADAY_MIN_EST_OBS,
) -> pd.DataFrame:
    """Compute 1h intraday AR/CAR matrices ``[-6h..+12h]`` for ``exact`` events only.

    Guarantees ZERO ``date_only`` leakage into intraday event studies.
    """
    if events_df.empty or hourly_bench_returns.empty:
        return pd.DataFrame()

    if est_end_offset >= 0:
        raise ValueError("est_end_offset must be strictly < 0")

    exact_df = events_df[events_df["timestamp_precision"] == "exact"]
    if exact_df.empty:
        return pd.DataFrame()

    w_lo, w_hi = INTRADAY_WINDOW
    w_len = w_hi - w_lo + 1

    ticker_arrays: dict[str, tuple[list[datetime], np.ndarray, np.ndarray]] = {}
    for ticker, s_ret in hourly_stock_returns.items():
        if s_ret.empty:
            continue
        aligned = pd.concat(
            [s_ret.rename("s"), hourly_bench_returns.rename("m")], axis=1, join="inner"
        ).sort_index()
        if len(aligned) < abs(est_start_offset) + w_len:
            continue
        ticker_arrays[ticker] = (
            list(aligned.index.to_pydatetime()),
            aligned["s"].to_numpy(dtype=float),
            aligned["m"].to_numpy(dtype=float),
        )

    ols_cache: dict[tuple[str, int], tuple[float, float] | None] = {}
    records: list[dict[str, Any]] = []
    car_rows: list[np.ndarray] = []

    for row in exact_df.itertuples(index=False):
        if row.timestamp_precision != "exact":
            continue
        t_data = ticker_arrays.get(row.ticker)
        if t_data is None:
            continue
        bar_times, s_arr, m_arr = t_data

        idx0 = resolve_intraday_event_index(
            bar_times, row.published_at_utc, row.timestamp_precision
        )
        if idx0 is None:
            continue
        if idx0 + w_lo < 0 or idx0 + w_hi >= len(bar_times):
            continue

        cache_key = (row.ticker, idx0)
        if cache_key in ols_cache:
            ab = ols_cache[cache_key]
        else:
            ab = fit_market_model(
                s_arr,
                m_arr,
                idx0,
                est_start_offset=est_start_offset,
                est_end_offset=est_end_offset,
                min_obs=min_obs,
            )
            ols_cache[cache_key] = ab
        if ab is None:
            continue

        alpha, beta = ab
        win_s = s_arr[idx0 + w_lo : idx0 + w_hi + 1]
        win_m = m_arr[idx0 + w_lo : idx0 + w_hi + 1]
        if not (np.all(np.isfinite(win_s)) and np.all(np.isfinite(win_m))):
            continue

        ar = win_s - (alpha + beta * win_m)
        car = np.cumsum(ar)

        records.append(
            {
                "event_id": row.event_id,
                "ticker": row.ticker,
                "source_id": row.source_id,
                "publisher_name": row.publisher_name,
                "published_at_utc": row.published_at_utc,
                "session_date": row.session_date,
                "anchor_bar_time_utc": bar_times[idx0].isoformat(),
                "timestamp_precision": "exact",
                "trust_tier": row.trust_tier,
                "event_type": row.event_type,
                "car_post_0_p12": float(ar[6:19].sum()),
            }
        )
        car_rows.append(car)

    if not records:
        return pd.DataFrame()

    out = pd.DataFrame(records)
    car_mat = np.vstack(car_rows)
    for j, h in enumerate(INTRADAY_HOURS):
        out[f"car_h{h:+d}"] = car_mat[:, j]
    return out


def _curve_points(
    mat: np.ndarray,
    offsets: list[int],
    offset_key: str,
) -> list[dict[str, Any]]:
    """Compute mean, standard error, and 95% t-CI curve across events."""
    n_rows = mat.shape[0]
    pts: list[dict[str, Any]] = []
    for j, off in enumerate(offsets):
        col = mat[:, j]
        col = col[np.isfinite(col)]
        n = int(col.size)
        if n == 0:
            pts.append(
                {offset_key: int(off), "mean": None, "se": None, "ci_low": None, "ci_high": None, "n": 0}
            )
            continue
        mean = float(col.mean())
        if n > 1:
            se = float(col.std(ddof=1) / math.sqrt(n))
            t_crit = float(stats.t.ppf(0.975, df=n - 1))
        else:
            se = 0.0
            t_crit = 0.0
        pts.append(
            {
                offset_key: int(off),
                "mean": round(mean, 6),
                "se": round(se, 6),
                "ci_low": round(mean - t_crit * se, 6),
                "ci_high": round(mean + t_crit * se, 6),
                "n": n,
            }
        )
    return pts


def build_car_curves(
    car_df: pd.DataFrame,
    is_intraday: bool = False,
    precision_label: str = "all",
    note: str | None = None,
) -> dict[str, Any] | None:
    """Aggregate ``positive`` / ``negative`` / ``neutral`` CAR curves with 95% CIs."""
    if car_df.empty or "sentiment_label" not in car_df.columns:
        return None

    if is_intraday:
        offsets = INTRADAY_HOURS
        cols = [f"car_h{h:+d}" for h in offsets]
        offset_key = "hour"
        win_key = "window_hours"
    else:
        offsets = DAILY_DAYS
        cols = [f"car_{d:+d}" for d in offsets]
        offset_key = "day"
        win_key = "window_days"

    missing = [c for c in cols if c not in car_df.columns]
    if missing:
        return None

    out: dict[str, Any] = {
        win_key: offsets,
    }
    if not is_intraday:
        out["precision"] = precision_label

    counts: dict[str, int] = {}
    total = 0
    for lbl in ("positive", "negative", "neutral"):
        sub = car_df[car_df["sentiment_label"] == lbl]
        n = int(len(sub))
        counts[lbl] = n
        total += n
        if n > 0:
            out[lbl] = _curve_points(sub[cols].to_numpy(dtype=float), offsets, offset_key)
        else:
            out[lbl] = [
                {offset_key: int(o), "mean": None, "se": None, "ci_low": None, "ci_high": None, "n": 0}
                for o in offsets
            ]

    counts["total"] = total
    out["event_counts"] = counts
    if note:
        out["note"] = note
    return out


def compute_news_following_scores(
    labeled_daily_df: pd.DataFrame,
    securities_meta: dict[str, dict[str, Any]],
    latest_closes: dict[str, float | None],
    min_directional_events: int = 10,
) -> dict[str, dict[str, Any]]:
    """Compute per-ticker News-Following Score & behavioral classification.

    Uses sign-aligned abnormal returns on directional (positive/negative) events:
    - ``car_pre_m5_0``: mean ``sign * sum(AR[-5..-1])`` (pre-news move in news direction)
    - ``car_event_0``: mean ``sign * AR[0]`` (event-day reaction; may include ex-post intraday move)
    - ``car_post_0_p5``: mean ``sign * sum(AR[0..+5])`` (total reaction + drift)
    - ``car_post_1_p5``: mean ``sign * sum(AR[+1..+5])`` (**strictly tradable** post-t0-close drift)
    - ``t_stat`` / ``p_value`` / ``score`` are computed strictly on ``car_post_1_p5`` so
      ex-post intraday headlines cannot inflate a ticker's News-Following Score.
    - ``score``: bounded ``[0, 100]`` index = ``clip(50 + 15 * t_stat, 0, 100)``.
    """
    scores: dict[str, dict[str, Any]] = {}
    if not labeled_daily_df.empty and "sentiment_label" in labeled_daily_df.columns:
        dir_df = labeled_daily_df[
            labeled_daily_df["sentiment_label"].isin(["positive", "negative"])
        ].copy()
    else:
        dir_df = pd.DataFrame()
    if not dir_df.empty:
        sign = np.where(dir_df["sentiment_label"] == "positive", 1.0, -1.0)
        dir_df["s_pre"] = sign * dir_df["car_pre_m5_0"].to_numpy(dtype=float)
        dir_df["s_ev0"] = sign * dir_df["car_event_0"].to_numpy(dtype=float)
        dir_df["s_post_0_5"] = sign * dir_df["car_post_0_p5"].to_numpy(dtype=float)
        dir_df["s_post_1_5"] = sign * dir_df["car_post_1_p5"].to_numpy(dtype=float)

    for ticker, meta in sorted(securities_meta.items()):
        sub = dir_df[dir_df["ticker"] == ticker] if not dir_df.empty else pd.DataFrame()
        n = int(len(sub))
        if n < min_directional_events:
            scores[ticker] = {
                "ticker": ticker,
                "company_name": meta.get("company_name"),
                "sector": meta.get("sector"),
                "tier": meta.get("tier"),
                "classification": "mixed",
                "score": 50.0 if n > 0 else None,
                "car_pre_m5_0": round(float(sub["s_pre"].mean()), 6) if n > 0 else None,
                "car_event_0": round(float(sub["s_ev0"].mean()), 6) if n > 0 else None,
                "car_post_0_p5": round(float(sub["s_post_0_5"].mean()), 6) if n > 0 else None,
                "car_post_1_p5": round(float(sub["s_post_1_5"].mean()), 6) if n > 0 else None,
                "t_stat": None,
                "t_stat_post_0_5": None,
                "p_value": None,
                "n_events": n,
                "latest_close": latest_closes.get(ticker),
            }
            continue

        vals_15 = sub["s_post_1_5"].to_numpy(dtype=float)
        vals_15 = vals_15[np.isfinite(vals_15)]
        vals_05 = sub["s_post_0_5"].to_numpy(dtype=float)
        vals_05 = vals_05[np.isfinite(vals_05)]
        n = int(vals_15.size)
        pre_mean = float(np.nanmean(sub["s_pre"].to_numpy(dtype=float)))
        ev0_mean = float(np.nanmean(sub["s_ev0"].to_numpy(dtype=float)))
        post_0_5 = float(vals_05.mean()) if vals_05.size else 0.0
        post_1_5 = float(vals_15.mean()) if vals_15.size else 0.0

        if n > 1 and float(vals_15.std(ddof=1)) > 1e-12:
            t_res = stats.ttest_1samp(vals_15, popmean=0.0)
            t_stat = float(t_res.statistic)
            p_val = float(t_res.pvalue)
        else:
            t_stat = 0.0
            p_val = 1.0

        if vals_05.size > 1 and float(vals_05.std(ddof=1)) > 1e-12:
            t_stat_05 = float(stats.ttest_1samp(vals_05, popmean=0.0).statistic)
        else:
            t_stat_05 = 0.0

        # Principled classification based strictly on tradable post-t0-close drift
        if post_1_5 > 0.001 and t_stat >= 1.28:
            classification = "follows_news"
        elif (pre_mean > 0.0015 and post_1_5 <= 0.0005) or (post_1_5 < -0.001 and t_stat <= -1.28):
            classification = "priced_in"
        elif ev0_mean > 0.002 and abs(post_1_5) <= 0.0015:
            classification = "overnight_gap"
        else:
            classification = "mixed"

        score = float(np.clip(50.0 + 15.0 * t_stat, 0.0, 100.0))
        scores[ticker] = {
            "ticker": ticker,
            "company_name": meta.get("company_name"),
            "sector": meta.get("sector"),
            "tier": meta.get("tier"),
            "classification": classification,
            "score": round(score, 2),
            "car_pre_m5_0": round(pre_mean, 6),
            "car_event_0": round(ev0_mean, 6),
            "car_post_0_p5": round(post_0_5, 6),
            "car_post_1_p5": round(post_1_5, 6),
            "t_stat": round(t_stat, 4),
            "t_stat_post_0_5": round(t_stat_05, 4),
            "p_value": round(p_val, 6),
            "n_events": n,
            "latest_close": latest_closes.get(ticker),
        }

    return scores


def compute_publisher_leaderboard(
    labeled_daily_df: pd.DataFrame,
    all_events_df: pd.DataFrame | None = None,
    min_events: int = MIN_PUBLISHER_EVENTS,
) -> list[dict[str, Any]]:
    """Rank publishers by speed (cluster lead minutes) and empirical CAR edge.

    Applies ``min_events`` threshold so tiny publishers cannot dominate rankings.
    """
    if labeled_daily_df.empty:
        return []

    # Compute cluster lead time strictly on exact-timestamp multi-article clusters
    lead_by_publisher: dict[tuple[str, str], float] = {}
    if all_events_df is not None and not all_events_df.empty:
        exact_ev = all_events_df[
            (all_events_df["timestamp_precision"] == "exact")
            & all_events_df["cluster_id"].notna()
        ].drop_duplicates(subset=["event_id"])
        if not exact_ev.empty:
            cluster_sizes = exact_ev.groupby("cluster_id")["event_id"].transform("count")
            multi = exact_ev[cluster_sizes >= 2].copy()
            if not multi.empty:
                multi["ts_epoch"] = multi["published_at_utc"].map(lambda dt: _to_utc(dt).timestamp())
                cluster_mean = multi.groupby("cluster_id")["ts_epoch"].transform("mean")
                # Positive = published earlier than cluster peer average
                multi["lead_minutes"] = (cluster_mean - multi["ts_epoch"]) / 60.0
                grp_lead = multi.groupby(["source_id", "publisher_name"])["lead_minutes"].mean()
                for (sid, pname), val in grp_lead.items():
                    if math.isfinite(float(val)):
                        lead_by_publisher[(str(sid), str(pname))] = float(val)

    rows: list[dict[str, Any]] = []
    grouped = labeled_daily_df.groupby(["source_id", "publisher_name", "trust_tier"])
    for (source_id, publisher_name, trust_tier), g in grouped:
        n = int(len(g))
        if n < min_events:
            continue

        # Evaluate publisher edge on strictly tradable post-t0-close CAR[+1,+5]
        # (prevents ex-post intraday commentary blogs from topping the leaderboard!)
        car_post = g["car_post_1_p5"].to_numpy(dtype=float)
        avg_abs_car = float(np.nanmean(np.abs(car_post)))

        pos = g[g["sentiment_label"] == "positive"]["car_post_1_p5"].to_numpy(dtype=float)
        neg = g[g["sentiment_label"] == "negative"]["car_post_1_p5"].to_numpy(dtype=float)
        if pos.size >= 3 and neg.size >= 3:
            spread = float(np.nanmean(pos) - np.nanmean(neg))
        else:
            spread = None

        pos_0 = g[g["sentiment_label"] == "positive"]["car_event_0"].to_numpy(dtype=float)
        neg_0 = g[g["sentiment_label"] == "negative"]["car_event_0"].to_numpy(dtype=float)
        ev0_spread = (
            float(np.nanmean(pos_0) - np.nanmean(neg_0))
            if pos_0.size >= 3 and neg_0.size >= 3
            else None
        )

        dir_g = g[g["sentiment_label"].isin(["positive", "negative"])]
        if len(dir_g) >= 5:
            sign = np.where(dir_g["sentiment_label"] == "positive", 1.0, -1.0)
            hit_rate = float(np.mean(sign * dir_g["car_post_1_p5"].to_numpy(dtype=float) > 0))
        else:
            hit_rate = None

        avg_lead = lead_by_publisher.get((str(source_id), str(publisher_name)))

        # Transparent composite edge score (0..100 scale) on strictly tradable CAR[+1,+5]
        spread_component = float(np.clip((spread or 0.0) * 1500.0, -30.0, 30.0))
        hit_component = float(np.clip(((hit_rate if hit_rate is not None else 0.5) - 0.5) * 100.0, -25.0, 25.0))
        lead_component = float(np.clip((avg_lead or 0.0) / 10.0, -10.0, 10.0))
        edge_score = float(np.clip(50.0 + spread_component + hit_component + lead_component, 0.0, 100.0))

        rows.append(
            {
                "source_id": str(source_id),
                "publisher_name": str(publisher_name),
                "trust_tier": str(trust_tier),
                "n_events": n,
                "avg_abs_car_post": round(avg_abs_car, 6),
                "pos_neg_spread": round(spread, 6) if spread is not None else None,
                "ev0_spread": round(ev0_spread, 6) if ev0_spread is not None else None,
                "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
                "avg_lead_minutes": round(avg_lead, 2) if avg_lead is not None else None,
                "edge_score": round(edge_score, 2),
            }
        )

    rows.sort(key=lambda r: (r["edge_score"] if r["edge_score"] is not None else -1.0, r["n_events"]), reverse=True)
    return rows


def compute_sentiment_channels(
    events_df: pd.DataFrame,
    sentiment_df: pd.DataFrame,
    ticker: str,
    primary_model: str,
    half_life_days: float = 7.0,
    reference_utc: datetime | None = None,
) -> dict[str, Any]:
    """Channel-split exponentially decayed sentiment for a single ticker."""
    if events_df.empty or sentiment_df.empty:
        empty_ch = {"score": None, "n_events": 0, "effective_weight": 0.0, "latest_event_utc": None}
        return {
            "status": "warming_up",
            "half_life_days": half_life_days,
            "filing_tier_a": empty_ch,
            "media_tier_b": empty_ch,
            "social_tier_c": empty_ch,
            "by_model": {},
        }

    t_ev = events_df[events_df["ticker"] == ticker].copy()
    if t_ev.empty:
        empty_ch = {"score": None, "n_events": 0, "effective_weight": 0.0, "latest_event_utc": None}
        return {
            "status": "ready",
            "half_life_days": half_life_days,
            "filing_tier_a": empty_ch,
            "media_tier_b": empty_ch,
            "social_tier_c": empty_ch,
            "by_model": {},
        }

    ref = _to_utc(reference_utc) if reference_utc else max(t_ev["published_at_utc"])
    lam = math.log(2.0) / max(half_life_days, 1e-6)

    def _agg_channel(df_sub: pd.DataFrame) -> dict[str, Any]:
        if df_sub.empty:
            return {"score": None, "n_events": 0, "effective_weight": 0.0, "latest_event_utc": None}
        ages = np.array(
            [max(0.0, (ref - _to_utc(ts)).total_seconds() / 86400.0) for ts in df_sub["published_at_utc"]],
            dtype=float,
        )
        buzz = 1.0 + np.log1p(np.maximum(df_sub["coverage_count"].to_numpy(dtype=float) - 1.0, 0.0))
        weights = np.exp(-lam * ages) * buzz
        w_sum = float(weights.sum())
        vals = df_sub["score"].to_numpy(dtype=float)
        agg = float(np.dot(weights, vals) / w_sum) if w_sum > 1e-12 else None
        latest_ts = max(df_sub["published_at_utc"]).isoformat()
        return {
            "score": round(agg, 6) if agg is not None and math.isfinite(agg) else None,
            "n_events": int(len(df_sub)),
            "effective_weight": round(w_sum, 4),
            "latest_event_utc": latest_ts,
        }

    prim_sent = sentiment_df[sentiment_df["model_name"] == primary_model][["event_id", "score"]]
    joined = t_ev.merge(prim_sent, on="event_id", how="inner")

    by_model: dict[str, Any] = {}
    for mname, ms in sentiment_df.groupby("model_name"):
        mj = t_ev.merge(ms[["event_id", "score"]], on="event_id", how="inner")
        by_model[str(mname)] = _agg_channel(mj)

    return {
        "status": "ready" if not joined.empty else "warming_up",
        "half_life_days": half_life_days,
        "filing_tier_a": _agg_channel(joined[joined["trust_tier"] == "A"]),
        "media_tier_b": _agg_channel(joined[joined["trust_tier"] == "B"]),
        "social_tier_c": _agg_channel(joined[joined["trust_tier"] == "C"]),
        "by_model": by_model,
    }
