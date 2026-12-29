"""Abstract interfaces every Market Pack & source adapter implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date

from src.core.models import Security
from src.core.schemas import RawAttentionPoint, RawNewsItem, RawPriceBar


class BaseNewsAdapter(ABC):
    """Contract for any news, filing, regulatory, RSS, social, or dataset adapter."""

    source_id: str

    @abstractmethod
    def fetch(self, securities: list[Security], **kwargs) -> list[RawNewsItem]:
        """Return normalized RawNewsItem records."""


class BasePriceAdapter(ABC):
    """Contract for OHLCV price adapters."""

    source_id: str

    @abstractmethod
    def fetch_bars(
        self,
        securities: list[Security],
        timeframe: str = "1d",
        start: date | None = None,
        end: date | None = None,
    ) -> list[RawPriceBar]:
        """Return normalized RawPriceBar records."""


class BaseAttentionAdapter(ABC):
    """Contract for non-headline retail/tech attention adapters."""

    source_id: str

    @abstractmethod
    def fetch_attention(
        self,
        securities: list[Security],
        days_back: int = 90,
    ) -> list[RawAttentionPoint]:
        """Return normalized RawAttentionPoint records."""
