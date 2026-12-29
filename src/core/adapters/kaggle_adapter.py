"""Generic CSV / Parquet historical dataset loader (Kaggle Indian/US news archives)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter

TITLE_COLS = ["title", "headline", "news_title", "Headlines", "Headline", "Title", "text", "article_title"]
DATE_COLS = ["published_at", "datetime", "date", "Date", "Time", "time", "timestamp", "publish_date", "pub_date"]
URL_COLS = ["url", "link", "URL", "article_url", "canonical_url"]
SNIPPET_COLS = ["description", "summary", "Description", "content", "snippet", "article", "body"]
PUB_COLS = ["publication", "publisher", "source", "Source", "site", "media"]
TICKER_COLS = ["ticker", "symbol", "Ticker", "Symbol", "stock", "Stock", "company"]


def _pick_col(cols: list[str], candidates: list[str]) -> str | None:
    lower_map = {c.lower(): c for c in cols}
    for cand in candidates:
        if cand in cols:
            return cand
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None


class LocalDatasetAdapter(BaseNewsAdapter):
    """Loads any local CSV or Parquet news archive into canonical RawNewsItem objects."""

    def __init__(
        self,
        source_id: str,
        publisher_name: str,
        file_path: str | Path,
        max_rows: int | None = None,
    ):
        self.source_id = source_id
        self.publisher_name = publisher_name
        self.file_path = Path(file_path)
        self.max_rows = max_rows

    def fetch(self, securities: list[Security], **kwargs) -> list[RawNewsItem]:
        if not self.file_path.exists():
            raise FileNotFoundError(f"Dataset file not found: {self.file_path}")

        if self.file_path.suffix.lower() == ".parquet":
            df = pd.read_parquet(self.file_path)
        else:
            df = pd.read_csv(self.file_path, low_memory=False)

        if self.max_rows and len(df) > self.max_rows:
            df = df.head(self.max_rows)

        cols = list(df.columns)
        t_col = _pick_col(cols, TITLE_COLS)
        d_col = _pick_col(cols, DATE_COLS)
        u_col = _pick_col(cols, URL_COLS)
        s_col = _pick_col(cols, SNIPPET_COLS)
        p_col = _pick_col(cols, PUB_COLS)
        tk_col = _pick_col(cols, TICKER_COLS)

        if not t_col or not d_col:
            raise ValueError(f"Cannot infer title/date columns in {self.file_path}: {cols}")

        items: list[RawNewsItem] = []
        for row in df.itertuples(index=False):
            rd = row._asdict()
            raw_t = rd.get(t_col)
            raw_d = rd.get(d_col)
            if pd.isna(raw_t) or pd.isna(raw_d):
                continue
            title = str(raw_t).strip()
            if not title:
                continue
            parsed_dt = pd.to_datetime(raw_d, errors="coerce", utc=True)
            if pd.isna(parsed_dt):
                continue
            pub = parsed_dt.to_pydatetime().astimezone(timezone.utc)
            # Detect whether dataset carries real clock time vs date-only (00:00:00)
            has_clock = not (pub.hour == 0 and pub.minute == 0 and pub.second == 0)
            precision = "exact" if has_clock else "date_only"

            url = str(rd.get(u_col)).strip() if u_col and pd.notna(rd.get(u_col)) else ""
            snippet = str(rd.get(s_col)).strip()[:1000] if s_col and pd.notna(rd.get(s_col)) else None
            pub_name = str(rd.get(p_col)).strip() if p_col and pd.notna(rd.get(p_col)) else self.publisher_name
            hinted_tks = [str(rd.get(tk_col)).strip()] if tk_col and pd.notna(rd.get(tk_col)) else []

            items.append(
                RawNewsItem(
                    source_id=self.source_id,
                    publisher_name=pub_name,
                    title=title,
                    canonical_url=url,
                    published_at_utc=pub,
                    snippet=snippet,
                    timestamp_precision=precision,
                    hinted_tickers=hinted_tks,
                    match_method="dataset_col" if hinted_tks else None,
                    raw_payload={"dataset_file": self.file_path.name},
                )
            )
        return items
