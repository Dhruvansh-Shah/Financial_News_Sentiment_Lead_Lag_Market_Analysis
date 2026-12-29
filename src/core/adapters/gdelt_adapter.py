"""GDELT 2.0 DOC API adapter — free global news firehose (live + historical)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

import httpx

from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter

GDELT_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"


def _parse_gdelt_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%d%H%M%S"):
        try:
            return datetime.strptime(raw.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


class GDELTAdapter(BaseNewsAdapter):
    """Fetches global timestamped news articles from GDELT 2.0 DOC API (no API key needed)."""

    def __init__(
        self,
        source_id: str = "gdelt_v2",
        source_country: str | None = None,
        timespan: str = "30d",
        maxrecords: int = 100,
        timeout: float = 20.0,
        pause_sec: float = 5.2,
    ):
        self.source_id = source_id
        self.source_country = source_country
        self.timespan = timespan
        self.maxrecords = maxrecords
        self.timeout = timeout
        self.pause_sec = pause_sec

    def fetch(
        self,
        securities: list[Security],
        timespan: str | None = None,
        maxrecords: int | None = None,
        **kwargs,
    ) -> list[RawNewsItem]:
        items: list[RawNewsItem] = []
        ts = timespan or self.timespan
        mr = min(250, maxrecords or self.maxrecords)
        errors: list[str] = []

        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            for sec in securities:
                q_parts = [f'"{sec.company_name}"']
                if self.source_country:
                    q_parts.append(f"sourcecountry:{self.source_country}")
                q_parts.append("sourcelang:eng")
                query = " ".join(q_parts)
                url = (
                    f"{GDELT_ENDPOINT}?query={quote_plus(query)}"
                    f"&mode=ArtList&format=json&timespan={ts}&maxrecords={mr}&sort=DateDesc"
                )
                try:
                    resp = client.get(url)
                    if resp.status_code == 429:
                        time.sleep(6.0)
                        resp = client.get(url)
                    resp.raise_for_status()
                    data = resp.json()
                    for art in data.get("articles", []) or []:
                        title = (art.get("title") or "").strip()
                        link = (art.get("url") or "").strip()
                        pub = _parse_gdelt_date(art.get("seendate"))
                        if not title or not link or pub is None:
                            continue
                        items.append(
                            RawNewsItem(
                                source_id=self.source_id,
                                publisher_name=(art.get("domain") or "GDELT").strip(),
                                title=title,
                                canonical_url=link,
                                published_at_utc=pub,
                                snippet=None,
                                language=art.get("language", "en")[:16],
                                timestamp_precision="exact",
                                hinted_isins=[sec.isin],
                                match_method="query_target",
                                raw_payload={
                                    "domain": art.get("domain"),
                                    "sourcecountry": art.get("sourcecountry"),
                                    "socialimage": art.get("socialimage"),
                                },
                            )
                        )
                except Exception as exc:
                    errors.append(f"{sec.primary_ticker}: {type(exc).__name__}: {exc}")
                if self.pause_sec > 0:
                    time.sleep(self.pause_sec)

        if not items and errors:
            raise RuntimeError(" | ".join(errors[:5]))
        return items
