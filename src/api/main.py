"""FastAPI backend for the Lead-Lag India (NSE/BSE) platform.

Design invariants:
- Opens data/news.db and data/market.db strictly READ-ONLY via sqlite URI `?mode=ro`.
- Reads precomputed event-study analytics from outputs/analytics/ JSON with mtime caching.
- ZERO NaN / Infinity in JSON responses (recursive float sanitization + strict allow_nan=False).
- ZERO fake/placeholder data — returns clean empty/null with status="warming_up" when
  sentiment scores or event-study JSON files are not yet generated.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.schemas import (
    AnalyticsFilesStatus,
    AnalyticsHealth,
    AttentionPoint,
    CarEventCounts,
    CarGroupBreakdown,
    CarPoint,
    ChannelSentiment,
    DailyCarSeries,
    DatabasesHealth,
    DeliveryPoint,
    HealthResponse,
    IntradayCarPoint,
    IntradayCarSeries,
    LatestMarketSnapshot,
    MarketDbCounts,
    MarketDbHealth,
    ModelComparison,
    ModelSentimentAggregate,
    ModelSentimentEntry,
    ModelSummary,
    NewsDbCounts,
    NewsDbHealth,
    NewsItem,
    PriceBarPoint,
    ProofOverviewResponse,
    ProofTotals,
    PublisherEdge,
    SecurityInfo,
    SentimentChannels,
    SentimentModelCount,
    StaleFeedWarning,
    TickerEventStudyResponse,
    TickerListItem,
    TickerNewsResponse,
    TickerNewsSummary,
    TickerOverviewResponse,
    TickerScoreSummary,
    TickersListResponse,
)

# ==============================================================================
# CONFIGURATION & SHARED PATHS
# ==============================================================================

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SHARED_ROOT = Path("/Users/dhruvansh/Documents/Claude/Projects/Lead Lag-2")


def _resolve_path(env_key: str, relative_subpath: str) -> Path:
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return Path(env_val)
    local_candidate = PROJECT_ROOT / relative_subpath
    if local_candidate.exists():
        return local_candidate
    shared_candidate = SHARED_ROOT / relative_subpath
    if shared_candidate.exists():
        return shared_candidate
    return shared_candidate


def get_news_db_path() -> Path:
    return _resolve_path("NEWS_DB_PATH", "data/news.db")


def get_market_db_path() -> Path:
    return _resolve_path("MARKET_DB_PATH", "data/market.db")


def get_analytics_dir() -> Path:
    env_val = os.environ.get("ANALYTICS_DIR", "").strip()
    if env_val:
        return Path(env_val)
    local_dir = PROJECT_ROOT / "outputs" / "analytics"
    if local_dir.exists() and any(local_dir.iterdir()):
        return local_dir
    return SHARED_ROOT / "outputs" / "analytics"


MODEL_PRIORITY = ("finbert", "finbert_india", "loughran_mcdonald")
STALE_FEED_HOURS_THRESHOLD = float(os.environ.get("STALE_FEED_HOURS", "48"))
DEFAULT_HALF_LIFE_DAYS = 7.0
IST = ZoneInfo("Asia/Kolkata")


# ==============================================================================
# STRICT JSON SANITIZATION (ZERO NaN / Infinity)
# ==============================================================================

def clean_float(value: Any, decimals: int | None = 6) -> float | None:
    """Convert numeric values to finite Python float, returning None for NaN/Inf/invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if hasattr(value, "item"):
            value = value.item()
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if decimals is not None:
        f = round(f, decimals)
        if f == -0.0:
            f = 0.0
    return f


def clean_int(value: Any, default: int | None = None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        if hasattr(value, "item"):
            value = value.item()
        f = float(value)
        if not math.isfinite(f):
            return default
        return int(f)
    except (TypeError, ValueError):
        return default


def sanitize_json(obj: Any) -> Any:
    """Recursively remove NaN/Infinity and unwrap numpy-like scalars."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if hasattr(obj, "item") and not isinstance(obj, (bytes, bytearray)):
        try:
            return sanitize_json(obj.item())
        except Exception:
            return None
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


class StrictJSONResponse(JSONResponse):
    """JSONResponse that enforces RFC 8259 strict JSON (no NaN/Infinity)."""

    def render(self, content: Any) -> bytes:
        sanitized = sanitize_json(content)
        return json.dumps(
            sanitized,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")


# ==============================================================================
# DATETIME & READ-ONLY SQLITE HELPERS
# ==============================================================================

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = str(ts).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            try:
                dt = datetime.strptime(s[:10], "%Y-%m-%d")
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_iso(ts: str | None) -> str | None:
    dt = parse_utc(ts)
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def bar_ist_date(bar_time_utc: str | None, fallback_session_date: str | None = None) -> str:
    """Convert a 1d bar_time_utc to its true IST trading session date (YYYY-MM-DD).

    Handles market.db's UTC-shifted 1d timestamps (18:30:00Z = 00:00:00 IST next day)
    idempotently without modifying the read-only database.
    """
    dt = parse_utc(bar_time_utc)
    if dt is not None:
        return dt.astimezone(IST).date().isoformat()
    return str(fallback_session_date or "")


def _sqlite_ro_uri(path: Path) -> str:
    resolved = path.expanduser().resolve()
    return f"file:{quote(str(resolved), safe='/')}?mode=ro"


@contextmanager
def open_ro_db(path: Path) -> Iterator[sqlite3.Connection]:
    """Open a SQLite database strictly in read-only mode (`?mode=ro`)."""
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}")
    conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


# ==============================================================================
# MTIME-CACHED ANALYTICS JSON LOADER
# ==============================================================================

_JSON_CACHE: dict[Path, tuple[int, Any]] = {}


def load_analytics_json(rel_path: str) -> Any | None:
    """Load and sanitize an analytics JSON file, caching by mtime_ns."""
    path = get_analytics_dir() / rel_path
    if not path.is_file():
        return None
    try:
        mtime_ns = path.stat().st_mtime_ns
        cached = _JSON_CACHE.get(path)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        raw = path.read_text(encoding="utf-8")
        # Tolerate NaN/Infinity tokens inside upstream JSON files and sanitize them to null.
        data = json.loads(raw)
        clean = sanitize_json(data)
        _JSON_CACHE[path] = (mtime_ns, clean)
        return clean
    except Exception:
        return None


def _normalize_car_points(raw_points: Any, key_name: str = "day") -> list[dict[str, Any]]:
    if not isinstance(raw_points, list):
        return []
    out: list[dict[str, Any]] = []
    for pt in raw_points:
        if not isinstance(pt, dict):
            continue
        idx = clean_int(pt.get(key_name))
        if idx is None:
            idx = clean_int(pt.get("t")) or clean_int(pt.get("offset")) or clean_int(pt.get("rel_day")) or clean_int(pt.get("rel_hour"))
        if idx is None:
            continue
        mean = clean_float(pt.get("mean"))
        se = clean_float(pt.get("se")) if pt.get("se") is not None else clean_float(pt.get("std_err"))
        ci_low = clean_float(pt.get("ci_low")) if pt.get("ci_low") is not None else clean_float(pt.get("ci95_low"))
        ci_high = clean_float(pt.get("ci_high")) if pt.get("ci_high") is not None else clean_float(pt.get("ci95_high"))
        if ci_low is None and mean is not None and se is not None:
            ci_low = clean_float(mean - 1.96 * se)
        if ci_high is None and mean is not None and se is not None:
            ci_high = clean_float(mean + 1.96 * se)
        out.append({
            key_name: idx,
            "mean": mean,
            "se": se,
            "ci_low": ci_low,
            "ci_high": ci_high,
            "n": clean_int(pt.get("n"), 0) or 0,
        })
    out.sort(key=lambda r: r[key_name])
    return out


def _normalize_daily_car(raw: Any, precision: str = "all") -> DailyCarSeries | None:
    if not isinstance(raw, dict):
        return None
    pos = _normalize_car_points(raw.get("positive"), "day")
    neg = _normalize_car_points(raw.get("negative"), "day")
    neu = _normalize_car_points(raw.get("neutral"), "day")
    if not pos and not neg and not neu:
        return None
    window = raw.get("window_days")
    if isinstance(window, list) and window:
        window_days = [int(x) for x in window if clean_int(x) is not None]
    else:
        seen = {p["day"] for p in pos + neg + neu}
        window_days = sorted(seen) if seen else list(range(-5, 6))
    counts_raw = raw.get("event_counts") if isinstance(raw.get("event_counts"), dict) else {}
    pos_n = clean_int(counts_raw.get("positive"), max((p["n"] for p in pos), default=0)) or 0
    neg_n = clean_int(counts_raw.get("negative"), max((p["n"] for p in neg), default=0)) or 0
    neu_n = clean_int(counts_raw.get("neutral"), max((p["n"] for p in neu), default=0)) or 0
    total_n = clean_int(counts_raw.get("total"), pos_n + neg_n + neu_n) or (pos_n + neg_n + neu_n)
    return DailyCarSeries(
        precision=str(raw.get("precision") or precision),
        window_days=window_days,
        positive=[CarPoint(**p) for p in pos],
        negative=[CarPoint(**p) for p in neg],
        neutral=[CarPoint(**p) for p in neu],
        event_counts=CarEventCounts(positive=pos_n, negative=neg_n, neutral=neu_n, total=total_n),
    )


def _normalize_intraday_car(raw: Any) -> IntradayCarSeries | None:
    if not isinstance(raw, dict):
        return None
    pos = _normalize_car_points(raw.get("positive"), "hour")
    neg = _normalize_car_points(raw.get("negative"), "hour")
    neu = _normalize_car_points(raw.get("neutral"), "hour")
    if not pos and not neg and not neu:
        return None
    window = raw.get("window_hours")
    if isinstance(window, list) and window:
        window_hours = [int(x) for x in window if clean_int(x) is not None]
    else:
        seen = {p["hour"] for p in pos + neg + neu}
        window_hours = sorted(seen) if seen else list(range(-6, 13))
    counts_raw = raw.get("event_counts") if isinstance(raw.get("event_counts"), dict) else {}
    pos_n = clean_int(counts_raw.get("positive"), max((p["n"] for p in pos), default=0)) or 0
    neg_n = clean_int(counts_raw.get("negative"), max((p["n"] for p in neg), default=0)) or 0
    neu_n = clean_int(counts_raw.get("neutral"), max((p["n"] for p in neu), default=0)) or 0
    total_n = clean_int(counts_raw.get("total"), pos_n + neg_n + neu_n) or (pos_n + neg_n + neu_n)
    return IntradayCarSeries(
        window_hours=window_hours,
        positive=[IntradayCarPoint(**p) for p in pos],
        negative=[IntradayCarPoint(**p) for p in neg],
        neutral=[IntradayCarPoint(**p) for p in neu],
        event_counts=CarEventCounts(positive=pos_n, negative=neg_n, neutral=neu_n, total=total_n),
        note=raw.get("note"),
    )


def _normalize_ticker_score(
    raw: dict[str, Any],
    ticker_fallback: str | None = None,
    meta_map: dict[str, dict[str, Any]] | None = None,
) -> TickerScoreSummary | None:
    ticker = str(raw.get("ticker") or ticker_fallback or "").strip()
    if not ticker:
        return None
    meta = (meta_map or {}).get(ticker, {})
    return TickerScoreSummary(
        ticker=ticker,
        company_name=raw.get("company_name") or meta.get("company_name"),
        sector=raw.get("sector") or meta.get("sector"),
        tier=clean_int(raw.get("tier"), clean_int(meta.get("tier"))),
        classification=raw.get("classification") or raw.get("news_classification"),
        score=clean_float(raw.get("score") if raw.get("score") is not None else raw.get("news_following_score"), 4),
        car_pre_m5_0=clean_float(raw.get("car_pre_m5_0") if raw.get("car_pre_m5_0") is not None else raw.get("car_pre"), 6),
        car_post_0_p5=clean_float(raw.get("car_post_0_p5") if raw.get("car_post_0_p5") is not None else raw.get("car_post"), 6),
        t_stat=clean_float(raw.get("t_stat"), 4),
        p_value=clean_float(raw.get("p_value"), 6),
        n_events=clean_int(raw.get("n_events")),
        latest_close=clean_float(raw.get("latest_close") if raw.get("latest_close") is not None else meta.get("latest_close"), 2),
    )


def _extract_ticker_scores_map(
    proof_json: dict[str, Any] | None,
    meta_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, TickerScoreSummary]:
    scores: dict[str, TickerScoreSummary] = {}
    if not isinstance(proof_json, dict):
        return scores
    raw_map = proof_json.get("ticker_scores")
    if isinstance(raw_map, dict):
        for tk, val in raw_map.items():
            if isinstance(val, dict):
                item = _normalize_ticker_score(val, ticker_fallback=tk, meta_map=meta_map)
                if item:
                    scores[item.ticker] = item
    elif isinstance(raw_map, list):
        for val in raw_map:
            if isinstance(val, dict):
                item = _normalize_ticker_score(val, meta_map=meta_map)
                if item:
                    scores[item.ticker] = item
    for key in ("top_news_followers", "top_priced_in"):
        arr = proof_json.get(key)
        if isinstance(arr, list):
            for val in arr:
                if isinstance(val, dict):
                    item = _normalize_ticker_score(val, meta_map=meta_map)
                    if item and item.ticker not in scores:
                        scores[item.ticker] = item
    return scores


def _normalize_model_summary(raw: Any) -> ModelSummary | None:
    if not isinstance(raw, dict):
        return None
    models_raw = raw.get("models")
    models: list[ModelComparison] = []
    if isinstance(models_raw, list):
        for m in models_raw:
            if not isinstance(m, dict) or not m.get("model_name"):
                continue
            models.append(ModelComparison(
                model_name=str(m["model_name"]),
                model_version=m.get("model_version"),
                n_events=clean_int(m.get("n_events"), 0) or 0,
                spearman_ic=clean_float(m.get("spearman_ic"), 6),
                p_value=clean_float(m.get("p_value"), 6),
                hit_rate=clean_float(m.get("hit_rate"), 6),
                pos_neg_car_spread=clean_float(
                    m.get("pos_neg_car_spread") if m.get("pos_neg_car_spread") is not None else m.get("car_spread"),
                    6,
                ),
                learned_weight=clean_float(m.get("learned_weight"), 6),
                oos_ic=clean_float(m.get("oos_ic"), 6),
                oos_r2=clean_float(m.get("oos_r2"), 6),
            ))
    elif isinstance(models_raw, dict):
        for name, m in models_raw.items():
            if not isinstance(m, dict):
                continue
            models.append(ModelComparison(
                model_name=str(name),
                model_version=m.get("model_version"),
                n_events=clean_int(m.get("n_events"), 0) or 0,
                spearman_ic=clean_float(m.get("spearman_ic"), 6),
                p_value=clean_float(m.get("p_value"), 6),
                hit_rate=clean_float(m.get("hit_rate"), 6),
                pos_neg_car_spread=clean_float(
                    m.get("pos_neg_car_spread") if m.get("pos_neg_car_spread") is not None else m.get("car_spread"),
                    6,
                ),
                learned_weight=clean_float(m.get("learned_weight"), 6),
                oos_ic=clean_float(m.get("oos_ic"), 6),
                oos_r2=clean_float(m.get("oos_r2"), 6),
            ))
    weights_raw = raw.get("learned_weights")
    learned_weights: dict[str, float | None] = {}
    if isinstance(weights_raw, dict):
        learned_weights = {str(k): clean_float(v, 6) for k, v in weights_raw.items()}
    elif models:
        for m in models:
            if m.learned_weight is not None:
                learned_weights[m.model_name] = m.learned_weight
    if not models and not learned_weights and not raw.get("best_model"):
        return None
    return ModelSummary(
        best_model=raw.get("best_model"),
        learned_weights=learned_weights,
        models=models,
    )


def _normalize_publishers(raw: Any) -> list[PublisherEdge]:
    items = raw.get("publishers") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    out: list[PublisherEdge] = []
    for p in items:
        if not isinstance(p, dict):
            continue
        pub_name = str(p.get("publisher_name") or p.get("source_id") or "").strip()
        if not pub_name:
            continue
        out.append(PublisherEdge(
            source_id=p.get("source_id"),
            publisher_name=pub_name,
            trust_tier=p.get("trust_tier"),
            n_events=clean_int(p.get("n_events"), 0) or 0,
            avg_abs_car_post=clean_float(p.get("avg_abs_car_post"), 6),
            pos_neg_spread=clean_float(p.get("pos_neg_spread"), 6),
            hit_rate=clean_float(p.get("hit_rate"), 6),
            avg_lead_minutes=clean_float(p.get("avg_lead_minutes"), 2),
            edge_score=clean_float(p.get("edge_score"), 4),
        ))
    return out


def _normalize_breakdown_map(raw: Any) -> dict[str, CarGroupBreakdown] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    out: dict[str, CarGroupBreakdown] = {}
    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        pos = _normalize_car_points(v.get("positive"), "day")
        neg = _normalize_car_points(v.get("negative"), "day")
        neu = _normalize_car_points(v.get("neutral"), "day")
        counts_raw = v.get("event_counts") if isinstance(v.get("event_counts"), dict) else {}
        pos_n = clean_int(counts_raw.get("positive"), max((p["n"] for p in pos), default=0)) or 0
        neg_n = clean_int(counts_raw.get("negative"), max((p["n"] for p in neg), default=0)) or 0
        neu_n = clean_int(counts_raw.get("neutral"), max((p["n"] for p in neu), default=0)) or 0
        total_n = clean_int(v.get("n_events"), clean_int(counts_raw.get("total"), pos_n + neg_n + neu_n)) or 0
        out[str(k)] = CarGroupBreakdown(
            n_events=total_n,
            car_pre_m5_0=clean_float(v.get("car_pre_m5_0"), 6),
            car_post_0_p5=clean_float(v.get("car_post_0_p5"), 6),
            pos_neg_spread=clean_float(v.get("pos_neg_spread"), 6),
            positive=[CarPoint(**p) for p in pos],
            negative=[CarPoint(**p) for p in neg],
            neutral=[CarPoint(**p) for p in neu],
            event_counts=CarEventCounts(positive=pos_n, negative=neg_n, neutral=neu_n, total=total_n),
        )
    return out or None


# ==============================================================================
# MARKET & NEWS QUERY HELPERS
# ==============================================================================

def resolve_security_row(conn: sqlite3.Connection, ticker_input: str) -> sqlite3.Row:
    raw = ticker_input.strip().upper()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty ticker parameter.")
    candidates = [raw]
    if not raw.endswith(".NS") and not raw.endswith(".BO") and not raw.startswith("^"):
        candidates.append(f"{raw}.NS")
    placeholders = ",".join("?" for _ in candidates)
    row = conn.execute(
        f"""
        SELECT isin, primary_ticker, exchange, nse_symbol, bse_scrip_code,
               company_name, sector, industry, benchmark_ticker, wiki_title, tier, is_active
        FROM securities
        WHERE UPPER(primary_ticker) IN ({placeholders})
           OR UPPER(COALESCE(nse_symbol, '')) IN ({placeholders})
           OR UPPER(COALESCE(bse_scrip_code, '')) = ?
        LIMIT 1
        """,
        (*candidates, *candidates, raw),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Security '{ticker_input}' not found in market.db")
    return row


def compute_attention_zscores(rows: list[sqlite3.Row], window: int = 30) -> list[AttentionPoint]:
    """Compute causal rolling z-score (strictly trailing window, zero lookahead) for Wikipedia views."""
    values: list[float] = []
    dates: list[str] = []
    for r in rows:
        v = clean_float(r["value"], 2)
        if v is None:
            continue
        dates.append(str(r["metric_date"]))
        values.append(v)

    out: list[AttentionPoint] = []
    for i, (dt_str, val) in enumerate(zip(dates, values)):
        start = max(0, i - window)
        hist = values[start:i]
        zscore: float | None = None
        if len(hist) >= 7:
            mean = sum(hist) / len(hist)
            var = sum((x - mean) ** 2 for x in hist) / len(hist)
            std = math.sqrt(var)
            if std > 1e-9:
                zscore = clean_float((val - mean) / std, 3)
        out.append(AttentionPoint(date=dt_str, value=val, zscore=zscore))
    return out


def compute_channel_sentiment(
    news_conn: sqlite3.Connection,
    ticker: str,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
) -> SentimentChannels:
    """Compute exponential time-decay, coverage-weighted, channel-split sentiment from news_sentiment."""
    rows = news_conn.execute(
        """
        SELECT ne.event_id,
               ne.published_at_utc,
               ne.coverage_count,
               s.trust_tier,
               ns.model_name,
               ns.score
        FROM news_event_tickers net
        JOIN news_events ne ON ne.event_id = net.event_id
        JOIN sources s ON s.source_id = ne.source_id
        JOIN news_sentiment ns ON ns.event_id = ne.event_id
        WHERE net.ticker = ?
          AND net.is_relevant = 1
          AND ne.is_duplicate = 0
        ORDER BY ne.published_at_utc DESC
        LIMIT 3000
        """,
        (ticker,),
    ).fetchall()

    if not rows:
        return SentimentChannels(status="warming_up", half_life_days=half_life_days)

    # Group by event so we pick one canonical model score per event for channel rollups
    # while reporting EVERY model independently under `by_model`.
    now_dt = datetime.now(timezone.utc)
    decay_lambda = math.log(2.0) / max(half_life_days, 0.1)

    model_wsum: dict[str, float] = defaultdict(float)
    model_w: dict[str, float] = defaultdict(float)
    model_n: dict[str, int] = defaultdict(int)

    by_event: dict[str, dict[str, Any]] = {}
    for r in rows:
        score = clean_float(r["score"])
        if score is None:
            continue
        pub_dt = parse_utc(r["published_at_utc"])
        age_days = max(0.0, (now_dt - pub_dt).total_seconds() / 86400.0) if pub_dt else 365.0
        coverage = max(1, clean_int(r["coverage_count"], 1) or 1)
        buzz_w = 1.0 + math.log1p(coverage - 1)
        w = math.exp(-decay_lambda * age_days) * buzz_w

        mname = str(r["model_name"])
        model_wsum[mname] += w * score
        model_w[mname] += w
        model_n[mname] += 1

        ev = by_event.get(r["event_id"])
        if ev is None:
            by_event[r["event_id"]] = {
                "trust_tier": str(r["trust_tier"] or "B"),
                "published_at_utc": format_utc_iso(r["published_at_utc"]),
                "w": w,
                "scores": {mname: score},
            }
        else:
            ev["scores"][mname] = score

    def _pick_event_score(scores: dict[str, float]) -> float | None:
        for pref in MODEL_PRIORITY:
            if pref in scores:
                return scores[pref]
        if scores:
            return next(iter(scores.values()))
        return None

    tiers: dict[str, dict[str, Any]] = {
        "A": {"wsum": 0.0, "w": 0.0, "n": 0, "latest": None},
        "B": {"wsum": 0.0, "w": 0.0, "n": 0, "latest": None},
        "C": {"wsum": 0.0, "w": 0.0, "n": 0, "latest": None},
    }
    for ev in by_event.values():
        tier = ev["trust_tier"]
        if tier not in tiers:
            continue
        sc = _pick_event_score(ev["scores"])
        if sc is None:
            continue
        bucket = tiers[tier]
        bucket["wsum"] += ev["w"] * sc
        bucket["w"] += ev["w"]
        bucket["n"] += 1
        pub_iso = ev["published_at_utc"]
        if pub_iso and (bucket["latest"] is None or pub_iso > bucket["latest"]):
            bucket["latest"] = pub_iso

    def _make_channel(key: str) -> ChannelSentiment:
        b = tiers[key]
        score = clean_float(b["wsum"] / b["w"], 4) if b["w"] > 1e-12 else None
        return ChannelSentiment(
            score=score,
            n_events=b["n"],
            effective_weight=clean_float(b["w"], 4) or 0.0,
            latest_event_utc=b["latest"],
        )

    by_model = {
        mname: ModelSentimentAggregate(
            score=clean_float(model_wsum[mname] / model_w[mname], 4) if model_w[mname] > 1e-12 else None,
            n=model_n[mname],
        )
        for mname in sorted(model_n.keys())
    }

    return SentimentChannels(
        status="ready",
        half_life_days=half_life_days,
        filing_tier_a=_make_channel("A"),
        media_tier_b=_make_channel("B"),
        social_tier_c=_make_channel("C"),
        by_model=by_model,
    )


def load_nifty50_meta_map(market_conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = market_conn.execute(
        """
        WITH ranked_1d AS (
            SELECT ticker, close, adj_close, session_date,
                   ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY bar_time_utc DESC) AS rn
            FROM price_bars
            WHERE timeframe = '1d'
        )
        SELECT s.primary_ticker, s.company_name, s.sector, s.tier, r.close AS latest_close
        FROM securities s
        LEFT JOIN ranked_1d r ON r.ticker = s.primary_ticker AND r.rn = 1
        WHERE s.tier > 0
        """
    ).fetchall()
    return {
        str(r["primary_ticker"]): {
            "company_name": r["company_name"],
            "sector": r["sector"],
            "tier": clean_int(r["tier"]),
            "latest_close": clean_float(r["latest_close"], 2),
        }
        for r in rows
    }


# ==============================================================================
# FASTAPI APPLICATION
# ==============================================================================

app = FastAPI(
    title="Lead-Lag India (NSE/BSE) API",
    description=(
        "Read-only FastAPI backend serving verified NSE/BSE news events, "
        "multi-model sentiment scores, market OHLCV/delivery/attention data, "
        "and zero-lookahead Event Study analytics."
    ),
    version="1.0.0",
    default_response_class=StrictJSONResponse,
    docs_url="/docs",
    redoc_url="/redoc",
)

cors_origins_env = os.environ.get("CORS_ORIGINS", "").strip()
allow_origins = (
    [o.strip() for o in cors_origins_env.split(",") if o.strip()]
    if cors_origins_env
    else [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
)


# ==============================================================================
# 1. GET /api/health
# ==============================================================================

@app.get("/api/health", response_model=HealthResponse, tags=["system"])
def get_health() -> HealthResponse:
    now_dt = datetime.now(timezone.utc)
    warnings: list[str] = []
    stale_feeds: list[StaleFeedWarning] = []
    last_fetch_utc: str | None = None

    news_path = get_news_db_path()
    news_health = NewsDbHealth(ok=False, path=str(news_path))
    try:
        with open_ro_db(news_path) as conn:
            sources_cnt = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
            events_cnt = conn.execute("SELECT COUNT(*) FROM news_events").fetchone()[0]
            exact_cnt = conn.execute(
                "SELECT COUNT(*) FROM news_events WHERE timestamp_precision = 'exact'"
            ).fetchone()[0]
            date_only_cnt = conn.execute(
                "SELECT COUNT(*) FROM news_events WHERE timestamp_precision = 'date_only'"
            ).fetchone()[0]
            links_cnt = conn.execute("SELECT COUNT(*) FROM news_event_tickers").fetchone()[0]
            sent_cnt = conn.execute("SELECT COUNT(*) FROM news_sentiment").fetchone()[0]
            runs_cnt = conn.execute("SELECT COUNT(*) FROM ingestion_runs").fetchone()[0]
            dlq_cnt = conn.execute("SELECT COUNT(*) FROM ingestion_dlq").fetchone()[0]

            model_rows = conn.execute(
                """
                SELECT model_name, model_version, COUNT(*) AS cnt
                FROM news_sentiment
                GROUP BY model_name, model_version
                ORDER BY model_name, model_version
                """
            ).fetchall()
            sentiment_models = [
                SentimentModelCount(
                    model_name=str(r["model_name"]),
                    model_version=str(r["model_version"]),
                    count=int(r["cnt"]),
                )
                for r in model_rows
            ]

            max_fetch_row = conn.execute(
                "SELECT MAX(last_fetch_utc) AS mf FROM sources"
            ).fetchone()
            last_fetch_utc = format_utc_iso(max_fetch_row["mf"]) if max_fetch_row else None

            src_rows = conn.execute(
                """
                SELECT source_id, source_name, trust_tier, source_type, is_active,
                       last_fetch_utc, last_status, total_ingested, total_errors
                FROM sources
                WHERE is_active = 1
                ORDER BY trust_tier, source_id
                """
            ).fetchall()
            for s in src_rows:
                lf_iso = format_utc_iso(s["last_fetch_utc"])
                lf_dt = parse_utc(s["last_fetch_utc"])
                hours_since = (
                    clean_float((now_dt - lf_dt).total_seconds() / 3600.0, 2)
                    if lf_dt is not None
                    else None
                )
                reason: str | None = None
                status = (s["last_status"] or "").lower()
                is_static = s["trust_tier"] == "D" or s["source_type"] == "historical_dataset"
                if status == "error":
                    reason = "last_fetch_error"
                elif lf_dt is None:
                    reason = "never_fetched"
                elif not is_static and hours_since is not None and hours_since > STALE_FEED_HOURS_THRESHOLD:
                    reason = f"stale_over_{int(STALE_FEED_HOURS_THRESHOLD)}h"
                if reason:
                    stale_feeds.append(
                        StaleFeedWarning(
                            source_id=str(s["source_id"]),
                            source_name=str(s["source_name"]),
                            trust_tier=str(s["trust_tier"]),
                            source_type=s["source_type"],
                            last_status=s["last_status"],
                            last_fetch_utc=lf_iso,
                            hours_since_fetch=hours_since,
                            total_ingested=clean_int(s["total_ingested"], 0) or 0,
                            total_errors=clean_int(s["total_errors"], 0) or 0,
                            reason=reason,
                        )
                    )

            if sent_cnt == 0:
                warnings.append("news_sentiment is empty — sentiment scoring job has not yet populated rows.")

            news_health = NewsDbHealth(
                ok=True,
                path=str(news_path),
                counts=NewsDbCounts(
                    sources=int(sources_cnt),
                    news_events=int(events_cnt),
                    news_events_exact=int(exact_cnt),
                    news_events_date_only=int(date_only_cnt),
                    news_event_tickers=int(links_cnt),
                    news_sentiment=int(sent_cnt),
                    ingestion_runs=int(runs_cnt),
                    ingestion_dlq=int(dlq_cnt),
                ),
                sentiment_models=sentiment_models,
            )
    except Exception as exc:
        news_health.error = str(exc)
        warnings.append(f"news_db error: {exc}")

    market_path = get_market_db_path()
    market_health = MarketDbHealth(ok=False, path=str(market_path))
    try:
        with open_ro_db(market_path) as conn:
            sec_cnt = conn.execute("SELECT COUNT(*) FROM securities").fetchone()[0]
            nifty_cnt = conn.execute("SELECT COUNT(*) FROM securities WHERE tier > 0 AND is_active = 1").fetchone()[0]
            bars_1d = conn.execute("SELECT COUNT(*) FROM price_bars WHERE timeframe = '1d'").fetchone()[0]
            bars_1h = conn.execute("SELECT COUNT(*) FROM price_bars WHERE timeframe = '1h'").fetchone()[0]
            deliv_cnt = conn.execute(
                "SELECT COUNT(*) FROM price_bars WHERE delivery_pct IS NOT NULL"
            ).fetchone()[0]
            att_cnt = conn.execute("SELECT COUNT(*) FROM attention_metrics").fetchone()[0]
            market_health = MarketDbHealth(
                ok=True,
                path=str(market_path),
                counts=MarketDbCounts(
                    securities=int(sec_cnt),
                    securities_nifty50=int(nifty_cnt),
                    price_bars_1d=int(bars_1d),
                    price_bars_1h=int(bars_1h),
                    delivery_pct_rows=int(deliv_cnt),
                    attention_metrics=int(att_cnt),
                ),
            )
    except Exception as exc:
        market_health.error = str(exc)
        warnings.append(f"market_db error: {exc}")

    analytics_dir = get_analytics_dir()
    proof_exists = (analytics_dir / "proof_overview.json").is_file()
    weights_exists = (analytics_dir / "model_weights.json").is_file()
    pubs_exists = (analytics_dir / "publishers.json").is_file()
    tickers_dir = analytics_dir / "tickers"
    ticker_files = len(list(tickers_dir.glob("*.json"))) if tickers_dir.is_dir() else 0
    if not proof_exists:
        warnings.append("outputs/analytics/proof_overview.json not generated yet — proof endpoints return warming_up.")

    analytics_health = AnalyticsHealth(
        dir=str(analytics_dir),
        ready=proof_exists,
        files=AnalyticsFilesStatus(
            proof_overview=proof_exists,
            model_weights=weights_exists,
            publishers=pubs_exists,
        ),
        ticker_files_count=ticker_files,
    )

    overall_status = "ok" if (news_health.ok and market_health.ok) else "degraded"
    return HealthResponse(
        status=overall_status,
        generated_at_utc=utc_now_iso(),
        databases=DatabasesHealth(news_db=news_health, market_db=market_health),
        analytics=analytics_health,
        last_fetch_utc=last_fetch_utc,
        stale_feeds=stale_feeds,
        warnings=warnings,
    )


# ==============================================================================
# 2. GET /api/proof/overview
# ==============================================================================

@app.get("/api/proof/overview", response_model=ProofOverviewResponse, tags=["proof"])
def get_proof_overview(
    precision: str = Query("all", pattern="^(all|exact|date_only)$"),
) -> ProofOverviewResponse:
    # Real SQLite totals
    totals = ProofTotals()
    meta_map: dict[str, dict[str, Any]] = {}

    with open_ro_db(get_news_db_path()) as news_conn:
        row = news_conn.execute(
            """
            SELECT
                COUNT(*) AS events_total,
                SUM(CASE WHEN timestamp_precision = 'exact' THEN 1 ELSE 0 END) AS exact_events,
                SUM(CASE WHEN timestamp_precision = 'date_only' THEN 1 ELSE 0 END) AS date_only_events
            FROM news_events
            """
        ).fetchone()
        rel_row = news_conn.execute(
            """
            SELECT COUNT(DISTINCT ne.event_id) AS rel_events
            FROM news_events ne
            JOIN news_event_tickers net ON net.event_id = ne.event_id
            WHERE net.is_relevant = 1 AND ne.is_duplicate = 0
            """
        ).fetchone()
        filing_row = news_conn.execute(
            """
            SELECT COUNT(*) AS filings
            FROM news_events ne
            JOIN sources s ON s.source_id = ne.source_id
            WHERE s.trust_tier = 'A' AND ne.is_duplicate = 0
            """
        ).fetchone()
        src_active = news_conn.execute("SELECT COUNT(*) FROM sources WHERE is_active = 1").fetchone()[0]
        sent_cnt = news_conn.execute("SELECT COUNT(*) FROM news_sentiment").fetchone()[0]

        totals.events_total = clean_int(row["events_total"], 0) or 0
        totals.exact_events = clean_int(row["exact_events"], 0) or 0
        totals.date_only_events = clean_int(row["date_only_events"], 0) or 0
        totals.relevant_events = clean_int(rel_row["rel_events"], 0) or 0
        totals.official_filings = clean_int(filing_row["filings"], 0) or 0
        totals.sources_active = int(src_active)
        totals.sentiment_scored_count = int(sent_cnt)

    with open_ro_db(get_market_db_path()) as market_conn:
        sec_cnt = market_conn.execute(
            "SELECT COUNT(*) FROM securities WHERE tier > 0 AND is_active = 1"
        ).fetchone()[0]
        range_row = market_conn.execute(
            "SELECT MIN(bar_time_utc) AS min_t, MAX(bar_time_utc) AS max_t, MIN(session_date) AS min_d, MAX(session_date) AS max_d FROM price_bars WHERE timeframe = '1d'"
        ).fetchone()
        totals.securities_count = int(sec_cnt)
        min_d = bar_ist_date(range_row["min_t"], range_row["min_d"]) if range_row and (range_row["min_t"] or range_row["min_d"]) else None
        max_d = bar_ist_date(range_row["max_t"], range_row["max_d"]) if range_row and (range_row["max_t"] or range_row["max_d"]) else None
        totals.ohlcv_start_date = min_d
        totals.ohlcv_end_date = max_d
        if min_d and max_d:
            d0 = parse_utc(min_d)
            d1 = parse_utc(max_d)
            if d0 and d1:
                totals.years_ohlcv = clean_float((d1 - d0).days / 365.25, 1)
        meta_map = load_nifty50_meta_map(market_conn)

    # Load precomputed analytics JSON if present
    proof_json = load_analytics_json("proof_overview.json")
    model_json = load_analytics_json("model_weights.json")
    pubs_json = load_analytics_json("publishers.json")

    model_summary = _normalize_model_summary(model_json)
    publishers = _normalize_publishers(pubs_json)
    if not publishers and isinstance(proof_json, dict):
        publishers = _normalize_publishers(proof_json.get("publishers"))

    if not isinstance(proof_json, dict):
        note = (
            "Event-study analytics are still generating. Live SQLite totals are shown; "
            "CAR curves, news-following rankings, and publisher leaderboard populate automatically "
            "once outputs/analytics/proof_overview.json is ready."
        )
        return ProofOverviewResponse(
            status="warming_up",
            generated_at_utc=None,
            totals=totals,
            aggregate_car=None,
            top_news_followers=[],
            top_priced_in=[],
            publishers=publishers,
            model_summary=model_summary,
            note=note,
        )

    # Select aggregate CAR by requested precision
    agg_raw: Any = None
    agg_by_prec = proof_json.get("aggregate_car_by_precision")
    if isinstance(agg_by_prec, dict):
        agg_raw = agg_by_prec.get(precision) or agg_by_prec.get("all")
    if agg_raw is None:
        agg_raw = proof_json.get("aggregate_car")
    aggregate_car = _normalize_daily_car(agg_raw, precision=precision)

    followers_raw = proof_json.get("top_news_followers")
    top_followers = [
        item
        for r in (followers_raw if isinstance(followers_raw, list) else [])
        if isinstance(r, dict) and (item := _normalize_ticker_score(r, meta_map=meta_map)) is not None
    ]
    priced_in_raw = proof_json.get("top_priced_in")
    top_priced_in = [
        item
        for r in (priced_in_raw if isinstance(priced_in_raw, list) else [])
        if isinstance(r, dict) and (item := _normalize_ticker_score(r, meta_map=meta_map)) is not None
    ]

    if model_summary is None:
        model_summary = _normalize_model_summary(proof_json.get("model_summary"))

    return ProofOverviewResponse(
        status="ready" if aggregate_car is not None else "warming_up",
        generated_at_utc=format_utc_iso(proof_json.get("generated_at_utc")),
        totals=totals,
        aggregate_car=aggregate_car,
        top_news_followers=top_followers,
        top_priced_in=top_priced_in,
        publishers=publishers,
        model_summary=model_summary,
        note=proof_json.get("note"),
    )


# ==============================================================================
# 3. GET /api/tickers
# ==============================================================================

@app.get("/api/tickers", response_model=TickersListResponse, tags=["tickers"])
def list_tickers(
    tier: int | None = Query(None, ge=1, le=2),
    sector: str | None = Query(None),
    q: str | None = Query(None),
) -> TickersListResponse:
    params: list[Any] = []
    where = ["s.tier > 0", "s.is_active = 1"]
    if tier is not None:
        where.append("s.tier = ?")
        params.append(tier)
    if sector:
        where.append("LOWER(COALESCE(s.sector, '')) = LOWER(?)")
        params.append(sector.strip())
    if q:
        like = f"%{q.strip().upper()}%"
        where.append(
            "(UPPER(s.primary_ticker) LIKE ? OR UPPER(COALESCE(s.nse_symbol, '')) LIKE ? OR UPPER(s.company_name) LIKE ?)"
        )
        params.extend([like, like, like])

    sql = f"""
        WITH ranked_1d AS (
            SELECT ticker, close, adj_close, session_date, bar_time_utc,
                   ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY bar_time_utc DESC) AS rn
            FROM price_bars
            WHERE timeframe = '1d'
        ),
        ranked_deliv AS (
            SELECT ticker, delivery_pct, session_date, bar_time_utc,
                   ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY bar_time_utc DESC) AS rn
            FROM price_bars
            WHERE timeframe = '1d' AND delivery_pct IS NOT NULL
        )
        SELECT s.isin, s.primary_ticker, s.nse_symbol, s.bse_scrip_code, s.company_name,
               s.sector, s.industry, s.tier, s.exchange, s.benchmark_ticker,
               r1.close AS latest_close, r1.adj_close AS latest_adj_close,
               r1.session_date AS latest_bar_date, r1.bar_time_utc AS latest_bar_time_utc,
               r2.close AS prev_close, r2.adj_close AS prev_adj_close,
               rd.delivery_pct AS delivery_pct, rd.session_date AS delivery_date, rd.bar_time_utc AS delivery_bar_time_utc
        FROM securities s
        LEFT JOIN ranked_1d r1 ON r1.ticker = s.primary_ticker AND r1.rn = 1
        LEFT JOIN ranked_1d r2 ON r2.ticker = s.primary_ticker AND r2.rn = 2
        LEFT JOIN ranked_deliv rd ON rd.ticker = s.primary_ticker AND rd.rn = 1
        WHERE {' AND '.join(where)}
        ORDER BY s.tier ASC, s.primary_ticker ASC
    """

    with open_ro_db(get_market_db_path()) as market_conn:
        sec_rows = market_conn.execute(sql, params).fetchall()

    news_stats: dict[str, sqlite3.Row] = {}
    with open_ro_db(get_news_db_path()) as news_conn:
        for r in news_conn.execute(
            """
            SELECT net.ticker,
                   COUNT(*) AS news_count,
                   SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 THEN 1 ELSE 0 END) AS news_relevant_count,
                   SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND ne.timestamp_precision = 'exact' THEN 1 ELSE 0 END) AS exact_news_count,
                   SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND s.trust_tier = 'A' THEN 1 ELSE 0 END) AS filing_count,
                   MAX(ne.published_at_utc) AS last_news_utc
            FROM news_event_tickers net
            JOIN news_events ne ON ne.event_id = net.event_id
            JOIN sources s ON s.source_id = ne.source_id
            GROUP BY net.ticker
            """
        ).fetchall():
            news_stats[str(r["ticker"])] = r

    proof_json = load_analytics_json("proof_overview.json")
    scores_map = _extract_ticker_scores_map(proof_json)

    items: list[TickerListItem] = []
    for r in sec_rows:
        tk = str(r["primary_ticker"])
        latest_close = clean_float(r["latest_close"], 2)
        latest_adj = clean_float(r["latest_adj_close"], 2)
        prev_adj = clean_float(r["prev_adj_close"], 4)
        cur_base = latest_adj if latest_adj is not None else latest_close
        prev_base = prev_adj if prev_adj is not None else clean_float(r["prev_close"], 4)
        change_1d_pct: float | None = None
        if cur_base is not None and prev_base is not None and prev_base > 0:
            change_1d_pct = clean_float((cur_base / prev_base - 1.0) * 100.0, 2)

        ns = news_stats.get(tk)
        sc = scores_map.get(tk)
        items.append(
            TickerListItem(
                ticker=tk,
                nse_symbol=r["nse_symbol"],
                bse_scrip_code=r["bse_scrip_code"],
                isin=str(r["isin"]),
                company_name=str(r["company_name"]),
                sector=r["sector"],
                industry=r["industry"],
                tier=int(r["tier"]),
                exchange=str(r["exchange"]),
                benchmark_ticker=r["benchmark_ticker"],
                latest_close=latest_close,
                latest_adj_close=latest_adj,
                latest_bar_date=(
                    bar_ist_date(r["latest_bar_time_utc"], r["latest_bar_date"])
                    if (r["latest_bar_time_utc"] or r["latest_bar_date"])
                    else None
                ),
                change_1d_pct=change_1d_pct,
                delivery_pct=clean_float(r["delivery_pct"], 2),
                delivery_date=(
                    bar_ist_date(r["delivery_bar_time_utc"], r["delivery_date"])
                    if (r["delivery_bar_time_utc"] or r["delivery_date"])
                    else None
                ),
                news_count=clean_int(ns["news_count"], 0) or 0 if ns else 0,
                news_relevant_count=clean_int(ns["news_relevant_count"], 0) or 0 if ns else 0,
                exact_news_count=clean_int(ns["exact_news_count"], 0) or 0 if ns else 0,
                filing_count=clean_int(ns["filing_count"], 0) or 0 if ns else 0,
                last_news_utc=format_utc_iso(ns["last_news_utc"]) if ns else None,
                news_following_score=sc.score if sc else None,
                news_classification=sc.classification if sc else None,
                car_post_0_p5=sc.car_post_0_p5 if sc else None,
                t_stat=sc.t_stat if sc else None,
            )
        )

    return TickersListResponse(count=len(items), items=items)


# ==============================================================================
# 4. GET /api/tickers/{ticker}/overview
# ==============================================================================

@app.get("/api/tickers/{ticker}/overview", response_model=TickerOverviewResponse, tags=["tickers"])
def get_ticker_overview(
    ticker: str,
    days: int = Query(180, ge=10, le=2000),
) -> TickerOverviewResponse:
    with open_ro_db(get_market_db_path()) as market_conn:
        sec = resolve_security_row(market_conn, ticker)
        canonical_ticker = str(sec["primary_ticker"])

        # Fetch daily OHLCV bars (most recent `days` rows, then sort ascending)
        bar_rows = market_conn.execute(
            """
            SELECT bar_time_utc, session_date, open, high, low, close, adj_close, volume, delivery_pct
            FROM price_bars
            WHERE ticker = ? AND timeframe = '1d'
            ORDER BY bar_time_utc DESC
            LIMIT ?
            """,
            (canonical_ticker, days),
        ).fetchall()
        bar_rows = list(reversed(bar_rows))

        price_series = [
            PriceBarPoint(
                date=bar_ist_date(r["bar_time_utc"], r["session_date"]),
                open=clean_float(r["open"], 2),
                high=clean_float(r["high"], 2),
                low=clean_float(r["low"], 2),
                close=clean_float(r["close"], 2),
                adj_close=clean_float(r["adj_close"], 2),
                volume=clean_float(r["volume"], 0),
                delivery_pct=clean_float(r["delivery_pct"], 2),
            )
            for r in bar_rows
        ]

        deliv_rows = market_conn.execute(
            """
            SELECT bar_time_utc, session_date, delivery_pct
            FROM price_bars
            WHERE ticker = ? AND timeframe = '1d' AND delivery_pct IS NOT NULL
            ORDER BY bar_time_utc DESC
            LIMIT ?
            """,
            (canonical_ticker, min(days, 180)),
        ).fetchall()
        deliv_rows = list(reversed(deliv_rows))
        delivery_series = [
            DeliveryPoint(
                date=bar_ist_date(r["bar_time_utc"], r["session_date"]),
                delivery_pct=clean_float(r["delivery_pct"], 2),
            )
            for r in deliv_rows
        ]

        att_rows = market_conn.execute(
            """
            SELECT metric_date, value
            FROM attention_metrics
            WHERE ticker = ? AND (metric_name IN ('wiki_pageviews_daily', 'wiki_views') OR source_id = 'wiki_views')
            ORDER BY metric_date ASC
            """,
            (canonical_ticker,),
        ).fetchall()
        all_attention = compute_attention_zscores(att_rows, window=30)
        attention_series = all_attention[-days:] if len(all_attention) > days else all_attention

    # Latest snapshot
    latest = LatestMarketSnapshot()
    if price_series:
        last_bar = price_series[-1]
        latest.close = last_bar.close
        latest.adj_close = last_bar.adj_close
        latest.bar_date = last_bar.date
        latest.volume = last_bar.volume
        if len(price_series) >= 2:
            prev = price_series[-2]
            cur_base = last_bar.adj_close if last_bar.adj_close is not None else last_bar.close
            prev_base = prev.adj_close if prev.adj_close is not None else prev.close
            if cur_base is not None and prev_base is not None and prev_base > 0:
                latest.change_1d_pct = clean_float((cur_base / prev_base - 1.0) * 100.0, 2)
    if delivery_series:
        latest.delivery_pct = delivery_series[-1].delivery_pct
        latest.delivery_date = delivery_series[-1].date
    if attention_series:
        latest.wiki_views = attention_series[-1].value
        latest.wiki_date = attention_series[-1].date
        latest.wiki_zscore = attention_series[-1].zscore

    # News summary & channel-split decayed sentiment
    with open_ro_db(get_news_db_path()) as news_conn:
        sum_row = news_conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 THEN 1 ELSE 0 END) AS relevant,
                SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND ne.timestamp_precision = 'exact' THEN 1 ELSE 0 END) AS exact_cnt,
                SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND ne.timestamp_precision = 'date_only' THEN 1 ELSE 0 END) AS date_only_cnt,
                SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND s.trust_tier = 'A' THEN 1 ELSE 0 END) AS tier_a,
                SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND s.trust_tier = 'B' THEN 1 ELSE 0 END) AS tier_b,
                SUM(CASE WHEN net.is_relevant = 1 AND ne.is_duplicate = 0 AND s.trust_tier = 'C' THEN 1 ELSE 0 END) AS tier_c,
                MAX(ne.published_at_utc) AS last_event_utc
            FROM news_event_tickers net
            JOIN news_events ne ON ne.event_id = net.event_id
            JOIN sources s ON s.source_id = ne.source_id
            WHERE net.ticker = ?
            """,
            (canonical_ticker,),
        ).fetchone()
        sentiment_channels = compute_channel_sentiment(news_conn, canonical_ticker)

    news_summary = TickerNewsSummary(
        total=clean_int(sum_row["total"], 0) or 0,
        relevant=clean_int(sum_row["relevant"], 0) or 0,
        exact=clean_int(sum_row["exact_cnt"], 0) or 0,
        date_only=clean_int(sum_row["date_only_cnt"], 0) or 0,
        filings_tier_a=clean_int(sum_row["tier_a"], 0) or 0,
        media_tier_b=clean_int(sum_row["tier_b"], 0) or 0,
        social_tier_c=clean_int(sum_row["tier_c"], 0) or 0,
        last_event_utc=format_utc_iso(sum_row["last_event_utc"]),
    )

    # Pull news-following score from ticker analytics JSON or proof_overview.json
    news_following: TickerScoreSummary | None = None
    ticker_json = load_analytics_json(f"tickers/{canonical_ticker}.json")
    if isinstance(ticker_json, dict) and isinstance(ticker_json.get("news_following"), dict):
        news_following = _normalize_ticker_score(ticker_json["news_following"], ticker_fallback=canonical_ticker)
    if news_following is None:
        proof_json = load_analytics_json("proof_overview.json")
        scores_map = _extract_ticker_scores_map(proof_json)
        news_following = scores_map.get(canonical_ticker)

    return TickerOverviewResponse(
        security=SecurityInfo(
            ticker=canonical_ticker,
            nse_symbol=sec["nse_symbol"],
            bse_scrip_code=sec["bse_scrip_code"],
            isin=str(sec["isin"]),
            company_name=str(sec["company_name"]),
            sector=sec["sector"],
            industry=sec["industry"],
            tier=int(sec["tier"]),
            exchange=str(sec["exchange"]),
            benchmark_ticker=sec["benchmark_ticker"],
            wiki_title=sec["wiki_title"],
        ),
        latest=latest,
        price_series=price_series,
        delivery_series=delivery_series,
        attention_series=attention_series,
        sentiment_channels=sentiment_channels,
        news_following=news_following,
        news_summary=news_summary,
    )


# ==============================================================================
# 5. GET /api/tickers/{ticker}/news
# ==============================================================================

@app.get("/api/tickers/{ticker}/news", response_model=TickerNewsResponse, tags=["tickers"])
def get_ticker_news(
    ticker: str,
    relevant_only: bool = Query(True),
    source_tier: str | None = Query(None, pattern="^(A|B|C|D)$"),
    event_type: str | None = Query(None),
    sentiment_label: str | None = Query(None, pattern="^(positive|negative|neutral)$"),
    model_name: str | None = Query(None),
    precision: str | None = Query(None, pattern="^(exact|date_only)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> TickerNewsResponse:
    with open_ro_db(get_market_db_path()) as market_conn:
        sec = resolve_security_row(market_conn, ticker)
        canonical_ticker = str(sec["primary_ticker"])

    with open_ro_db(get_news_db_path()) as news_conn:
        has_sentiment = (
            news_conn.execute("SELECT 1 FROM news_sentiment LIMIT 1").fetchone() is not None
        )
        sentiment_status = "ready" if has_sentiment else "warming_up"

        where = ["net.ticker = ?"]
        params: list[Any] = [canonical_ticker]

        if relevant_only:
            where.append("net.is_relevant = 1")
            where.append("ne.is_duplicate = 0")
        if source_tier:
            where.append("s.trust_tier = ?")
            params.append(source_tier)
        if event_type:
            where.append("net.event_type = ?")
            params.append(event_type.strip())
        if precision:
            where.append("ne.timestamp_precision = ?")
            params.append(precision)
        if sentiment_label:
            if model_name:
                where.append(
                    """
                    EXISTS (
                        SELECT 1 FROM news_sentiment ns
                        WHERE ns.event_id = ne.event_id
                          AND ns.model_name = ?
                          AND LOWER(ns.label) = LOWER(?)
                    )
                    """
                )
                params.extend([model_name.strip(), sentiment_label])
            else:
                where.append(
                    """
                    EXISTS (
                        SELECT 1 FROM news_sentiment ns
                        WHERE ns.event_id = ne.event_id
                          AND LOWER(ns.label) = LOWER(?)
                    )
                    """
                )
                params.append(sentiment_label)

        where_sql = " AND ".join(where)

        total = int(
            news_conn.execute(
                f"""
                SELECT COUNT(*)
                FROM news_event_tickers net
                JOIN news_events ne ON ne.event_id = net.event_id
                JOIN sources s ON s.source_id = ne.source_id
                WHERE {where_sql}
                """,
                params,
            ).fetchone()[0]
        )

        rows = news_conn.execute(
            f"""
            SELECT ne.event_id, ne.source_id, s.source_name, s.source_type, s.trust_tier,
                   ne.publisher_name, ne.title, ne.snippet, ne.canonical_url,
                   ne.published_at_utc, ne.session_date, ne.session_bucket,
                   ne.timestamp_precision, ne.coverage_count, ne.is_duplicate,
                   net.is_relevant, net.relevance_score, net.materiality,
                   net.event_type, net.match_method, net.is_primary
            FROM news_event_tickers net
            JOIN news_events ne ON ne.event_id = net.event_id
            JOIN sources s ON s.source_id = ne.source_id
            WHERE {where_sql}
            ORDER BY ne.published_at_utc DESC, ne.event_id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()

        event_ids = [str(r["event_id"]) for r in rows]
        sent_by_event: dict[str, dict[str, ModelSentimentEntry]] = defaultdict(dict)
        if event_ids and has_sentiment:
            placeholders = ",".join("?" for _ in event_ids)
            sent_rows = news_conn.execute(
                f"""
                SELECT event_id, model_name, model_version, label, score, confidence, scored_at_utc
                FROM news_sentiment
                WHERE event_id IN ({placeholders})
                ORDER BY scored_at_utc DESC
                """,
                event_ids,
            ).fetchall()
            for sr in sent_rows:
                eid = str(sr["event_id"])
                mname = str(sr["model_name"])
                if mname in sent_by_event[eid]:
                    continue  # Keep latest version per model_name
                sent_by_event[eid][mname] = ModelSentimentEntry(
                    model_version=sr["model_version"],
                    label=str(sr["label"]),
                    score=clean_float(sr["score"], 4),
                    confidence=clean_float(sr["confidence"], 4),
                    scored_at_utc=format_utc_iso(sr["scored_at_utc"]),
                )

    items: list[NewsItem] = []
    for r in rows:
        eid = str(r["event_id"])
        smap = dict(sent_by_event.get(eid, {}))
        primary_label: str | None = None
        primary_score: float | None = None
        chosen_model = model_name if (model_name and model_name in smap) else None
        if chosen_model is None:
            for pref in MODEL_PRIORITY:
                if pref in smap:
                    chosen_model = pref
                    break
        if chosen_model is None and smap:
            chosen_model = next(iter(smap.keys()))
        if chosen_model is not None:
            primary_label = smap[chosen_model].label
            primary_score = smap[chosen_model].score

        items.append(
            NewsItem(
                event_id=eid,
                source_id=str(r["source_id"]),
                source_name=r["source_name"],
                source_type=r["source_type"],
                trust_tier=r["trust_tier"],
                publisher_name=str(r["publisher_name"]),
                title=str(r["title"]),
                snippet=r["snippet"],
                canonical_url=str(r["canonical_url"]),
                published_at_utc=format_utc_iso(r["published_at_utc"]),
                session_date=r["session_date"],
                session_bucket=r["session_bucket"],
                timestamp_precision=r["timestamp_precision"],
                coverage_count=clean_int(r["coverage_count"], 1) or 1,
                is_duplicate=bool(r["is_duplicate"]),
                is_relevant=(None if r["is_relevant"] is None else bool(r["is_relevant"])),
                relevance_score=clean_float(r["relevance_score"], 4),
                materiality=clean_float(r["materiality"], 4),
                event_type=r["event_type"],
                match_method=r["match_method"],
                is_primary=bool(r["is_primary"]),
                sentiment=smap,
                primary_sentiment_label=primary_label,
                primary_sentiment_score=primary_score,
            )
        )

    return TickerNewsResponse(
        ticker=canonical_ticker,
        total=total,
        limit=limit,
        offset=offset,
        sentiment_status=sentiment_status,
        items=items,
    )


# ==============================================================================
# 6. GET /api/tickers/{ticker}/event-study
# ==============================================================================

@app.get("/api/tickers/{ticker}/event-study", response_model=TickerEventStudyResponse, tags=["event-study"])
def get_ticker_event_study(
    ticker: str,
    precision: str = Query("exact", pattern="^(exact|date_only|all)$"),
    event_type: str | None = Query(None),
    model_name: str | None = Query(None),
) -> TickerEventStudyResponse:
    with open_ro_db(get_market_db_path()) as market_conn:
        sec = resolve_security_row(market_conn, ticker)
        canonical_ticker = str(sec["primary_ticker"])

    ticker_json = load_analytics_json(f"tickers/{canonical_ticker}.json")
    model_json = load_analytics_json("model_weights.json")
    model_summary = _normalize_model_summary(model_json)

    if not isinstance(ticker_json, dict):
        return TickerEventStudyResponse(
            ticker=canonical_ticker,
            status="warming_up",
            generated_at_utc=None,
            precision=precision,
            news_following=None,
            daily_car=None,
            intraday_car=None,
            by_source_tier=None,
            by_event_type=None,
            model_comparison=model_summary.models if model_summary else [],
            learned_weights=model_summary.learned_weights if model_summary else None,
            best_model=model_summary.best_model if model_summary else None,
        )

    # Optionally check model-specific daily CAR block if event-study-worker emits `by_model`
    daily_raw: Any = None
    if model_name and isinstance(ticker_json.get("by_model"), dict):
        mblock = ticker_json["by_model"].get(model_name)
        if isinstance(mblock, dict):
            daily_raw = (
                mblock.get("daily_car_by_precision", {}).get(precision)
                if isinstance(mblock.get("daily_car_by_precision"), dict)
                else mblock.get("daily_car")
            )

    if daily_raw is None:
        by_prec = ticker_json.get("daily_car_by_precision")
        if isinstance(by_prec, dict):
            daily_raw = by_prec.get(precision) or by_prec.get("all")
        else:
            daily_raw = ticker_json.get("daily_car")

    daily_car = _normalize_daily_car(daily_raw, precision=precision)

    # STRICT NO-LOOKAHEAD GUARD: never expose intraday 1h CAR when precision == "date_only"
    intraday_car: IntradayCarSeries | None = None
    if precision != "date_only":
        intraday_car = _normalize_intraday_car(ticker_json.get("intraday_car"))

    by_source_tier = _normalize_breakdown_map(ticker_json.get("by_source_tier"))
    by_event_type = _normalize_breakdown_map(ticker_json.get("by_event_type"))

    # If caller requests a specific event_type slice, surface it as daily_car too when present
    if event_type and by_event_type and event_type in by_event_type:
        ev_b = by_event_type[event_type]
        daily_car = DailyCarSeries(
            precision=precision,
            window_days=sorted({p.day for p in ev_b.positive + ev_b.negative + ev_b.neutral}) or list(range(-5, 6)),
            positive=ev_b.positive,
            negative=ev_b.negative,
            neutral=ev_b.neutral,
            event_counts=ev_b.event_counts,
        )

    nf_raw = ticker_json.get("news_following")
    news_following = (
        _normalize_ticker_score(nf_raw, ticker_fallback=canonical_ticker)
        if isinstance(nf_raw, dict)
        else None
    )

    if model_summary is None:
        model_summary = _normalize_model_summary(ticker_json.get("model_summary"))

    has_data = daily_car is not None or intraday_car is not None or news_following is not None
    return TickerEventStudyResponse(
        ticker=canonical_ticker,
        status="ready" if has_data else "warming_up",
        generated_at_utc=format_utc_iso(ticker_json.get("generated_at_utc")),
        precision=precision,
        news_following=news_following,
        daily_car=daily_car,
        intraday_car=intraday_car,
        by_source_tier=by_source_tier,
        by_event_type=by_event_type,
        model_comparison=model_summary.models if model_summary else [],
        learned_weights=model_summary.learned_weights if model_summary else None,
        best_model=model_summary.best_model if model_summary else None,
    )
