"""Strict NO-LOOKAHEAD & statistical-integrity audit tests.

Audits:
1. OLS market-model beta window ends strictly before t=0 (raises if est_end_offset >= 0).
2. `date_only` rows NEVER enter the 1h intraday Event Study.
3. `date_only` rows anchor conservatively at T+1 (strictly > session_date).
4. `after_hours` rows in live data/news.db NEVER evaluate at same-day IST close.
5. Intraday 1h bars open strictly >= published_at_utc (zero intra-bar lookahead).
6. Daily return loader prefers `adj_close` over raw `close` (split-safe) and
   handles yfinance's 18:30:00Z -> IST +1 day shift idempotently.
7. Walk-forward weight optimizer enforces chronological order + purged embargo
   gap and contains zero hardcoded 0.70/0.30 blend.
8. Live analytics outputs/analytics/*.json contain zero NaN/Infinity and satisfy
   all lookahead invariants.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from src.core.analytics.event_study import (
    DAILY_EST_END_OFFSET,
    DAILY_EST_START_OFFSET,
    INTRADAY_EST_END_OFFSET,
    INTRADAY_EST_START_OFFSET,
    compute_daily_event_cars,
    compute_intraday_event_cars,
    fit_market_model,
    load_ist_adjusted_daily_returns,
    resolve_daily_event_index,
    resolve_intraday_event_index,
)
from src.core.analytics.weight_optimizer import (
    compare_and_optimize_models,
    fit_constrained_ridge,
)
from src.core.db import get_market_session, init_market_db
from src.core.pipeline import seed_securities, upsert_price_bars
from src.core.schemas import RawPriceBar

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NEWS_DB_PATH = PROJECT_ROOT / "data" / "news.db"
MARKET_DB_PATH = PROJECT_ROOT / "data" / "market.db"
ANALYTICS_DIR = PROJECT_ROOT / "outputs" / "analytics"
IST = ZoneInfo("Asia/Kolkata")


def _open_ro(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _assert_no_nan_inf(obj, path: str = "$") -> None:
    if isinstance(obj, float):
        assert math.isfinite(obj), f"Non-finite float {obj!r} at {path}"
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_nan_inf(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _assert_no_nan_inf(v, f"{path}[{i}]")


# ==============================================================================
# 1. OLS ESTIMATION WINDOW & ZERO-LOOKAHEAD GUARDS
# ==============================================================================

def test_ols_estimation_window_strictly_before_t0():
    assert DAILY_EST_START_OFFSET < DAILY_EST_END_OFFSET < 0
    assert INTRADAY_EST_START_OFFSET < INTRADAY_EST_END_OFFSET < 0

    rng = np.random.default_rng(42)
    m = rng.normal(0, 0.01, size=200)
    s = 0.001 + 1.2 * m + rng.normal(0, 0.005, size=200)

    # Rejects any window touching t=0 or post-event bars
    for bad_end in (0, 1, 5):
        with pytest.raises(ValueError, match="Lookahead violation"):
            fit_market_model(s, m, idx0=150, est_start_offset=-120, est_end_offset=bad_end)

    # Verify poisoning t=0..t+5 with massive jumps does NOT change OLS (alpha, beta)
    ab_clean = fit_market_model(s, m, idx0=150)
    assert ab_clean is not None
    s_poisoned = s.copy()
    s_poisoned[141:] = 999.0  # poison everything from idx0-9 onward (including t=0..+5)
    ab_poisoned = fit_market_model(s_poisoned, m, idx0=150)
    assert ab_poisoned is not None
    assert math.isclose(ab_clean[0], ab_poisoned[0], rel_tol=1e-12, abs_tol=1e-12)
    assert math.isclose(ab_clean[1], ab_poisoned[1], rel_tol=1e-12, abs_tol=1e-12)


# ==============================================================================
# 2. DATE_ONLY & INTRADAY PRECISION ISOLATION
# ==============================================================================

def test_date_only_anchors_conservatively_at_t_plus_1():
    dates = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28"]
    assert resolve_daily_event_index(dates, "2026-12-22", "exact") == 1  # same day
    assert resolve_daily_event_index(dates, "2026-12-22", "date_only") == 2  # strictly T+1
    # Unknown precision rejected
    assert resolve_daily_event_index(dates, "2026-12-22", "unknown") is None


def test_date_only_never_enters_intraday_1h_event_study():
    base = datetime(2026, 6, 1, 3, 45, tzinfo=timezone.utc)
    bar_times = [base + timedelta(hours=i) for i in range(200)]

    # Direct resolver guard
    assert resolve_intraday_event_index(bar_times, bar_times[150], "date_only") is None
    assert resolve_intraday_event_index(bar_times, bar_times[150], "approx") is None
    # Exact anchors strictly at first bar >= published_at_utc (no intra-bar lookahead)
    mid_bar = bar_times[150] + timedelta(minutes=15)
    assert resolve_intraday_event_index(bar_times, mid_bar, "exact") == 151

    # End-to-end compute_intraday_event_cars must drop ALL date_only rows
    rng = np.random.default_rng(7)
    m_ret = pd.Series(rng.normal(0, 0.005, size=200), index=bar_times)
    s_ret = pd.Series(1.1 * m_ret.to_numpy() + rng.normal(0, 0.002, size=200), index=bar_times)

    events_df = pd.DataFrame([
        {
            "event_id": "ev_exact",
            "ticker": "RELIANCE.NS",
            "source_id": "bse",
            "publisher_name": "BSE",
            "published_at_utc": bar_times[150] + timedelta(minutes=10),
            "session_date": "2026-06-07",
            "timestamp_precision": "exact",
            "trust_tier": "A",
            "event_type": "earnings",
        },
        {
            "event_id": "ev_date_only",
            "ticker": "RELIANCE.NS",
            "source_id": "kaggle",
            "publisher_name": "Kaggle",
            "published_at_utc": bar_times[155],
            "session_date": "2026-06-07",
            "timestamp_precision": "date_only",
            "trust_tier": "D",
            "event_type": "general_news",
        },
    ])
    intra = compute_intraday_event_cars(events_df, {"RELIANCE.NS": s_ret}, m_ret)
    assert list(intra["event_id"]) == ["ev_exact"]
    assert (intra["timestamp_precision"] == "exact").all()
    assert "ev_date_only" not in set(intra["event_id"])
    # Verify anchor bar open >= published_at_utc
    anchor_dt = datetime.fromisoformat(intra.iloc[0]["anchor_bar_time_utc"])
    assert anchor_dt >= events_df.iloc[0]["published_at_utc"]


def test_daily_event_cars_est_end_date_strictly_before_anchor():
    dates = pd.bdate_range("2025-01-01", periods=200).strftime("%Y-%m-%d").tolist()
    rng = np.random.default_rng(11)
    m_ret = pd.Series(rng.normal(0, 0.01, size=200), index=dates)
    s_ret = pd.Series(0.9 * m_ret.to_numpy() + rng.normal(0, 0.004, size=200), index=dates)

    events_df = pd.DataFrame([
        {
            "event_id": "ev_d1",
            "ticker": "TCS.NS",
            "source_id": "et",
            "publisher_name": "ET",
            "published_at_utc": datetime(2025, 8, 1, 5, 0, tzinfo=timezone.utc),
            "session_date": dates[150],
            "session_bucket": "intraday",
            "timestamp_precision": "exact",
            "cluster_id": "c1",
            "coverage_count": 1,
            "materiality": 0.9,
            "trust_tier": "B",
            "event_type": "earnings",
        },
        {
            "event_id": "ev_d2",
            "ticker": "TCS.NS",
            "source_id": "kaggle",
            "publisher_name": "Kaggle",
            "published_at_utc": datetime(2025, 8, 1, 0, 0, tzinfo=timezone.utc),
            "session_date": dates[150],
            "session_bucket": "date_only",
            "timestamp_precision": "date_only",
            "cluster_id": "c2",
            "coverage_count": 1,
            "materiality": 0.5,
            "trust_tier": "D",
            "event_type": "general_news",
        },
    ])
    cars = compute_daily_event_cars(events_df, {"TCS.NS": s_ret}, m_ret)
    assert len(cars) == 2
    for row in cars.itertuples(index=False):
        assert row.est_end_date < row.anchor_bar_date
    exact_row = cars[cars["event_id"] == "ev_d1"].iloc[0]
    date_only_row = cars[cars["event_id"] == "ev_d2"].iloc[0]
    assert exact_row["anchor_bar_date"] == dates[150]
    assert date_only_row["anchor_bar_date"] == dates[151]  # strictly T+1


# ==============================================================================
# 3. ADJ_CLOSE SPLIT SAFETY & IST 1D BAR NORMALIZATION
# ==============================================================================

def test_load_ist_adjusted_daily_returns_uses_adj_close_and_fixes_ist_shift(tmp_path):
    mkt_url = f"sqlite:///{tmp_path / 'market.db'}"
    init_market_db(mkt_url)
    with get_market_session(mkt_url) as ms:
        seed_securities(ms, "IN", [
            {"isin": "INE002A01018", "primary_ticker": "RELIANCE.NS", "exchange": "NSE", "company_name": "RIL"},
            {"isin": "IDX_IN_NSEI", "primary_ticker": "^NSEI", "exchange": "INDEX", "company_name": "NIFTY"},
        ])
        # Simulate yfinance 18:30:00Z (= 00:00 IST next day) AND a 2:1 split where raw close halves
        # Day 1: IST 2026-12-28 (stored as UTC 2026-12-27 18:30:00, raw session_date='2026-12-27')
        # Day 2: IST 2026-12-29 (stored as UTC 2026-12-28 18:30:00, raw session_date='2026-12-28')
        bars = [
            RawPriceBar(
                isin="INE002A01018", ticker="RELIANCE.NS", market_code="IN", timeframe="1d",
                bar_time_utc=datetime(2026, 12, 27, 18, 30, tzinfo=timezone.utc),
                session_date="2026-12-27", open=200, high=200, low=200, close=200, adj_close=100, volume=1000,
            ),
            RawPriceBar(
                isin="INE002A01018", ticker="RELIANCE.NS", market_code="IN", timeframe="1d",
                bar_time_utc=datetime(2026, 12, 28, 18, 30, tzinfo=timezone.utc),
                session_date="2026-12-28", open=100, high=100, low=100, close=100, adj_close=100, volume=2000,
            ),
            RawPriceBar(
                isin="IDX_IN_NSEI", ticker="^NSEI", market_code="IN", timeframe="1d",
                bar_time_utc=datetime(2026, 12, 27, 18, 30, tzinfo=timezone.utc),
                session_date="2026-12-27", open=24000, high=24000, low=24000, close=24000, adj_close=24000, volume=0,
            ),
            RawPriceBar(
                isin="IDX_IN_NSEI", ticker="^NSEI", market_code="IN", timeframe="1d",
                bar_time_utc=datetime(2026, 12, 28, 18, 30, tzinfo=timezone.utc),
                session_date="2026-12-28", open=24240, high=24240, low=24240, close=24240, adj_close=24240, volume=0,
            ),
        ]
        upsert_price_bars(ms, bars)
        s_ret, b_ret = load_ist_adjusted_daily_returns(ms, "RELIANCE.NS", "^NSEI", secondary_benchmark=None)
        assert list(s_ret.index) == ["2026-12-29"], f"Expected IST date 2026-12-29, got {list(s_ret.index)}"
        assert list(b_ret.index) == ["2026-12-29"]
        assert abs(float(s_ret.iloc[0])) < 1e-12, "Split must yield 0.0 log return via adj_close"


# ==============================================================================
# 4. WALK-FORWARD OPTIMIZER EMBARGO & NON-HARDCODED WEIGHTS
# ==============================================================================

def test_walk_forward_optimizer_learns_weights_with_embargo():
    rng = np.random.default_rng(123)
    n = 300
    dates = pd.bdate_range("2024-01-01", periods=n).strftime("%Y-%m-%d").tolist()
    pub_ts = [datetime.fromisoformat(d).replace(tzinfo=timezone.utc) for d in dates]

    # Model A is strongly predictive; Model B is pure noise
    sig_a = rng.normal(0, 0.5, size=n)
    sig_b = rng.normal(0, 0.5, size=n)
    target = 0.03 * sig_a + rng.normal(0, 0.005, size=n)

    daily_cars = pd.DataFrame({
        "event_id": [f"e_{i}" for i in range(n)],
        "ticker": ["INFY.NS"] * n,
        "session_date": dates,
        "anchor_bar_date": dates,
        "published_at_utc": pub_ts,
        "car_post_1_p5": target,
    })
    sent_rows = []
    for i in range(n):
        sent_rows.append({
            "event_id": f"e_{i}", "model_name": "model_a", "model_version": "v1",
            "label": "positive" if sig_a[i] > 0 else "negative", "score": float(np.clip(sig_a[i], -1, 1)), "confidence": 0.9,
        })
        sent_rows.append({
            "event_id": f"e_{i}", "model_name": "model_b", "model_version": "v1",
            "label": "positive" if sig_b[i] > 0 else "negative", "score": float(np.clip(sig_b[i], -1, 1)), "confidence": 0.5,
        })
    sent_df = pd.DataFrame(sent_rows)

    res = compare_and_optimize_models(daily_cars, sent_df, target_col="car_post_1_p5", embargo_days=8, n_folds=5)
    assert res["status"] == "ready"
    assert res["best_model"] == "model_a"
    w = res["learned_weights"]
    assert w["model_a"] > 0.80 and w["model_b"] < 0.20
    assert math.isclose(sum(w.values()), 1.0, abs_tol=1e-2)
    assert res["walk_forward"]["embargo_days"] == 8
    assert res["walk_forward"]["n_folds"] >= 3

    # Verify non-negativity + simplex sum for constrained ridge
    w_direct = fit_constrained_ridge(np.column_stack([sig_a, sig_b]), target, alpha=0.2)
    assert np.all(w_direct >= -1e-12)
    assert math.isclose(float(w_direct.sum()), 1.0, abs_tol=1e-9)


# ==============================================================================
# 5. LIVE DB AFTER_HOURS AUDIT & ANALYTICS JSON AUDIT
# ==============================================================================

@pytest.mark.skipif(not NEWS_DB_PATH.exists(), reason="Shared data/news.db not available")
def test_live_after_hours_rows_never_map_to_same_day_ist_close():
    conn = _open_ro(NEWS_DB_PATH)
    try:
        rows = conn.execute(
            """
            SELECT event_id, published_at_utc, session_date, timestamp_precision
            FROM news_events
            WHERE session_bucket = 'after_hours'
            """
        ).fetchall()
        assert len(rows) > 0
        violations = []
        for r in rows:
            assert r["timestamp_precision"] == "exact", f"date_only in after_hours: {r['event_id']}"
            pub = datetime.fromisoformat(str(r["published_at_utc"]).replace("Z", "+00:00"))
            if pub.tzinfo is None:
                pub = pub.replace(tzinfo=timezone.utc)
            pub_ist_date = pub.astimezone(IST).date().isoformat()
            if str(r["session_date"]) <= pub_ist_date:
                violations.append((r["event_id"], pub_ist_date, r["session_date"]))
        assert not violations, f"Found {len(violations)} after_hours lookahead rows: {violations[:5]}"
    finally:
        conn.close()


@pytest.mark.skipif(not ANALYTICS_DIR.exists(), reason="outputs/analytics not generated")
def test_live_analytics_outputs_zero_nan_and_exact_intraday_only():
    proof_path = ANALYTICS_DIR / "proof_overview.json"
    weights_path = ANALYTICS_DIR / "model_weights.json"
    pubs_path = ANALYTICS_DIR / "publishers.json"
    assert proof_path.is_file(), "proof_overview.json missing"
    assert weights_path.is_file(), "model_weights.json missing"
    assert pubs_path.is_file(), "publishers.json missing"

    for p in (proof_path, weights_path, pubs_path):
        raw = p.read_text(encoding="utf-8")
        data = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"Illegal JSON constant {c} in {p}")))
        _assert_no_nan_inf(data, str(p.name))

    proof = json.loads(proof_path.read_text(encoding="utf-8"))
    assert proof["methodology"]["daily_estimation_window"][1] < 0
    assert proof["methodology"]["intraday_estimation_window"][1] < 0
    assert proof["methodology"]["date_only_anchor"] == "conservative_T_plus_1"
    assert proof["methodology"]["intraday_precision"] == "exact_only"
    assert proof["methodology"]["bar_date_tz"] == "Asia/Kolkata"

    weights = json.loads(weights_path.read_text(encoding="utf-8"))
    if weights.get("learned_weights"):
        wsum = sum(v for v in weights["learned_weights"].values() if v is not None)
        assert math.isclose(wsum, 1.0, abs_tol=0.02), f"learned_weights sum={wsum}"

    # Every ticker JSON parses strictly with no NaN/Infinity
    tickers_dir = ANALYTICS_DIR / "tickers"
    ticker_files = sorted(tickers_dir.glob("*.json"))
    assert len(ticker_files) >= 48
    for tf in ticker_files:
        raw = tf.read_text(encoding="utf-8")
        data = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"Illegal JSON constant {c} in {tf}")))
        _assert_no_nan_inf(data, tf.name)
