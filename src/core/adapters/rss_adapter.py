"""Generic RSS / Atom feed adapter (works for Indian, US, regulatory & business feeds)."""

from __future__ import annotations

import email.utils
import re
from datetime import datetime, timezone
from time import struct_time

import feedparser
import httpx
from bs4 import BeautifulSoup

from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}
_WS_RE = re.compile(r"\s+")


def clean_html(text: str | None) -> str | None:
    if not text:
        return None
    soup = BeautifulSoup(text, "lxml")
    cleaned = _WS_RE.sub(" ", soup.get_text(" ")).strip()
    return cleaned or None


def parse_entry_datetime(entry) -> datetime | None:
    for field in ("published_parsed", "updated_parsed", "created_parsed"):
        val = entry.get(field)
        if isinstance(val, struct_time):
            return datetime(*val[:6], tzinfo=timezone.utc)
    for field in ("published", "updated", "pubDate"):
        raw = entry.get(field)
        if raw:
            try:
                dt = email.utils.parsedate_to_datetime(str(raw))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            except Exception:
                try:
                    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
                except Exception:
                    pass
    return None


class GenericRSSAdapter(BaseNewsAdapter):
    """Fetches one or more RSS/Atom URLs for a single logical Source."""

    def __init__(
        self,
        source_id: str,
        publisher_name: str,
        feed_urls: list[str],
        timeout: float = 15.0,
        language: str = "en",
        verify_ssl: bool = True,
    ):
        self.source_id = source_id
        self.publisher_name = publisher_name
        self.feed_urls = feed_urls
        self.timeout = timeout
        self.language = language
        self.verify_ssl = verify_ssl

    def fetch(self, securities: list[Security], **kwargs) -> list[RawNewsItem]:
        items: list[RawNewsItem] = []
        errors: list[str] = []
        now_utc = datetime.now(timezone.utc)

        with httpx.Client(
            headers=DEFAULT_HEADERS,
            timeout=self.timeout,
            follow_redirects=True,
            verify=self.verify_ssl,
        ) as client:
            for url in self.feed_urls:
                try:
                    resp = client.get(url)
                    resp.raise_for_status()
                    parsed = feedparser.parse(resp.content)
                    for entry in parsed.entries:
                        title = clean_html(entry.get("title")) or ""
                        link = (entry.get("link") or "").strip()
                        if not title or not link:
                            continue
                        pub = parse_entry_datetime(entry)
                        precision = "exact"
                        if pub is None:
                            pub = now_utc
                            precision = "exact"
                        snippet = clean_html(entry.get("summary") or entry.get("description"))
                        source_obj = entry.get("source")
                        pub_name = (
                            source_obj.get("title") if isinstance(source_obj, dict) and source_obj.get("title")
                            else self.publisher_name
                        )
                        items.append(
                            RawNewsItem(
                                source_id=self.source_id,
                                publisher_name=pub_name,
                                title=title,
                                canonical_url=link,
                                published_at_utc=pub,
                                snippet=snippet,
                                language=self.language,
                                timestamp_precision=precision,
                                source_event_id=entry.get("id") or entry.get("guid"),
                                raw_payload={"feed_url": url},
                            )
                        )
                except Exception as exc:
                    errors.append(f"{url}: {type(exc).__name__}: {exc}")

        if not items and errors:
            raise RuntimeError(" | ".join(errors))
        return items
