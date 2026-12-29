"""6-stage Quality Gate & idempotent DB ingestion pipeline."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.dedup import (
    canonicalize_url,
    find_duplicate_cluster,
    make_cluster_id,
    make_event_id,
    normalize_title,
    sha256_hex,
)
from src.core.entity_matcher import EntityMatcher
from src.core.models import (
    AttentionMetric,
    IngestionDLQ,
    IngestionRun,
    NewsEvent,
    NewsEventTicker,
    PriceBar,
    Security,
    Source,
)
from src.core.schemas import RawAttentionPoint, RawNewsItem, RawPriceBar
from src.core.session_aligner import SessionAligner

MAX_FUTURE_SKEW = timedelta(hours=6)


def seed_securities(
    market_session: Session,
    market_code: str,
    securities_cfg: list[dict],
) -> None:
    """Idempotently upsert Security Master rows into market.db."""
    for s in securities_cfg:
        existing = market_session.get(Security, s["isin"])
        if existing is None:
            market_session.add(
                Security(
                    isin=s["isin"],
                    market_code=market_code.upper(),
                    primary_ticker=s["primary_ticker"],
                    exchange=s.get("exchange", "NSE"),
                    nse_symbol=s.get("nse_symbol"),
                    bse_scrip_code=str(s["bse_scrip_code"]) if s.get("bse_scrip_code") else None,
                    company_name=s["company_name"],
                    sector=s.get("sector"),
                    industry=s.get("industry"),
                    benchmark_ticker=s.get("benchmark_ticker"),
                    wiki_title=s.get("wiki_title"),
                    aliases=s.get("aliases", []),
                    exclude_terms=s.get("exclude_terms", []),
                    tier=int(s.get("tier", 1)),
                    is_active=bool(s.get("is_active", True)),
                )
            )
        else:
            existing.primary_ticker = s["primary_ticker"]
            existing.nse_symbol = s.get("nse_symbol")
            existing.company_name = s["company_name"]
            existing.aliases = s.get("aliases", existing.aliases)
            existing.exclude_terms = s.get("exclude_terms", existing.exclude_terms)
            existing.wiki_title = s.get("wiki_title", existing.wiki_title)
            existing.bse_scrip_code = str(s["bse_scrip_code"]) if s.get("bse_scrip_code") else existing.bse_scrip_code
            existing.tier = int(s.get("tier", existing.tier))
    market_session.flush()


def seed_sources(news_session: Session, market_code: str, sources_cfg: list[dict]) -> None:
    """Idempotently upsert Source Registry rows into news.db."""
    for src in sources_cfg:
        existing = news_session.get(Source, src["source_id"])
        if existing is None:
            news_session.add(
                Source(
                    source_id=src["source_id"],
                    source_name=src["source_name"],
                    source_type=src["source_type"],
                    trust_tier=src["trust_tier"],
                    speed_class=src.get("speed_class", "realtime"),
                    market_scope=src.get("market_scope", market_code.upper()),
                    base_reliability=float(src.get("base_reliability", 0.75)),
                    fetch_mode=src["fetch_mode"],
                    requires_key=bool(src.get("requires_key", False)),
                    env_key_name=src.get("env_key_name"),
                    url=src.get("url"),
                    is_active=bool(src.get("is_active", True)),
                    meta=src.get("meta", {}),
                )
            )
        else:
            existing.source_name = src["source_name"]
            existing.source_type = src["source_type"]
            existing.trust_tier = src["trust_tier"]
            existing.base_reliability = float(src.get("base_reliability", existing.base_reliability))
            existing.url = src.get("url", existing.url)
            existing.meta = src.get("meta", existing.meta)
    news_session.flush()


class NewsIngestor:
    """Runs the 6-stage quality gate and persists deduplicated, entity-linked news events."""

    def __init__(
        self,
        session: Session,
        market_code: str,
        aligner: SessionAligner,
        matcher: EntityMatcher,
        keep_unmatched_macro: bool = True,
    ):
        self.session = session
        self.market_code = market_code.upper()
        self.aligner = aligner
        self.matcher = matcher
        self.keep_unmatched_macro = keep_unmatched_macro

        self.seen_url_hashes: set[str] = set()
        self.clusters_by_date: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.sync_from_db()

    def sync_from_db(self) -> None:
        """Reload URL hashes & cluster index from DB (safe after rollback)."""
        self.seen_url_hashes.clear()
        self.clusters_by_date.clear()
        existing_rows = self.session.execute(
            select(
                NewsEvent.url_hash,
                NewsEvent.session_date,
                NewsEvent.cluster_id,
                NewsEvent.title,
                NewsEvent.is_duplicate,
            )
        ).all()
        for uhash, sdate, cid, title, is_dup in existing_rows:
            self.seen_url_hashes.add(uhash)
            if not is_dup:
                self.clusters_by_date[sdate].append((cid, normalize_title(title)))

    def ingest_items(
        self,
        source_id: str,
        items: Iterable[RawNewsItem],
        require_ticker_match: bool = False,
        run_id: str | None = None,
    ) -> dict[str, int]:
        stats = {"fetched": 0, "inserted": 0, "dup": 0, "url_skip": 0, "linked": 0, "dlq": 0}
        now_utc = datetime.now(timezone.utc)
        rid = run_id or str(uuid.uuid4())
        cluster_hits: dict[str, int] = defaultdict(int)

        for item in items:
            stats["fetched"] += 1
            try:
                # Stage 1: Validation & clock-skew guard
                title = (item.title or "").strip()
                if not title or len(title) < 6:
                    raise ValueError("Empty or too-short headline")

                pub = item.published_at_utc
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=timezone.utc)
                else:
                    pub = pub.astimezone(timezone.utc)

                if pub > now_utc + MAX_FUTURE_SKEW:
                    raise ValueError(f"Future timestamp rejected: {pub.isoformat()}")
                if pub.year < 2000:
                    raise ValueError(f"Implausible old timestamp rejected: {pub.isoformat()}")

                # Stage 2: Canonical URL & exact URL dedup
                canon_url = canonicalize_url(item.canonical_url)
                if not canon_url:
                    # Fallback deterministic pseudo-URL only for items missing links
                    canon_url = f"urn:{source_id}:{sha256_hex(f'{pub.isoformat()}:{title}')[:24]}"
                url_hash = sha256_hex(canon_url)
                if url_hash in self.seen_url_hashes:
                    stats["url_skip"] += 1
                    continue

                # Stage 3: Entity matching (reverse-match ALL tickers in universe!)
                matches = self.matcher.match(
                    title=title,
                    snippet=item.snippet,
                    hinted_isins=item.hinted_isins,
                    hinted_tickers=item.hinted_tickers,
                    hinted_method=item.match_method,
                )
                if require_ticker_match and not matches:
                    continue
                if not matches and not self.keep_unmatched_macro:
                    continue

                # Stage 4: Market session alignment
                session_date, session_bucket = self.aligner.align(pub, precision=item.timestamp_precision)

                # Stage 5: Near-duplicate headline clustering (same/adjacent session)
                norm_t = normalize_title(title)
                candidates = list(self.clusters_by_date.get(session_date, []))
                # Also check previous calendar day for overnight wire reprints
                prev_date = (pub - timedelta(days=1)).date().isoformat()
                if prev_date != session_date:
                    candidates.extend(self.clusters_by_date.get(prev_date, []))

                matched_cid, _score = find_duplicate_cluster(norm_t, candidates, threshold=84.0)
                if matched_cid is not None:
                    cluster_id = matched_cid
                    is_dup = True
                    stats["dup"] += 1
                    cluster_hits[cluster_id] += 1
                else:
                    cluster_id = make_cluster_id(norm_t, session_date)
                    # Guard against identical hash collision (e.g. short normalized titles)
                    existing_cids = {cid for cid, _ in self.clusters_by_date.get(session_date, [])}
                    if cluster_id in existing_cids:
                        is_dup = True
                        stats["dup"] += 1
                        cluster_hits[cluster_id] += 1
                    else:
                        is_dup = False
                        self.clusters_by_date[session_date].append((cluster_id, norm_t))

                # Stage 6: Persist canonical row + links
                event_id = make_event_id(url_hash)
                evt = NewsEvent(
                    event_id=event_id,
                    source_id=source_id,
                    publisher_name=(item.publisher_name or source_id)[:160],
                    published_at_utc=pub,
                    ingested_at_utc=now_utc,
                    market_code=self.market_code,
                    session_date=session_date,
                    session_bucket=session_bucket,
                    timestamp_precision=item.timestamp_precision,
                    title=title,
                    snippet=(item.snippet[:2000] if item.snippet else None),
                    canonical_url=canon_url,
                    url_hash=url_hash,
                    language=item.language or "en",
                    cluster_id=cluster_id,
                    is_duplicate=is_dup,
                    coverage_count=1,
                    source_event_id=(str(item.source_event_id)[:128] if item.source_event_id else None),
                    raw_payload=item.raw_payload or {},
                )
                self.session.add(evt)
                self.seen_url_hashes.add(url_hash)

                for m in matches:
                    self.session.add(
                        NewsEventTicker(
                            event_id=event_id,
                            isin=m.isin,
                            ticker=m.ticker,
                            match_method=m.match_method,
                            match_term=m.match_term[:128] if m.match_term else None,
                            is_primary=m.is_primary,
                        )
                    )
                    stats["linked"] += 1

                stats["inserted"] += 1
            except Exception as exc:
                stats["dlq"] += 1
                self.session.add(
                    IngestionDLQ(
                        run_id=rid,
                        source_id=source_id,
                        error_type=type(exc).__name__,
                        error_message=str(exc)[:1000],
                        raw_snippet=str(item.title)[:500],
                    )
                )

        # Flush inserts before updating cluster coverage counts
        self.session.flush()
        for cid, extra in cluster_hits.items():
            primary_evt = self.session.execute(
                select(NewsEvent)
                .where(NewsEvent.cluster_id == cid, NewsEvent.is_duplicate.is_(False))
                .order_by(NewsEvent.published_at_utc.asc())
            ).scalars().first()
            if primary_evt is not None:
                primary_evt.coverage_count += extra

        return stats


def upsert_price_bars(session: Session, bars: Iterable[RawPriceBar]) -> int:
    """Idempotently upsert OHLCV bars."""
    inserted = 0
    # Group by (isin, timeframe) to preload existing timestamps
    bar_list = list(bars)
    if not bar_list:
        return 0
    isins = {b.isin for b in bar_list}
    tfs = {b.timeframe for b in bar_list}
    existing_keys = set(
        session.execute(
            select(PriceBar.isin, PriceBar.timeframe, PriceBar.bar_time_utc).where(
                PriceBar.isin.in_(isins),
                PriceBar.timeframe.in_(tfs),
            )
        ).all()
    )
    # Normalize timezone info for SQLite naive comparison
    existing_norm = {
        (i, tf, bt.replace(tzinfo=timezone.utc) if bt.tzinfo is None else bt.astimezone(timezone.utc))
        for i, tf, bt in existing_keys
    }
    for b in bar_list:
        bt = b.bar_time_utc
        bt = bt.replace(tzinfo=timezone.utc) if bt.tzinfo is None else bt.astimezone(timezone.utc)
        key = (b.isin, b.timeframe, bt)
        if key in existing_norm:
            continue
        session.add(
            PriceBar(
                isin=b.isin,
                ticker=b.ticker,
                market_code=b.market_code,
                timeframe=b.timeframe,
                bar_time_utc=bt,
                session_date=b.session_date,
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                adj_close=b.adj_close,
                volume=b.volume,
                delivery_pct=b.delivery_pct,
                source_id=b.source_id,
            )
        )
        existing_norm.add(key)
        inserted += 1
    session.flush()
    return inserted


def upsert_attention_points(session: Session, points: Iterable[RawAttentionPoint]) -> int:
    """Idempotently upsert daily attention metrics."""
    pt_list = list(points)
    if not pt_list:
        return 0
    isins = {p.isin for p in pt_list}
    sids = {p.source_id for p in pt_list}
    existing_keys = set(
        session.execute(
            select(
                AttentionMetric.isin,
                AttentionMetric.source_id,
                AttentionMetric.metric_name,
                AttentionMetric.metric_date,
            ).where(
                AttentionMetric.isin.in_(isins),
                AttentionMetric.source_id.in_(sids),
            )
        ).all()
    )
    inserted = 0
    for p in pt_list:
        key = (p.isin, p.source_id, p.metric_name, p.metric_date)
        if key in existing_keys:
            continue
        session.add(
            AttentionMetric(
                isin=p.isin,
                ticker=p.ticker,
                source_id=p.source_id,
                metric_name=p.metric_name,
                metric_date=p.metric_date,
                value=p.value,
                raw_payload=p.raw_payload,
            )
        )
        existing_keys.add(key)
        inserted += 1
    session.flush()
    return inserted


def record_source_run(
    session: Session,
    market_code: str,
    source_id: str,
    status: str,
    stats: dict[str, int],
    error_summary: str | None = None,
    run_id: str | None = None,
    started_at: datetime | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    session.add(
        IngestionRun(
            run_id=run_id or str(uuid.uuid4()),
            market_code=market_code.upper(),
            source_id=source_id,
            started_at_utc=started_at or now,
            finished_at_utc=now,
            status=status,
            fetched_count=stats.get("fetched", 0),
            inserted_count=stats.get("inserted", 0),
            dup_count=stats.get("dup", 0),
            linked_count=stats.get("linked", 0),
            dlq_count=stats.get("dlq", 0),
            error_summary=error_summary[:1000] if error_summary else None,
        )
    )
    src = session.get(Source, source_id)
    if src is not None:
        src.last_fetch_utc = now
        src.last_status = status
        src.total_ingested = (src.total_ingested or 0) + stats.get("inserted", 0)
        if status == "error":
            src.total_errors = (src.total_errors or 0) + 1
