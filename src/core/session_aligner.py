"""Market timezone & trading-session alignment (works for India IST, US ET, or any market)."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def _parse_hhmm(hhmm: str) -> time:
    h, m = hhmm.strip().split(":")
    return time(int(h), int(m))


class SessionAligner:
    """Aligns UTC timestamps to a market's trading session_date and session_bucket."""

    def __init__(self, market_config: dict):
        self.tz_name = market_config.get("timezone", "UTC")
        self.tz = ZoneInfo(self.tz_name)
        hours = market_config.get("trading_hours", {})
        self.open_time = _parse_hhmm(hours.get("open", "09:15"))
        self.close_time = _parse_hhmm(hours.get("close", "15:30"))
        self.holidays = set(market_config.get("holidays", []))

    def _next_trading_day(self, d):
        cur = d
        while cur.weekday() >= 5 or cur.isoformat() in self.holidays:
            cur += timedelta(days=1)
        return cur

    def align(
        self,
        published_at_utc: datetime,
        precision: str = "exact",
    ) -> tuple[str, str]:
        """Return (session_date YYYY-MM-DD, session_bucket)."""
        if published_at_utc.tzinfo is None:
            published_at_utc = published_at_utc.replace(tzinfo=timezone.utc)
        local_dt = published_at_utc.astimezone(self.tz)
        local_date = local_dt.date()

        if precision == "date_only":
            return local_date.isoformat(), "date_only"

        # Weekend or holiday → next trading session
        if local_date.weekday() >= 5 or local_date.isoformat() in self.holidays:
            next_day = self._next_trading_day(local_date)
            return next_day.isoformat(), "weekend"

        local_t = local_dt.time()
        if local_t < self.open_time:
            return local_date.isoformat(), "pre_market"
        if local_t <= self.close_time:
            return local_date.isoformat(), "intraday"
        # After market close → impacts NEXT trading session open
        next_day = self._next_trading_day(local_date + timedelta(days=1))
        return next_day.isoformat(), "after_hours"
