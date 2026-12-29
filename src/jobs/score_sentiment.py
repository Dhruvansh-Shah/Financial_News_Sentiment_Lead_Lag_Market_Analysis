"""Batch sentiment scoring job for Lead-Lag India (NSE/BSE).

Scores all unique relevant non-duplicate events (``is_relevant=1, is_duplicate=0``)
into ``news.db -> news_sentiment`` using each model SEPARATELY (no hardcoded blends):
  - ``loughran_mcdonald`` (``v2024``)
  - ``finbert``           (``ProsusAI/finbert``)
  - ``finbert_india``     (``Vansh180/FinBERT-India-v1``, skipped gracefully if unavailable)

Execution priority:
  - Phase 1: ALL ``timestamp_precision='exact'`` events (Tier A filings first, newest first)
  - Phase 2: ALL ``timestamp_precision='date_only'`` historical events (newest first)

Writes strictly to ``news_sentiment`` via short idempotent transactions
(``ON CONFLICT DO NOTHING`` by default) so concurrent readers are never blocked
and re-runs create zero duplicates.

Usage:
    python -m src.jobs.score_sentiment \\
        --news-db "/Users/dhruvansh/Documents/Claude/Projects/Lead Lag-2/data/news.db"
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from src.core.config import get_news_database_url
from src.core.models import NewsBase, NewsEvent, NewsSentiment
from src.core.nlp.sentiment import (
    FINBERT_INDIA_NAME,
    FINBERT_NAME,
    LM_NAME,
    SentimentResult,
    build_all_scorers,
    build_event_text,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("score_sentiment")


def _normalize_db_url(news_db: str | None) -> str:
    if not news_db:
        return get_news_database_url()
    val = news_db.strip()
    if "://" in val:
        return val
    return f"sqlite:///{Path(val).expanduser().resolve()}"


def _make_engine(db_url: str):
    is_sqlite = db_url.startswith("sqlite")
    kwargs: dict = {"future": True}
    if is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    eng = create_engine(db_url, **kwargs)
    if is_sqlite:
        @event.listens_for(eng, "connect")
        def _set_pragmas(dbapi_connection, _connection_record):
            cur = dbapi_connection.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute("PRAGMA busy_timeout=30000;")
            cur.close()
    NewsBase.metadata.create_all(eng)
    return eng


def fetch_target_events(
    session: Session,
    precision: str,
    limit: int | None = None,
) -> list[tuple[str, str, str]]:
    """Return list of (event_id, title, combined_text) for is_relevant=1, is_duplicate=0."""
    sql = text(
        """
        SELECT e.event_id,
               e.title,
               e.snippet,
               MIN(CASE s.trust_tier
                       WHEN 'A' THEN 0
                       WHEN 'B' THEN 1
                       WHEN 'C' THEN 2
                       ELSE 3
                   END) AS tier_rank,
               e.published_at_utc
        FROM news_events e
        JOIN news_event_tickers t ON t.event_id = e.event_id
        JOIN sources s ON s.source_id = e.source_id
        WHERE e.is_duplicate = 0
          AND t.is_relevant = 1
          AND e.timestamp_precision = :precision
        GROUP BY e.event_id, e.title, e.snippet, e.published_at_utc
        ORDER BY tier_rank ASC, e.published_at_utc DESC
        """
    )
    rows = session.execute(sql, {"precision": precision}).all()
    if limit is not None and limit > 0:
        rows = rows[:limit]
    return [(r[0], r[1] or "", build_event_text(r[1], r[2])) for r in rows]


def fetch_already_scored(
    session: Session,
    model_name: str,
    model_version: str,
) -> set[str]:
    rows = session.execute(
        select(NewsSentiment.event_id).where(
            NewsSentiment.model_name == model_name,
            NewsSentiment.model_version == model_version,
        )
    ).all()
    return {r[0] for r in rows}


def _upsert_rows(
    session_factory: sessionmaker[Session],
    rows: list[dict],
    *,
    is_sqlite: bool,
    rescore: bool,
) -> int:
    """Write one short transaction strictly to news_sentiment."""
    if not rows:
        return 0
    with session_factory() as session:
        if is_sqlite:
            stmt = sqlite_insert(NewsSentiment).values(rows)
            if rescore:
                stmt = stmt.on_conflict_do_update(
                    index_elements=["event_id", "model_name", "model_version"],
                    set_={
                        "label": stmt.excluded.label,
                        "score": stmt.excluded.score,
                        "confidence": stmt.excluded.confidence,
                        "scored_at_utc": stmt.excluded.scored_at_utc,
                    },
                )
            else:
                stmt = stmt.on_conflict_do_nothing(
                    index_elements=["event_id", "model_name", "model_version"],
                )
            result = session.execute(stmt)
            written = result.rowcount if result.rowcount is not None and result.rowcount >= 0 else len(rows)
        else:
            for r in rows:
                session.merge(NewsSentiment(**r))
            written = len(rows)
        session.commit()
    return written


def _sanitize_result_row(event_id: str, res: SentimentResult, now_utc: datetime) -> dict:
    score = float(res.score)
    if not math.isfinite(score):
        score = 0.0
    score = max(-1.0, min(1.0, score))

    conf = float(res.confidence)
    if not math.isfinite(conf):
        conf = 0.0
    conf = max(0.0, min(1.0, conf))

    label = res.label if res.label in ("positive", "negative", "neutral") else "neutral"
    return {
        "event_id": event_id,
        "model_name": res.model_name,
        "model_version": res.model_version,
        "label": label,
        "score": round(score, 6),
        "confidence": round(conf, 6),
        "scored_at_utc": now_utc,
    }


def score_phase(
    *,
    phase_name: str,
    events: Sequence[tuple[str, str, str]],
    scorers: Sequence,
    session_factory: sessionmaker[Session],
    is_sqlite: bool,
    batch_size: int,
    commit_every: int,
    rescore: bool,
    dry_run: bool,
) -> dict[str, dict]:
    """Score one phase (e.g. 'exact' or 'date_only') across all available models."""
    phase_stats: dict[str, dict] = {}
    if not events:
        logger.info("Phase %s: 0 target events.", phase_name)
        return phase_stats

    chunk_size = max(batch_size, commit_every)
    for scorer in scorers:
        t0 = time.perf_counter()
        if rescore:
            pending = list(events)
            skipped = 0
        else:
            with session_factory() as session:
                already = fetch_already_scored(session, scorer.model_name, scorer.model_version)
            pending = [ev for ev in events if ev[0] not in already]
            skipped = len(events) - len(pending)

        total_pending = len(pending)
        logger.info(
            "[%s] %s (%s): %d pending, %d already scored (device=%s)",
            phase_name,
            scorer.model_name,
            scorer.model_version,
            total_pending,
            skipped,
            getattr(scorer, "device", "cpu"),
        )
        if total_pending == 0:
            phase_stats[scorer.model_name] = {
                "model_version": scorer.model_version,
                "scored": 0,
                "skipped": skipped,
                "elapsed_s": 0.0,
                "labels": {},
            }
            continue

        labels = Counter()
        scored_total = 0
        written_total = 0

        for start in range(0, total_pending, chunk_size):
            chunk = pending[start : start + chunk_size]
            texts = [ev[2] for ev in chunk]
            # Lexicon scorer is CPU-only & instant; transformers use batched length-sorting
            effective_bs = 1024 if scorer.model_name == LM_NAME else batch_size
            results = scorer.score_batch(texts, batch_size=effective_bs)

            now_utc = datetime.now(timezone.utc)
            db_rows = []
            for (event_id, _title, _txt), res in zip(chunk, results):
                labels[res.label] += 1
                db_rows.append(_sanitize_result_row(event_id, res, now_utc))

            if not dry_run:
                written_total += _upsert_rows(
                    session_factory,
                    db_rows,
                    is_sqlite=is_sqlite,
                    rescore=rescore,
                )
            scored_total += len(chunk)
            elapsed = time.perf_counter() - t0
            rate = scored_total / elapsed if elapsed > 0 else 0.0
            eta = (total_pending - scored_total) / rate if rate > 0 else 0.0
            if scored_total == total_pending or scored_total % (chunk_size * 2) == 0 or start == 0:
                logger.info(
                    "[%s] %s: %d/%d (%.1f%%) | %.1f evt/s | ETA %.0fs | pos=%d neg=%d neu=%d",
                    phase_name,
                    scorer.model_name,
                    scored_total,
                    total_pending,
                    100.0 * scored_total / total_pending,
                    rate,
                    eta,
                    labels["positive"],
                    labels["negative"],
                    labels["neutral"],
                )

        elapsed = time.perf_counter() - t0
        phase_stats[scorer.model_name] = {
            "model_version": scorer.model_version,
            "scored": scored_total,
            "written": written_total,
            "skipped": skipped,
            "elapsed_s": round(elapsed, 2),
            "labels": dict(labels),
        }

    return phase_stats


def print_db_summary(session_factory: sessionmaker[Session]) -> None:
    """Print exact counts per model, label distributions, and 5 real samples per model."""
    print("\n" + "=" * 76)
    print("NEWS_SENTIMENT DATABASE SUMMARY")
    print("=" * 76)
    with session_factory() as session:
        model_rows = session.execute(
            text(
                """
                SELECT model_name, model_version, COUNT(*) AS cnt,
                       ROUND(AVG(score), 4) AS avg_score,
                       MIN(score) AS min_score, MAX(score) AS max_score
                FROM news_sentiment
                GROUP BY model_name, model_version
                ORDER BY model_name, model_version
                """
            )
        ).all()
        for m_name, m_ver, cnt, avg_s, min_s, max_s in model_rows:
            print(f"\nModel: {m_name} ({m_ver}) | total={cnt:,} | avg={avg_s} | range=[{min_s}, {max_s}]")
            dist = session.execute(
                text(
                    """
                    SELECT label, COUNT(*) AS c
                    FROM news_sentiment
                    WHERE model_name = :m AND model_version = :v
                    GROUP BY label
                    ORDER BY c DESC
                    """
                ),
                {"m": m_name, "v": m_ver},
            ).all()
            dist_str = ", ".join(f"{lbl}={c:,} ({100.0 * c / cnt:.1f}%)" for lbl, c in dist)
            print(f"  Labels: {dist_str}")

            prec = session.execute(
                text(
                    """
                    SELECT e.timestamp_precision, COUNT(*) AS c
                    FROM news_sentiment ns
                    JOIN news_events e ON e.event_id = ns.event_id
                    WHERE ns.model_name = :m AND ns.model_version = :v
                    GROUP BY e.timestamp_precision
                    ORDER BY e.timestamp_precision DESC
                    """
                ),
                {"m": m_name, "v": m_ver},
            ).all()
            print("  Precision:", ", ".join(f"{p}={c:,}" for p, c in prec))

            # Pick 5 diverse real samples (2 positive, 2 negative, 1 neutral where available)
            samples = session.execute(
                text(
                    """
                    SELECT e.title, ns.label, ns.score, ns.confidence, e.timestamp_precision
                    FROM news_sentiment ns
                    JOIN news_events e ON e.event_id = ns.event_id
                    WHERE ns.model_name = :m AND ns.model_version = :v
                      AND e.timestamp_precision = 'exact'
                    ORDER BY ns.event_id
                    LIMIT 5
                    """
                ),
                {"m": m_name, "v": m_ver},
            ).all()
            if not samples:
                samples = session.execute(
                    text(
                        """
                        SELECT e.title, ns.label, ns.score, ns.confidence, e.timestamp_precision
                        FROM news_sentiment ns
                        JOIN news_events e ON e.event_id = ns.event_id
                        WHERE ns.model_name = :m AND ns.model_version = :v
                        LIMIT 5
                        """
                    ),
                    {"m": m_name, "v": m_ver},
                ).all()
            print("  Samples:")
            for title, lbl, sc, cf, pr in samples:
                short_title = (title or "").replace("\n", " ")[:95]
                print(f"    [{lbl:8s} score={sc:+.4f} conf={cf:.3f} {pr}] {short_title}")
    print("=" * 76 + "\n")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Score news.db events with local financial sentiment models.")
    p.add_argument("--news-db", default=None, help="Path or SQLAlchemy URL for news.db")
    p.add_argument(
        "--models",
        default=f"{LM_NAME},{FINBERT_NAME},{FINBERT_INDIA_NAME}",
        help="Comma-separated model names to run separately",
    )
    p.add_argument("--batch-size", type=int, default=128, help="Transformer inference batch size")
    p.add_argument("--commit-every", type=int, default=512, help="Rows per short SQLite commit transaction")
    p.add_argument("--max-length", type=int, default=256, help="Max token length for transformers")
    p.add_argument("--device", default=None, help="Force device: mps, cuda, or cpu (default: auto)")
    p.add_argument("--exact-only", action="store_true", help="Only score timestamp_precision='exact' events")
    p.add_argument("--date-only-only", action="store_true", help="Only score timestamp_precision='date_only' events")
    p.add_argument("--limit", type=int, default=None, help="Max events per phase (for smoke tests)")
    p.add_argument("--rescore", action="store_true", help="Overwrite existing rows for the same model/version")
    p.add_argument("--dry-run", action="store_true", help="Run inference without writing to news.db")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    t_start = time.perf_counter()

    db_url = _normalize_db_url(args.news_db)
    is_sqlite = db_url.startswith("sqlite")
    logger.info("Connecting to news DB: %s", db_url)
    eng = _make_engine(db_url)
    session_factory = sessionmaker(bind=eng, expire_on_commit=False, future=True)

    model_names = [m.strip() for m in args.models.split(",") if m.strip()]
    scorers = build_all_scorers(model_names, device=args.device, max_length=args.max_length)
    if not scorers:
        logger.error("No sentiment scorers initialized successfully!")
        return 1
    logger.info(
        "Initialized %d scorer(s): %s",
        len(scorers),
        ", ".join(f"{s.model_name}({s.model_version})" for s in scorers),
    )

    try:
        # Phase 1: ALL exact-timestamp events FIRST
        if not args.date_only_only:
            with session_factory() as session:
                exact_events = fetch_target_events(session, precision="exact", limit=args.limit)
            logger.info("=== PHASE 1 (EXACT): %d unique relevant non-dup events ===", len(exact_events))
            t_p1 = time.perf_counter()
            p1_stats = score_phase(
                phase_name="exact",
                events=exact_events,
                scorers=scorers,
                session_factory=session_factory,
                is_sqlite=is_sqlite,
                batch_size=args.batch_size,
                commit_every=args.commit_every,
                rescore=args.rescore,
                dry_run=args.dry_run,
            )
            logger.info(
                "=== PHASE 1 (EXACT) COMPLETE in %.1fs === %s",
                time.perf_counter() - t_p1,
                {k: f"scored={v['scored']} skipped={v['skipped']} t={v['elapsed_s']}s" for k, v in p1_stats.items()},
            )

        # Phase 2: ALL date_only historical events
        if not args.exact_only:
            with session_factory() as session:
                hist_events = fetch_target_events(session, precision="date_only", limit=args.limit)
            logger.info("=== PHASE 2 (DATE_ONLY): %d unique relevant non-dup events ===", len(hist_events))
            t_p2 = time.perf_counter()
            p2_stats = score_phase(
                phase_name="date_only",
                events=hist_events,
                scorers=scorers,
                session_factory=session_factory,
                is_sqlite=is_sqlite,
                batch_size=args.batch_size,
                commit_every=args.commit_every,
                rescore=args.rescore,
                dry_run=args.dry_run,
            )
            logger.info(
                "=== PHASE 2 (DATE_ONLY) COMPLETE in %.1fs === %s",
                time.perf_counter() - t_p2,
                {k: f"scored={v['scored']} skipped={v['skipped']} t={v['elapsed_s']}s" for k, v in p2_stats.items()},
            )
    except KeyboardInterrupt:
        logger.warning("Interrupted by user — previously committed chunks are safely persisted in news.db.")
        return 130
    finally:
        total_elapsed = time.perf_counter() - t_start
        logger.info("Total wall time: %.1fs (%.2f min)", total_elapsed, total_elapsed / 60.0)
        if not args.dry_run:
            print_db_summary(session_factory)
        eng.dispose()

    return 0


if __name__ == "__main__":
    sys.exit(main())
