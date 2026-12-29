"""Unit & database integrity tests for multi-model sentiment scoring & aggregation.

Covers:
- Valid finite scores strictly inside [-1.0, 1.0], confidence in [0.0, 1.0], valid labels.
- Punctuation-safe regex tokenization for Loughran-McDonald lexicon.
- Safe handling of NaN / None / empty / HTML / missing string inputs.
- Idempotent upsert yields ZERO duplicates on re-runs.
- Separate per-model storage (NO hardcoded 0.70/0.30 FinBERT/LM blend).
- Exponential time decay, sublinear buzz weighting, future-event exclusion, and
  separate Tier A/B/C/D channels in aggregation.py.
- Live read-only audit of data/news.db -> news_sentiment.
"""

from __future__ import annotations

import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from src.core.models import NewsBase, NewsEvent, NewsEventTicker, NewsSentiment, Source
from src.core.nlp.aggregation import (
    SentimentObservation,
    aggregate_events,
    buzz_weight,
    exponential_decay_weight,
)
from src.core.nlp.sentiment import (
    FINBERT_INDIA_NAME,
    FINBERT_NAME,
    LM_NAME,
    LM_VERSION,
    VALID_LABELS,
    LoughranMcDonaldScorer,
    SentimentResult,
    build_event_text,
    clean_text,
    tokenize_words,
)
from src.jobs.score_sentiment import _sanitize_result_row, _upsert_rows

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NEWS_DB_PATH = PROJECT_ROOT / "data" / "news.db"
SENTIMENT_SRC_FILES = (
    PROJECT_ROOT / "src" / "core" / "nlp" / "sentiment.py",
    PROJECT_ROOT / "src" / "core" / "nlp" / "aggregation.py",
    PROJECT_ROOT / "src" / "jobs" / "score_sentiment.py",
)


def _open_ro(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ==============================================================================
# 1. PURE UNIT TESTS (TOKENIZATION, LEXICON, SANITIZATION)
# ==============================================================================

def test_tokenize_words_strips_punctuation_digits_and_html():
    raw = "<b>TCS</b>: profit(s) jumped +12.5%! Q3-FY26, Rs.4,500cr -- 'strong'!"
    tokens = tokenize_words(raw)
    assert all(re.fullmatch(r"[a-z]+", t) for t in tokens)
    assert "tcs" in tokens
    assert "profit" in tokens
    assert "strong" in tokens
    assert "12" not in tokens
    assert "b" not in tokens  # HTML tag stripped


@pytest.mark.parametrize("bad_input", [None, "", "   ", float("nan"), float("inf"), float("-inf"), "NaN", "none", "null", "N/A"])
def test_clean_text_and_lm_handle_missing_values_safely(bad_input):
    assert clean_text(bad_input) == ""
    scorer = LoughranMcDonaldScorer()
    res = scorer.score_text(bad_input)
    assert res.label == "neutral"
    assert res.score == 0.0
    assert res.confidence == 0.0
    assert math.isfinite(res.score) and math.isfinite(res.confidence)


def test_build_event_text_deduplicates_title_and_snippet():
    assert build_event_text("Infosys Q3 profit jumps 11%", "Infosys Q3 profit jumps 11%") == "Infosys Q3 profit jumps 11%"
    combined = build_event_text("Infosys Q3 results", "Revenue guidance raised for FY26")
    assert "Infosys Q3 results" in combined
    assert "Revenue guidance raised for FY26" in combined


def test_loughran_mcdonald_polarity_bounds_and_punctuation():
    scorer = LoughranMcDonaldScorer()
    pos = scorer.score_text("Strong profitable gain, excellent growth, boosted profits!")
    neg = scorer.score_text("Severe loss, default, litigation, downgrade, weak decline!")
    neu = scorer.score_text("Board meeting scheduled for Tuesday morning.")

    for res in (pos, neg, neu):
        assert res.model_name == LM_NAME
        assert res.model_version == LM_VERSION
        assert res.label in VALID_LABELS
        assert math.isfinite(res.score) and -1.0 <= res.score <= 1.0
        assert math.isfinite(res.confidence) and 0.0 <= res.confidence <= 1.0

    assert pos.score > 0.0 and pos.label == "positive"
    assert neg.score < 0.0 and neg.label == "negative"
    assert neu.score == 0.0 and neu.label == "neutral"


def test_sanitize_result_row_clamps_nan_inf_and_bad_label():
    now = datetime.now(timezone.utc)
    bad = SentimentResult(
        model_name="test_m",
        model_version="v1",
        score=float("nan"),
        label="weird",
        confidence=float("inf"),
    )
    row = _sanitize_result_row("ev1", bad, now)
    assert row["score"] == 0.0
    assert row["confidence"] == 0.0
    assert row["label"] == "neutral"

    over = SentimentResult(
        model_name="test_m",
        model_version="v1",
        score=5.0,
        label="positive",
        confidence=2.5,
    )
    row_over = _sanitize_result_row("ev2", over, now)
    assert row_over["score"] == 1.0
    assert row_over["confidence"] == 1.0


# ==============================================================================
# 2. IDEMPOTENT UPSERT & NO HARDCODED 0.70/0.30 BLEND
# ==============================================================================

def test_upsert_sentiment_is_idempotent_zero_duplicates(tmp_path):
    db_file = tmp_path / "test_news.db"
    eng = create_engine(f"sqlite:///{db_file}", future=True)
    NewsBase.metadata.create_all(eng)
    sf = sessionmaker(bind=eng, future=True)

    now = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)
    with sf() as s:
        s.add(Source(
            source_id="bse_filings", source_name="BSE", source_type="official_filing",
            trust_tier="A", market_scope="IN", fetch_mode="api",
        ))
        s.add(NewsEvent(
            event_id="ev_abc", source_id="bse_filings", publisher_name="BSE",
            published_at_utc=now, market_code="IN", session_date="2026-12-29",
            session_bucket="intraday", timestamp_precision="exact",
            title="Test filing", canonical_url="https://bseindia.com/test",
            url_hash="h_abc", cluster_id="c_abc",
        ))
        s.commit()

    rows = [
        {
            "event_id": "ev_abc", "model_name": FINBERT_NAME, "model_version": "ProsusAI/finbert",
            "label": "positive", "score": 0.85, "confidence": 0.9, "scored_at_utc": now,
        },
        {
            "event_id": "ev_abc", "model_name": LM_NAME, "model_version": LM_VERSION,
            "label": "neutral", "score": 0.0, "confidence": 0.0, "scored_at_utc": now,
        },
    ]

    w1 = _upsert_rows(sf, rows, is_sqlite=True, rescore=False)
    w2 = _upsert_rows(sf, rows, is_sqlite=True, rescore=False)
    assert w1 == 2
    assert w2 == 0  # ON CONFLICT DO NOTHING

    with sf() as s:
        all_rows = s.execute(select(NewsSentiment)).scalars().all()
        assert len(all_rows) == 2
        keys = {(r.event_id, r.model_name, r.model_version) for r in all_rows}
        assert len(keys) == 2

    eng.dispose()


def test_no_hardcoded_70_30_blend_in_sentiment_sources():
    import inspect
    import src.core.nlp.aggregation as agg_mod
    import src.core.nlp.sentiment as sent_mod
    import src.jobs.score_sentiment as job_mod

    forbidden = re.compile(r"\b0\.70?\s*\*\s*finbert|\b0\.30?\s*\*\s*lm|0\.7\s*\*\s*s_fb|70\s*/\s*30", re.I)
    for mod in (sent_mod, agg_mod, job_mod):
        src_file = inspect.getsourcefile(mod)
        assert src_file is not None
        text = Path(src_file).read_text(encoding="utf-8")
        assert not forbidden.search(text), f"Hardcoded 0.70/0.30 blend detected in {src_file}"
        assert not re.search(r"0\.70?\s*\*\s*\w+\s*\+\s*0\.30?\s*\*", text), (
            f"Hardcoded 0.7/0.3 linear blend detected in {src_file}"
        )


# ==============================================================================
# 3. AGGREGATION (TIME DECAY, BUZZ, NO-FUTURE, CHANNEL SEPARATION)
# ==============================================================================

def test_exponential_decay_and_buzz_weights():
    assert math.isclose(exponential_decay_weight(0.0, 24.0), 1.0, rel_tol=1e-9)
    assert math.isclose(exponential_decay_weight(24.0, 24.0), 0.5, rel_tol=1e-9)
    assert math.isclose(exponential_decay_weight(48.0, 24.0), 0.25, rel_tol=1e-9)
    assert exponential_decay_weight(-1.0, 24.0) == 0.0  # future event weight 0

    assert buzz_weight(1, "log1p") == 1.0
    assert buzz_weight(5, "log1p") > buzz_weight(1, "log1p")
    assert buzz_weight(100, "log1p") < 10.0  # sublinear, never dominates


def test_aggregate_events_decays_separates_channels_and_blocks_future():
    as_of = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    obs = [
        # Tier A recent positive filing
        SentimentObservation("e1", as_of - timedelta(hours=1), 0.9, "positive", "A", coverage_count=1, materiality=1.0),
        # Tier A stale negative filing (10 days old -> heavily decayed)
        SentimentObservation("e2", as_of - timedelta(hours=240), -0.9, "negative", "A", coverage_count=1, materiality=1.0),
        # Tier B media negative
        SentimentObservation("e3", as_of - timedelta(hours=2), -0.6, "negative", "B", coverage_count=3, materiality=0.8),
        # Tier C social positive
        SentimentObservation("e4", as_of - timedelta(hours=1), 0.4, "positive", "C", coverage_count=1, materiality=0.5),
        # FUTURE event — MUST BE EXCLUDED
        SentimentObservation("e_future", as_of + timedelta(hours=1), -1.0, "negative", "A", coverage_count=10, materiality=1.0),
    ]
    agg = aggregate_events(obs, as_of_utc=as_of, half_life_hours=24.0, exclude_future=True)

    # Future event excluded
    assert agg.filing_sentiment.event_count == 2
    assert agg.total_events_used == 4
    # Recent positive dominates stale negative (proves NOT flat mean, which would be 0.0)
    assert agg.filing_sentiment.score is not None and agg.filing_sentiment.score > 0.85
    # Channels strictly separated
    assert agg.media_sentiment.event_count == 1 and agg.media_sentiment.score < 0.0
    assert agg.social_sentiment.event_count == 1 and agg.social_sentiment.score > 0.0
    assert agg.historical_sentiment.event_count == 0 and agg.historical_sentiment.score is None
    # Explicit composite requires caller-supplied weights
    with pytest.raises(ValueError):
        agg.weighted_composite({})


# ==============================================================================
# 4. LIVE READ-ONLY AUDIT OF data/news.db -> news_sentiment
# ==============================================================================

@pytest.mark.skipif(not NEWS_DB_PATH.exists(), reason="Shared data/news.db not available")
def test_live_news_sentiment_integrity():
    conn = _open_ro(NEWS_DB_PATH)
    try:
        total = conn.execute("SELECT COUNT(*) FROM news_sentiment").fetchone()[0]
        assert total > 0, "news_sentiment must be populated"

        # Expected unique relevant non-dup events
        target_cnt = conn.execute(
            """
            SELECT COUNT(DISTINCT e.event_id)
            FROM news_events e
            JOIN news_event_tickers t ON t.event_id = e.event_id
            WHERE e.is_duplicate = 0 AND t.is_relevant = 1
            """
        ).fetchone()[0]

        models = conn.execute(
            """
            SELECT model_name, model_version, COUNT(*) AS cnt,
                   MIN(score) AS min_s, MAX(score) AS max_s,
                   MIN(confidence) AS min_c, MAX(confidence) AS max_c
            FROM news_sentiment
            GROUP BY model_name, model_version
            ORDER BY model_name
            """
        ).fetchall()
        model_names = {r["model_name"] for r in models}
        assert {FINBERT_NAME, LM_NAME}.issubset(model_names), f"Missing core models: {model_names}"
        assert FINBERT_INDIA_NAME in model_names, f"Missing finbert_india: {model_names}"

        for r in models:
            assert r["cnt"] == target_cnt, (
                f"{r['model_name']} scored {r['cnt']} != expected {target_cnt}"
            )
            assert r["min_s"] is not None and r["max_s"] is not None
            assert math.isfinite(r["min_s"]) and math.isfinite(r["max_s"])
            assert -1.0 <= r["min_s"] <= r["max_s"] <= 1.0
            assert r["min_c"] is not None and r["max_c"] is not None
            assert 0.0 <= r["min_c"] <= r["max_c"] <= 1.0

        # Zero duplicate (event_id, model_name, model_version) rows
        dups = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT event_id, model_name, model_version, COUNT(*) AS c
                FROM news_sentiment
                GROUP BY event_id, model_name, model_version
                HAVING c > 1
            )
            """
        ).fetchone()[0]
        assert dups == 0

        # Zero invalid labels
        bad_labels = conn.execute(
            "SELECT COUNT(*) FROM news_sentiment WHERE label NOT IN ('positive', 'negative', 'neutral')"
        ).fetchone()[0]
        assert bad_labels == 0

        # Zero NULL / NaN / non-numeric scores or confidences
        bad_scores = conn.execute(
            """
            SELECT COUNT(*) FROM news_sentiment
            WHERE score IS NULL OR typeof(score) NOT IN ('real', 'integer')
               OR score < -1.0 OR score > 1.0 OR score != score
               OR confidence IS NULL OR typeof(confidence) NOT IN ('real', 'integer')
               OR confidence < 0.0 OR confidence > 1.0 OR confidence != confidence
            """
        ).fetchone()[0]
        assert bad_scores == 0
    finally:
        conn.close()
