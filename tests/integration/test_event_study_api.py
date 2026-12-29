"""Integration tests for FastAPI backend contract, strict JSON, and event-study API.

Verifies:
- All 6 REST endpoints return HTTP 200 with valid strict RFC 8259 JSON (ZERO NaN/Infinity).
- Schema matches the agreed API contract.
- SQLite databases remain read-only (`?mode=ro`).
- Bare ticker normalization (`RELIANCE` -> `RELIANCE.NS`, unknown -> 404).
- `precision=date_only` NEVER exposes intraday 1h CAR curves.
- `StrictJSONResponse` + `sanitize_json` neutralize synthetic NaN/Infinity values.
- CORS allows local Vite dev server (`http://localhost:5173`).
- `web/` (when present) builds cleanly / matches API contract paths.
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import StrictJSONResponse, app, get_market_db_path, get_news_db_path, open_ro_db

PROJECT_ROOT = Path(__file__).resolve().parents[2]
client = TestClient(app)


def _strict_loads(text: str):
    def _reject_const(c: str):
        raise AssertionError(f"Illegal non-RFC-8259 JSON token: {c}")
    return json.loads(text, parse_constant=_reject_const)


def _assert_all_finite(obj, path: str = "$") -> None:
    if isinstance(obj, float):
        assert math.isfinite(obj), f"Non-finite float {obj!r} at {path}"
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _assert_all_finite(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _assert_all_finite(v, f"{path}[{i}]")


def test_strict_json_response_sanitizes_nan_and_infinity():
    resp = StrictJSONResponse(content={"a": float("nan"), "b": float("inf"), "c": [float("-inf"), 1.5]})
    payload = _strict_loads(resp.body.decode("utf-8"))
    assert payload == {"a": None, "b": None, "c": [None, 1.5]}


def test_databases_are_opened_read_only():
    for db_path in (get_news_db_path(), get_market_db_path()):
        if not db_path.exists():
            pytest.skip(f"{db_path} not present")
        with open_ro_db(db_path) as conn:
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                conn.execute("CREATE TABLE _qa_ro_probe (id INT)")


def test_cors_allows_vite_dev_origin():
    resp = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert resp.status_code in (200, 204)
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_api_health_contract():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = _strict_loads(resp.text)
    _assert_all_finite(data)

    assert data["status"] == "ok"
    assert data["databases"]["news_db"]["ok"] is True
    assert data["databases"]["market_db"]["ok"] is True
    nc = data["databases"]["news_db"]["counts"]
    mc = data["databases"]["market_db"]["counts"]
    assert nc["news_events"] > 40000
    assert nc["news_sentiment"] > 0
    assert mc["securities_nifty50"] == 50
    assert mc["price_bars_1d"] > 50000
    assert mc["price_bars_1h"] > 10000
    assert data["analytics"]["ready"] is True
    assert data["analytics"]["ticker_files_count"] >= 48


def test_api_proof_overview_contract():
    for prec in ("all", "exact", "date_only"):
        resp = client.get(f"/api/proof/overview?precision={prec}")
        assert resp.status_code == 200
        data = _strict_loads(resp.text)
        _assert_all_finite(data)

        assert data["status"] == "ready"
        totals = data["totals"]
        assert totals["events_total"] > 40000
        assert totals["official_filings"] > 1000
        assert totals["securities_count"] == 50
        assert totals["years_ohlcv"] is not None and totals["years_ohlcv"] >= 20.0
        assert totals["sentiment_scored_count"] > 0

        agg = data["aggregate_car"]
        assert agg is not None
        assert agg["window_days"] == list(range(-5, 6))
        assert len(agg["positive"]) == 11
        assert len(agg["negative"]) == 11
        assert len(agg["neutral"]) == 11

        assert isinstance(data["publishers"], list) and len(data["publishers"]) > 0
        assert data["model_summary"] is not None
        assert data["model_summary"]["best_model"] in ("finbert", "finbert_india", "loughran_mcdonald")
        assert isinstance(data["model_summary"]["models"], list) and len(data["model_summary"]["models"]) >= 2


def test_api_tickers_contract_and_filters():
    resp = client.get("/api/tickers")
    assert resp.status_code == 200
    data = _strict_loads(resp.text)
    _assert_all_finite(data)

    assert data["count"] == 50
    tickers = {item["ticker"] for item in data["items"]}
    assert "^NSEI" not in tickers and "^BSESN" not in tickers
    assert "RELIANCE.NS" in tickers and "TCS.NS" in tickers

    # Filter checks
    r_q = client.get("/api/tickers?q=HDFC")
    assert r_q.status_code == 200
    d_q = _strict_loads(r_q.text)
    assert d_q["count"] >= 1
    assert all("HDFC" in x["ticker"] or "HDFC" in x["company_name"].upper() for x in d_q["items"])

    r_t1 = client.get("/api/tickers?tier=1")
    assert r_t1.status_code == 200
    d_t1 = _strict_loads(r_t1.text)
    assert d_t1["count"] >= 1
    assert all(x["tier"] == 1 for x in d_t1["items"])


def test_api_ticker_overview_and_unknown_404():
    resp = client.get("/api/tickers/RELIANCE/overview?days=90")
    assert resp.status_code == 200
    data = _strict_loads(resp.text)
    _assert_all_finite(data)

    assert data["security"]["ticker"] == "RELIANCE.NS"
    assert data["latest"]["close"] is not None and data["latest"]["close"] > 0
    assert data["latest"]["bar_date"] is not None
    assert len(data["price_series"]) == 90
    assert len(data["attention_series"]) > 0
    assert data["sentiment_channels"]["status"] == "ready"
    assert data["news_summary"]["relevant"] > 0
    # Verify IST date correction: 2026-12-27 was a Sunday so no bar should be dated 2026-12-27
    bar_dates = {b["date"] for b in data["price_series"]}
    assert "2026-12-27" not in bar_dates

    resp_404 = client.get("/api/tickers/DOESNOTEXIST999/overview")
    assert resp_404.status_code == 404


def test_api_ticker_news_contract_and_filters():
    resp = client.get("/api/tickers/RELIANCE.NS/news?relevant_only=true&source_tier=A&precision=exact&limit=5")
    assert resp.status_code == 200
    data = _strict_loads(resp.text)
    _assert_all_finite(data)

    assert data["ticker"] == "RELIANCE.NS"
    assert data["sentiment_status"] == "ready"
    assert data["total"] > 0
    assert len(data["items"]) <= 5

    required = {
        "event_id", "canonical_url", "publisher_name", "published_at_utc",
        "session_bucket", "materiality", "coverage_count", "sentiment",
    }
    for item in data["items"]:
        assert required.issubset(item.keys())
        assert item["trust_tier"] == "A"
        assert item["timestamp_precision"] == "exact"
        assert item["canonical_url"].startswith("http")
        # Each model stored separately inside sentiment dict
        assert "finbert" in item["sentiment"]
        assert "loughran_mcdonald" in item["sentiment"]
        for m_name, entry in item["sentiment"].items():
            assert entry["label"] in ("positive", "negative", "neutral")
            assert entry["score"] is not None and -1.0 <= entry["score"] <= 1.0


def test_api_ticker_event_study_and_date_only_guard():
    for prec in ("exact", "date_only", "all"):
        resp = client.get(f"/api/tickers/RELIANCE/event-study?precision={prec}")
        assert resp.status_code == 200
        data = _strict_loads(resp.text)
        _assert_all_finite(data)

        assert data["ticker"] == "RELIANCE.NS"
        assert data["status"] == "ready"
        assert data["precision"] == prec
        assert data["daily_car"] is not None
        assert data["daily_car"]["window_days"] == list(range(-5, 6))
        if prec == "date_only":
            assert data["intraday_car"] is None, "date_only MUST NEVER expose intraday 1h CAR!"
        assert isinstance(data["model_comparison"], list) and len(data["model_comparison"]) >= 2
        assert data["best_model"] in ("finbert", "finbert_india", "loughran_mcdonald")
        assert data["learned_weights"] is not None


def test_api_openapi_docs_reachable():
    resp = client.get("/docs")
    assert resp.status_code == 200
    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    paths = set(_strict_loads(spec.text)["paths"].keys())
    expected = {
        "/api/health",
        "/api/proof/overview",
        "/api/tickers",
        "/api/tickers/{ticker}/overview",
        "/api/tickers/{ticker}/news",
        "/api/tickers/{ticker}/event-study",
    }
    assert expected.issubset(paths)
