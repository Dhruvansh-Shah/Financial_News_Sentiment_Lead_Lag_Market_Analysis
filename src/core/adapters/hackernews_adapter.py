"""Hacker News Algolia Search API adapter — zero-key global tech/AI/market chatter.

Strict mode: searches `title` attribute only (via restrictSearchableAttributes=title)
so random posts mentioning a company name in unrelated comments/body text never match.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx

from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter

HN_ENDPOINT = "https://hn.algolia.com/api/v1/search_by_date"


class HackerNewsAdapter(BaseNewsAdapter):
    """Fetches timestamped Hacker News stories whose TITLE mentions a tracked company."""

    def __init__(self, source_id: str = "hacker_news", hits_per_page: int = 30, timeout: float = 15.0):
        self.source_id = source_id
        self.hits_per_page = hits_per_page
        self.timeout = timeout

    def fetch(self, securities: list[Security], **kwargs) -> list[RawNewsItem]:
        items: list[RawNewsItem] = []
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            for sec in securities:
                # Skip ultra-short ambiguous names for HN broad search unless full name exists
                query = f'"{sec.company_name}"'
                params = {
                    "query": query,
                    "tags": "story",
                    "restrictSearchableAttributes": "title",
                    "hitsPerPage": self.hits_per_page,
                }
                try:
                    resp = client.get(HN_ENDPOINT, params=params)
                    resp.raise_for_status()
                    for hit in resp.json().get("hits", []) or []:
                        title = (hit.get("title") or "").strip()
                        oid = str(hit.get("objectID") or "")
                        link = (hit.get("url") or f"https://news.ycombinator.com/item?id={oid}").strip()
                        raw_dt = hit.get("created_at")
                        if not title or not raw_dt:
                            continue
                        pub = datetime.fromisoformat(raw_dt.replace("Z", "+00:00")).astimezone(timezone.utc)
                        # Do NOT blindly pass hinted_isins — let EntityMatcher verify title cleanly!
                        items.append(
                            RawNewsItem(
                                source_id=self.source_id,
                                publisher_name="Hacker News",
                                title=title,
                                canonical_url=link,
                                published_at_utc=pub,
                                snippet=None,
                                timestamp_precision="exact",
                                source_event_id=oid,
                                raw_payload={
                                    "points": hit.get("points"),
                                    "num_comments": hit.get("num_comments"),
                                    "author": hit.get("author"),
                                    "hn_url": f"https://news.ycombinator.com/item?id={oid}",
                                    "query": query,
                                },
                            )
                        )
                except Exception:
                    continue
                time.sleep(0.25)
        return items
