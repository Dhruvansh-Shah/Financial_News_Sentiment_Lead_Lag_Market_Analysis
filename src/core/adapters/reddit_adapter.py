"""Reddit OAuth adapter — automatically activates when REDDIT_CLIENT_ID/SECRET are set in .env."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import httpx

from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter


class RedditAdapter(BaseNewsAdapter):
    """Fetches recent posts from market subreddits via official Reddit OAuth API."""

    def __init__(
        self,
        source_id: str,
        subreddits: list[str],
        limit_per_sub: int = 50,
        timeout: float = 15.0,
    ):
        self.source_id = source_id
        self.subreddits = subreddits
        self.limit_per_sub = limit_per_sub
        self.timeout = timeout

    @staticmethod
    def is_configured() -> bool:
        return bool(os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET"))

    def fetch(self, securities: list[Security], **kwargs) -> list[RawNewsItem]:
        if not self.is_configured():
            return []

        cid = os.environ["REDDIT_CLIENT_ID"]
        secret = os.environ["REDDIT_CLIENT_SECRET"]
        ua = os.environ.get("REDDIT_USER_AGENT", "LeadLagMarketIntel/0.1")

        items: list[RawNewsItem] = []
        with httpx.Client(timeout=self.timeout, headers={"User-Agent": ua}) as client:
            tok_resp = client.post(
                "https://www.reddit.com/api/v1/access_token",
                auth=(cid, secret),
                data={"grant_type": "client_credentials"},
            )
            tok_resp.raise_for_status()
            token = tok_resp.json()["access_token"]
            auth_headers = {"Authorization": f"bearer {token}", "User-Agent": ua}

            for sub in self.subreddits:
                resp = client.get(
                    f"https://oauth.reddit.com/r/{sub}/new",
                    params={"limit": self.limit_per_sub},
                    headers=auth_headers,
                )
                resp.raise_for_status()
                for child in resp.json().get("data", {}).get("children", []):
                    d = child.get("data", {})
                    title = (d.get("title") or "").strip()
                    created = d.get("created_utc")
                    permalink = d.get("permalink") or ""
                    if not title or not created:
                        continue
                    items.append(
                        RawNewsItem(
                            source_id=self.source_id,
                            publisher_name=f"r/{sub}",
                            title=title,
                            canonical_url=f"https://reddit.com{permalink}",
                            published_at_utc=datetime.fromtimestamp(float(created), tz=timezone.utc),
                            snippet=(d.get("selftext") or "")[:1000] or None,
                            timestamp_precision="exact",
                            source_event_id=d.get("id"),
                            raw_payload={
                                "subreddit": sub,
                                "score": d.get("score", 0),
                                "num_comments": d.get("num_comments", 0),
                                "upvote_ratio": d.get("upvote_ratio"),
                                "author": d.get("author"),
                            },
                        )
                    )
                time.sleep(0.5)
        return items
