"""Wikimedia Pageviews REST API adapter — free zero-key retail attention proxy."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from src.core.models import Security
from src.core.schemas import RawAttentionPoint
from src.markets.base import BaseAttentionAdapter

WIKI_API = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user"
WIKI_HEADERS = {"User-Agent": "LeadLagMarketIntel/0.1 (https://github.com/leadlag; research@localhost)"}


class WikiAttentionAdapter(BaseAttentionAdapter):
    """Fetches daily English Wikipedia pageviews per company (classic retail-attention signal)."""

    def __init__(self, source_id: str = "wiki_views", timeout: float = 15.0):
        self.source_id = source_id
        self.timeout = timeout

    def fetch_attention(self, securities: list[Security], days_back: int = 365) -> list[RawAttentionPoint]:
        points: list[RawAttentionPoint] = []
        end_dt = datetime.now(timezone.utc) - timedelta(days=1)
        start_dt = end_dt - timedelta(days=days_back)
        start_s = start_dt.strftime("%Y%m%d")
        end_s = end_dt.strftime("%Y%m%d")

        with httpx.Client(headers=WIKI_HEADERS, timeout=self.timeout, follow_redirects=True) as client:
            for sec in securities:
                if not sec.wiki_title:
                    continue
                title_enc = quote(sec.wiki_title.replace(" ", "_"), safe="")
                url = f"{WIKI_API}/{title_enc}/daily/{start_s}/{end_s}"
                try:
                    resp = client.get(url)
                    if resp.status_code == 404:
                        continue
                    resp.raise_for_status()
                    for row in resp.json().get("items", []) or []:
                        ts = str(row.get("timestamp", ""))
                        if len(ts) < 8:
                            continue
                        mdate = f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}"
                        points.append(
                            RawAttentionPoint(
                                isin=sec.isin,
                                ticker=sec.primary_ticker,
                                source_id=self.source_id,
                                metric_name="wiki_pageviews_daily",
                                metric_date=mdate,
                                value=float(row.get("views", 0)),
                                raw_payload={"wiki_title": sec.wiki_title},
                            )
                        )
                except Exception:
                    continue
                time.sleep(0.15)
        return points
