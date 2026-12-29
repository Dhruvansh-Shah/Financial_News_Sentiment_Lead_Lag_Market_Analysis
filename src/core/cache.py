"""Optional Redis hot-layer publisher (pub/sub + JSON cache).

Gracefully no-ops when REDIS_URL is unset or Redis is unavailable so local dev
runs with zero extra daemons.
"""

from __future__ import annotations

import json
import os
from typing import Any


class HotCache:
    def __init__(self, redis_url: str | None = None):
        self.redis_url = (redis_url if redis_url is not None else os.environ.get("REDIS_URL", "")).strip()
        self._client = None
        if self.redis_url:
            try:
                import redis  # optional dependency

                client = redis.Redis.from_url(self.redis_url, decode_responses=True, socket_connect_timeout=1.5)
                client.ping()
                self._client = client
            except Exception:
                self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def publish_event(self, channel: str, payload: dict[str, Any]) -> bool:
        if not self._client:
            return False
        try:
            self._client.publish(channel, json.dumps(payload, default=str))
            return True
        except Exception:
            return False

    def set_json(self, key: str, payload: Any, ttl_sec: int = 300) -> bool:
        if not self._client:
            return False
        try:
            self._client.setex(key, ttl_sec, json.dumps(payload, default=str))
            return True
        except Exception:
            return False
