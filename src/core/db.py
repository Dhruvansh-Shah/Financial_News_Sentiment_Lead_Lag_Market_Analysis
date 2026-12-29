"""Separate database engines & session factories for News DB and Market DB."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.core.config import get_market_database_url, get_news_database_url
from src.core.models import MarketBase, NewsBase

_NEWS_ENGINE: Engine | None = None
_NEWS_FACTORY: sessionmaker[Session] | None = None
_MARKET_ENGINE: Engine | None = None
_MARKET_FACTORY: sessionmaker[Session] | None = None


def build_engine(database_url: str) -> Engine:
    is_sqlite = database_url.startswith("sqlite")
    kwargs = {"future": True, "pool_pre_ping": not is_sqlite}
    if is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    eng = create_engine(database_url, **kwargs)

    if is_sqlite:
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=30000;")
            cursor.close()

    return eng


def init_news_db(database_url: str | None = None) -> Engine:
    global _NEWS_ENGINE, _NEWS_FACTORY
    if database_url is not None:
        eng = build_engine(database_url)
        NewsBase.metadata.create_all(eng)
        return eng
    if _NEWS_ENGINE is None:
        _NEWS_ENGINE = build_engine(get_news_database_url())
        _NEWS_FACTORY = sessionmaker(bind=_NEWS_ENGINE, expire_on_commit=False, future=True)
    NewsBase.metadata.create_all(_NEWS_ENGINE)
    return _NEWS_ENGINE


def init_market_db(database_url: str | None = None) -> Engine:
    global _MARKET_ENGINE, _MARKET_FACTORY
    if database_url is not None:
        eng = build_engine(database_url)
        MarketBase.metadata.create_all(eng)
        return eng
    if _MARKET_ENGINE is None:
        _MARKET_ENGINE = build_engine(get_market_database_url())
        _MARKET_FACTORY = sessionmaker(bind=_MARKET_ENGINE, expire_on_commit=False, future=True)
    MarketBase.metadata.create_all(_MARKET_ENGINE)
    return _MARKET_ENGINE


def init_all_dbs() -> tuple[Engine, Engine]:
    return init_news_db(), init_market_db()


@contextmanager
def get_news_session(database_url: str | None = None) -> Iterator[Session]:
    if database_url is not None:
        eng = init_news_db(database_url)
        factory = sessionmaker(bind=eng, expire_on_commit=False, future=True)
    else:
        init_news_db()
        assert _NEWS_FACTORY is not None
        factory = _NEWS_FACTORY
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def get_market_session(database_url: str | None = None) -> Iterator[Session]:
    if database_url is not None:
        eng = init_market_db(database_url)
        factory = sessionmaker(bind=eng, expire_on_commit=False, future=True)
    else:
        init_market_db()
        assert _MARKET_FACTORY is not None
        factory = _MARKET_FACTORY
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
