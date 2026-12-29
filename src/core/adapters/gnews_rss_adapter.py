"""Google News RSS adapter — real-time + historical date-window backfill for ANY market."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser
import httpx

from src.core.adapters.rss_adapter import DEFAULT_HEADERS, clean_html, parse_entry_datetime
from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter


class GoogleNewsRSSAdapter(BaseNewsAdapter):
    """Queries Google News RSS per security (and optional date windows for historical backfill)."""

    def __init__(
        self,
        source_id: str = "gnews_rss",
        hl: str = "en-IN",
        gl: str = "IN",
        ceid: str = "IN:en",
        query_suffix: str = "stock OR share OR NSE OR BSE OR results",
        timeout: float = 15.0,
        pause_sec: float = 0.4,
    ):
        self.source_id = source_id
        self.hl = hl
        self.gl = gl
        self.ceid = ceid
        self.query_suffix = query_suffix
        self.timeout = timeout
        self.pause_sec = pause_sec

    def _build_url(self, query: str) -> str:
        return (
            f"https://news.google.com/rss/search?q={quote_plus(query)}"
            f"&hl={self.hl}&gl={self.gl}&ceid={self.ceid}"
        )

    def fetch(
        self,
        securities: list[Security],
        date_windows: list[tuple[str, str]] | None = None,
        max_per_query: int = 100,
        **kwargs,
    ) -> list[RawNewsItem]:
        items: list[RawNewsItem] = []
        now_utc = datetime.now(timezone.utc)
        windows = date_windows or [("", "")]

        with httpx.Client(headers=DEFAULT_HEADERS, timeout=self.timeout, follow_redirects=True) as client:
            for sec in securities:
                base_q = f'"{sec.company_name}" ({self.query_suffix})' if self.query_suffix else f'"{sec.company_name}"'
                for after_d, before_d in windows:
                    q = base_q
                    if after_d:
                        q += f" after:{after_d}"
                    if before_d:
                        q += f" before:{before_d}"
                    url = self._build_url(q)
                    try:
                        resp = client.get(url)
                        resp.raise_for_status()
                        parsed = feedparser.parse(resp.content)
                        for entry in parsed.entries[:max_per_query]:
                            title = clean_html(entry.get("title")) or ""
                            link = (entry.get("link") or "").strip()
                            if not title or not link:
                                continue
                            pub = parse_entry_datetime(entry) or now_utc
                            source_obj = entry.get("source")
                            pub_name = (
                                source_obj.get("title")
                                if isinstance(source_obj, dict) and source_obj.get("title")
                                else "Google News"
                            )
                            snippet = clean_html(entry.get("summary"))
                            items.append(
                                RawNewsItem(
                                    source_id=self.source_id,
                                    publisher_name=pub_name,
                                    title=title,
                                    canonical_url=link,
                                    published_at_utc=pub,
                                    snippet=snippet,
                                    timestamp_precision="exact",
                                    source_event_id=entry.get("id") or entry.get("guid"),
                                    hinted_isins=[sec.isin],
                                    match_method="query_target",
                                    raw_payload={
                                        "query": q,
                                        "window": [after_d, before_d],
                                        "publisher_href": source_obj.get("href") if isinstance(source_obj, dict) else None,
                                    },
                                )
                            )
                    except Exception:
                        continue
                    if self.pause_sec > 0:
                        time.sleep(self.pause_sec)

        return items
