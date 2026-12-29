"""yfinance OHLCV price adapter (works globally for NSE .NS, BSE .BO, US tickers, indices)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd
import yfinance as yf

from src.core.models import Security
from src.core.schemas import RawPriceBar
from src.markets.base import BasePriceAdapter


class YFinancePriceAdapter(BasePriceAdapter):
    source_id = "yfinance"

    def fetch_bars(
        self,
        securities: list[Security],
        timeframe: str = "1d",
        start: date | None = None,
        end: date | None = None,
        period: str = "2y",
    ) -> list[RawPriceBar]:
        bars: list[RawPriceBar] = []
        for sec in securities:
            try:
                tk = yf.Ticker(sec.primary_ticker)
                if start is not None:
                    df = tk.history(
                        start=start.isoformat(),
                        end=end.isoformat() if end else None,
                        interval=timeframe,
                        auto_adjust=False,
                    )
                else:
                    df = tk.history(period=period, interval=timeframe, auto_adjust=False)

                if df is None or df.empty:
                    continue

                for idx, row in df.iterrows():
                    ts = pd.Timestamp(idx)
                    if ts.tzinfo is None:
                        ts = ts.tz_localize("UTC")
                    else:
                        ts = ts.tz_convert("UTC")
                    bar_dt: datetime = ts.to_pydatetime()
                    o = row.get("Open")
                    c = row.get("Close")
                    if pd.isna(o) or pd.isna(c):
                        continue
                    adj = row.get("Adj Close")
                    vol = row.get("Volume")
                    bars.append(
                        RawPriceBar(
                            isin=sec.isin,
                            ticker=sec.primary_ticker,
                            market_code=sec.market_code,
                            timeframe=timeframe,
                            bar_time_utc=bar_dt,
                            session_date=bar_dt.date().isoformat(),
                            open=float(o),
                            high=float(row.get("High", o)),
                            low=float(row.get("Low", c)),
                            close=float(c),
                            adj_close=float(adj) if pd.notna(adj) else None,
                            volume=float(vol) if pd.notna(vol) else None,
                            source_id=self.source_id,
                        )
                    )
            except Exception:
                continue
        return bars
