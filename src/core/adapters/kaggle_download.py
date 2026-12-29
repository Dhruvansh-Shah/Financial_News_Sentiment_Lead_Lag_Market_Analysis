"""Kaggle dataset downloader & canonical normalizer for historical news archives."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd

from src.core.config import PROJECT_ROOT
from src.core.models import Security
from src.core.schemas import RawNewsItem

ARCHIVE_ROOT = PROJECT_ROOT / "data" / "archives"

TITLE_COLS = ["title", "headline", "news_title", "Headlines", "Headline", "Title", "article_title", "headline_text"]
DATE_COLS = ["published_at", "datetime", "date", "Date", "Date_published", "date_published", "Time", "time", "timestamp", "publish_date", "pub_date"]
URL_COLS = ["url", "link", "URL", "article_url", "Headline link", "headline_link", "canonical_url"]
SNIPPET_COLS = ["description", "summary", "Description", "Synopsis", "synopsis", "content", "snippet", "article", "body", "text"]
PUB_COLS = ["publication", "publisher", "source", "Source", "site", "media"]
TICKER_COLS = ["ticker", "symbol", "Ticker", "Symbol", "stock", "Stock", "company"]


def _pick_col(cols: list[str], candidates: list[str]) -> str | None:
    lower_map = {c.lower().strip(): c for c in cols}
    for cand in candidates:
        if cand in cols:
            return cand
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None


def _configure_kaggle_env() -> bool:
    user = os.environ.get("KAGGLE_USERNAME")
    key = os.environ.get("KAGGLE_API_TOKEN") or os.environ.get("KAGGLE_KEY") or os.environ.get("KAGGLE_TOKEN")
    if not key:
        return False
    if key.startswith("KGAT_"):
        os.environ["KAGGLE_API_TOKEN"] = key
        os.environ.pop("KAGGLE_KEY", None)
    else:
        if not user:
            return False
        os.environ["KAGGLE_USERNAME"] = user
        os.environ["KAGGLE_KEY"] = key
    return True


def download_kaggle_dataset(source_id: str, slug: str, force: bool = False) -> Path:
    """Download & unzip a Kaggle dataset into data/archives/<source_id>/ (cached across runs)."""
    if not _configure_kaggle_env():
        raise EnvironmentError("Missing KAGGLE_USERNAME / KAGGLE_TOKEN in .env")

    target = ARCHIVE_ROOT / source_id
    existing = list(target.rglob("*.csv")) + list(target.rglob("*.parquet"))
    if existing and not force:
        return target

    target.mkdir(parents=True, exist_ok=True)
    import kaggle  # import after env vars are set

    kaggle.api.authenticate()
    kaggle.api.dataset_download_files(slug, path=str(target), unzip=True)
    return target


def load_archive_items(
    source_id: str,
    publisher_name: str,
    archive_dir: Path,
    max_rows_per_file: int | None = None,
) -> list[RawNewsItem]:
    """Read all CSV/Parquet files in archive_dir into normalized RawNewsItem objects.

    Note: NEVER trusts pre-baked sentiment columns (avoids forward-return leakage).
    """
    files = sorted(list(archive_dir.rglob("*.csv")) + list(archive_dir.rglob("*.parquet")))
    items: list[RawNewsItem] = []

    for fpath in files:
        try:
            if fpath.suffix.lower() == ".parquet":
                df = pd.read_parquet(fpath)
            else:
                df = pd.read_csv(fpath, low_memory=False)
        except Exception:
            continue

        if df.empty:
            continue

        cols = list(df.columns)
        t_col = _pick_col(cols, TITLE_COLS)
        d_col = _pick_col(cols, DATE_COLS)
        u_col = _pick_col(cols, URL_COLS)
        s_col = _pick_col(cols, SNIPPET_COLS)
        p_col = _pick_col(cols, PUB_COLS)
        tk_col = _pick_col(cols, TICKER_COLS)
        if not t_col or not d_col:
            continue

        # Parse dates cleanly (handling dd-mm-yyyy, dd/mm/yy, yyyyMMdd, and "May 26, 2020, Tuesday")
        raw_dates = df[d_col].astype(str).str.strip()
        sample = raw_dates.head(30)
        if sample.str.fullmatch(r"\d{8}").mean() > 0.7:
            parsed_dates = pd.to_datetime(raw_dates, format="%Y%m%d", errors="coerce", utc=True)
        elif sample.str.fullmatch(r"\d{2}-\d{2}-\d{4}").mean() > 0.7:
            parsed_dates = pd.to_datetime(raw_dates, format="%d-%m-%Y", errors="coerce", utc=True)
        elif sample.str.fullmatch(r"\d{2}/\d{2}/\d{2}").mean() > 0.7:
            parsed_dates = pd.to_datetime(raw_dates, format="%d/%m/%y", errors="coerce", utc=True)
        elif sample.str.fullmatch(r"\d{2}/\d{2}/\d{4}").mean() > 0.7:
            parsed_dates = pd.to_datetime(raw_dates, format="%d/%m/%Y", errors="coerce", utc=True)
        elif sample.str.contains(r",\s*(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)$", case=False, regex=True).mean() > 0.5:
            stripped = raw_dates.str.replace(r",\s*(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)$", "", case=False, regex=True)
            parsed_dates = pd.to_datetime(stripped, format="%B %d, %Y", errors="coerce", utc=True)
        else:
            parsed_dates = pd.to_datetime(raw_dates, errors="coerce", utc=True, format="mixed")

        df = df.assign(_pub=parsed_dates).dropna(subset=[t_col, "_pub"])
        if max_rows_per_file and len(df) > max_rows_per_file:
            df = df.sort_values("_pub", ascending=False).head(max_rows_per_file)

        # Note: pandas itertuples sanitizes spaces in column names? Use dict records for safety.
        for rd in df.to_dict(orient="records"):
            title = str(rd.get(t_col, "")).strip()
            if len(title) < 8:
                continue
            pub = rd["_pub"].to_pydatetime().astimezone(timezone.utc)
            has_clock = not (pub.hour == 0 and pub.minute == 0 and pub.second == 0)
            precision = "exact" if has_clock else "date_only"
            url = str(rd.get(u_col)).strip() if u_col and pd.notna(rd.get(u_col)) else ""
            snippet = str(rd.get(s_col)).strip()[:1000] if s_col and pd.notna(rd.get(s_col)) else None
            if p_col and pd.notna(rd.get(p_col)):
                pub_name = str(rd.get(p_col)).strip()
            elif url and url.startswith("http"):
                pub_name = urlparse(url).netloc.lower().removeprefix("www.") or publisher_name
            else:
                pub_name = publisher_name
            hinted_tks = [str(rd.get(tk_col)).strip()] if tk_col and pd.notna(rd.get(tk_col)) else []

            items.append(
                RawNewsItem(
                    source_id=source_id,
                    publisher_name=pub_name,
                    title=title,
                    canonical_url=url,
                    published_at_utc=pub,
                    snippet=snippet,
                    timestamp_precision=precision,
                    hinted_tickers=hinted_tks,
                    match_method="dataset_col" if hinted_tks else None,
                    raw_payload={"archive_file": fpath.name},
                )
            )

    return items
