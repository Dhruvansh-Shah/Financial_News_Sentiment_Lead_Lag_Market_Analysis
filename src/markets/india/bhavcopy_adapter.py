"""NSE full Bhavcopy delivery-% enricher (with strict DATE1 holiday-duplicate validation)."""

from __future__ import annotations

import io
import time
from datetime import date, timedelta

import httpx
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.models import PriceBar, Security

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv, */*;q=0.8",
    "Referer": "https://www.nseindia.com/",
}


def enrich_delivery_pct(
    session: Session,
    securities: list[Security],
    days_back: int = 30,
) -> int:
    """Fetch recent NSE sec_bhavdata_full CSVs and populate delivery_pct on existing PriceBar rows."""
    sym_to_isin = {s.nse_symbol.upper(): s.isin for s in securities if s.nse_symbol}
    if not sym_to_isin:
        return 0

    updated = 0
    seen_dates: set[str] = set()
    today = date.today()

    with httpx.Client(headers=NSE_HEADERS, timeout=15.0, follow_redirects=True) as client:
        for offset in range(days_back):
            d = today - timedelta(days=offset)
            if d.weekday() >= 5:
                continue
            url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv"
            try:
                resp = client.get(url)
                if resp.status_code != 200 or "DELIV_PER" not in resp.text[:400]:
                    continue
                df = pd.read_csv(io.StringIO(resp.text))
                df.columns = [c.strip() for c in df.columns]
                if "SERIES" in df.columns:
                    df = df[df["SERIES"].astype(str).str.strip() == "EQ"]
                if df.empty or "DATE1" not in df.columns:
                    continue
                # Guard against holiday returning prior trading day's file!
                raw_d1 = str(df["DATE1"].iloc[0]).strip()
                parsed_d1 = pd.to_datetime(raw_d1, errors="coerce")
                if pd.isna(parsed_d1):
                    continue
                actual_date = parsed_d1.date().isoformat()
                if actual_date in seen_dates:
                    continue
                seen_dates.add(actual_date)

                df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip().str.upper()
                sub = df[df["SYMBOL"].isin(sym_to_isin.keys())]
                if sub.empty:
                    continue

                deliv_map = {}
                for row in sub.itertuples(index=False):
                    rd = row._asdict()
                    val = pd.to_numeric(str(rd.get("DELIV_PER", "")).strip(), errors="coerce")
                    if pd.notna(val):
                        deliv_map[sym_to_isin[rd["SYMBOL"]]] = float(val)

                if not deliv_map:
                    continue

                bars = session.execute(
                    select(PriceBar).where(
                        PriceBar.isin.in_(list(deliv_map.keys())),
                        PriceBar.timeframe == "1d",
                        PriceBar.session_date == actual_date,
                    )
                ).scalars().all()
                for b in bars:
                    if b.isin in deliv_map:
                        b.delivery_pct = deliv_map[b.isin]
                        updated += 1
            except Exception:
                continue
            time.sleep(0.25)

    session.flush()
    return updated
