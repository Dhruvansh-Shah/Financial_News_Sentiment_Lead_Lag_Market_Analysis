"""Corporate-action-safe return utilities (always prefers adj_close over raw close)."""

from __future__ import annotations

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.models import PriceBar


def load_return_series(
    msession: Session,
    ticker: str,
    timeframe: str = "1d",
    use_log_return: bool = True,
) -> pd.Series:
    """Load split/dividend-adjusted return series keyed by session_date (or UTC bar_time for intraday)."""
    rows = msession.execute(
        select(PriceBar.session_date, PriceBar.bar_time_utc, PriceBar.adj_close, PriceBar.close)
        .where(PriceBar.ticker == ticker, PriceBar.timeframe == timeframe)
        .order_by(PriceBar.bar_time_utc.asc())
    ).all()
    if not rows:
        return pd.Series(dtype=float, name=ticker)

    idx = [r[0] if timeframe == "1d" else r[1] for r in rows]
    px = [float(r[2]) if (r[2] is not None and r[2] > 0) else float(r[3]) for r in rows]
    s = pd.Series(px, index=idx, name=ticker, dtype=float)
    s = s[~s.index.duplicated(keep="last")]
    if use_log_return:
        rets = np.log(s / s.shift(1))
    else:
        rets = s.pct_change()
    rets.name = ticker
    return rets.dropna()


def load_composite_benchmark_returns(
    msession: Session,
    primary_ticker: str = "^NSEI",
    secondary_ticker: str | None = "^BSESN",
    timeframe: str = "1d",
) -> pd.Series:
    """Return primary benchmark (^NSEI) backfilled with secondary (^BSESN) for pre-2007 dates."""
    prim = load_return_series(msession, primary_ticker, timeframe=timeframe)
    if not secondary_ticker:
        return prim
    sec = load_return_series(msession, secondary_ticker, timeframe=timeframe)
    if prim.empty:
        return sec
    if sec.empty:
        return prim
    combined = prim.combine_first(sec).sort_index()
    combined.name = f"{primary_ticker}_composite"
    return combined
