"""Configuration loader for News DB, Market DB, environment variables, and Market Packs."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_NEWS_SQLITE_PATH = PROJECT_ROOT / "data" / "news.db"
DEFAULT_MARKET_SQLITE_PATH = PROJECT_ROOT / "data" / "market.db"


def get_news_database_url() -> str:
    """Dedicated database URL for news, sources, entity links, sentiment, runs & DLQ."""
    url = os.environ.get("NEWS_DATABASE_URL", "").strip()
    if url:
        return url
    DEFAULT_NEWS_SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_NEWS_SQLITE_PATH}"


def get_market_database_url() -> str:
    """Dedicated database URL for securities master, OHLCV prices, and attention metrics."""
    url = os.environ.get("MARKET_DATABASE_URL", "").strip()
    if url:
        return url
    DEFAULT_MARKET_SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_MARKET_SQLITE_PATH}"


def get_market_dir(market_code: str) -> Path:
    code = market_code.strip().lower()
    alias = {"in": "india", "ind": "india", "nse": "india", "bse": "india", "us": "us", "usa": "us"}
    folder = alias.get(code, code)
    path = PROJECT_ROOT / "src" / "markets" / folder
    if not path.exists():
        raise FileNotFoundError(f"Market pack '{market_code}' not found at {path}")
    return path


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_market_config(market_code: str) -> dict[str, Any]:
    return load_yaml(get_market_dir(market_code) / "config.yaml")


def load_market_sources(market_code: str) -> list[dict[str, Any]]:
    data = load_yaml(get_market_dir(market_code) / "sources.yaml")
    return list(data.get("sources", []))


def load_market_securities(market_code: str) -> list[dict[str, Any]]:
    data = load_yaml(get_market_dir(market_code) / "securities.yaml")
    return list(data.get("securities", []))
