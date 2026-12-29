"""Official Indian Exchange Filing adapters: BSE API + NSE API (with cookie warmup)."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import httpx

from src.core.models import Security
from src.core.schemas import RawNewsItem
from src.markets.base import BaseNewsAdapter

BSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.bseindia.com/",
    "Origin": "https://www.bseindia.com",
}

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-announcements",
}

BSE_API = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
NSE_API = "https://www.nseindia.com/api/corporate-announcements"
IST = timezone(timedelta(hours=5, minutes=30))


def _parse_bse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _parse_nse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%m-%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            continue
    return None


class BSEFilingsAdapter(BaseNewsAdapter):
    """Fetches official BSE corporate announcements per scrip code (exact IST→UTC timestamps)."""

    source_id = "bse_filings"

    def fetch(
        self,
        securities: list[Security],
        days_back: int = 90,
        max_pages: int = 2,
        **kwargs,
    ) -> list[RawNewsItem]:
        items: list[RawNewsItem] = []
        to_d = date.today()
        from_d = to_d - timedelta(days=days_back)
        # BSE API rejects date ranges > ~365 days with HTTP 400 — chunk into 180-day windows
        windows: list[tuple[date, date]] = []
        cur_end = to_d
        while cur_end > from_d:
            cur_start = max(from_d, cur_end - timedelta(days=180))
            windows.append((cur_start, cur_end))
            cur_end = cur_start - timedelta(days=1)
        errors: list[str] = []

        # Use curl_cffi browser TLS impersonation if available (BSE WAF blocks default httpx TLS)
        try:
            from curl_cffi import requests as cffi_requests
            client_ctx = cffi_requests.Session(impersonate="chrome")
            use_cffi = True
        except Exception:
            client_ctx = httpx.Client(headers=BSE_HEADERS, timeout=20.0, follow_redirects=True)
            use_cffi = False

        with client_ctx as client:
            for sec in securities:
                if not sec.bse_scrip_code:
                    continue
                for w_start, w_end in windows:
                    for page in range(1, max_pages + 1):
                        params = {
                            "pageno": page,
                            "strCat": -1,
                            "strPrevDate": w_start.strftime("%Y%m%d"),
                            "strToDate": w_end.strftime("%Y%m%d"),
                            "strScrip": str(sec.bse_scrip_code),
                            "strSearch": "P",
                            "strType": "C",
                            "subcategory": -1,
                        }
                        try:
                            if use_cffi:
                                resp = client.get(BSE_API, params=params, headers=BSE_HEADERS, timeout=20)
                            else:
                                resp = client.get(BSE_API, params=params)
                            resp.raise_for_status()
                            rows = resp.json().get("Table", []) or []
                            if not rows:
                                break
                            for row in rows:
                                title = (row.get("NEWSSUB") or row.get("HEADLINE") or "").strip()
                                if not title:
                                    continue
                                pub = _parse_bse_dt(row.get("NEWS_DT") or row.get("DT_TM")) or datetime.now(timezone.utc)
                                att = (row.get("ATTACHMENTNAME") or "").strip()
                                nid = str(row.get("NEWSID") or "")
                                if att:
                                    url = f"https://www.bseindia.com/xml-data/corpfiling/AttachLive/{att}"
                                elif nid:
                                    url = f"https://www.bseindia.com/stock-share-price/x/x/{sec.bse_scrip_code}/?newsid={nid}"
                                else:
                                    url = ""
                                items.append(
                                    RawNewsItem(
                                        source_id=self.source_id,
                                        publisher_name="BSE India",
                                        title=title,
                                        canonical_url=url,
                                        published_at_utc=pub,
                                        snippet=(row.get("HEADLINE") or row.get("CATEGORYNAME") or None),
                                        timestamp_precision="exact",
                                        source_event_id=nid or None,
                                        hinted_isins=[sec.isin],
                                        match_method="scrip_code",
                                        raw_payload={
                                            "scrip_cd": sec.bse_scrip_code,
                                            "category": row.get("CATEGORYNAME"),
                                            "subcategory": row.get("SUBCATNAME"),
                                            "attachment": att or None,
                                        },
                                    )
                                )
                            if len(rows) < 50:
                                break
                        except Exception as exc:
                            errors.append(f"{sec.primary_ticker}: {type(exc).__name__}: {exc}")
                            break
                        time.sleep(0.3)

        if not items and errors:
            raise RuntimeError(" | ".join(errors[:5]))
        return items


class NSEFilingsAdapter(BaseNewsAdapter):
    """Fetches official NSE corporate announcements with Akamai/session cookie warmup."""

    source_id = "nse_filings"

    def fetch(
        self,
        securities: list[Security],
        days_back: int = 90,
        **kwargs,
    ) -> list[RawNewsItem]:
        items: list[RawNewsItem] = []
        to_d = date.today()
        from_d = to_d - timedelta(days=days_back)
        errors: list[str] = []

        with httpx.Client(headers=NSE_HEADERS, timeout=20.0, follow_redirects=True) as client:
            # Cookie warmup on NSE homepage
            try:
                client.get("https://www.nseindia.com/")
                time.sleep(0.6)
            except Exception:
                pass

            for sec in securities:
                if not sec.nse_symbol:
                    continue
                params = {
                    "index": "equities",
                    "symbol": sec.nse_symbol,
                    "from_date": from_d.strftime("%d-%m-%Y"),
                    "to_date": to_d.strftime("%d-%m-%Y"),
                }
                try:
                    resp = client.get(NSE_API, params=params)
                    resp.raise_for_status()
                    rows = resp.json()
                    if not isinstance(rows, list):
                        continue
                    for row in rows:
                        desc = (row.get("desc") or "").strip()
                        att_text = (row.get("attchmntText") or "").strip()
                        title = f"{desc}: {att_text[:180]}" if desc and att_text else (desc or att_text)
                        if not title:
                            continue
                        pub = _parse_nse_dt(row.get("an_dt") or row.get("sort_date")) or datetime.now(timezone.utc)
                        att_file = (row.get("attchmntFile") or "").strip()
                        seq_id = str(row.get("seq_id") or "")
                        url = att_file if att_file.startswith("http") else ""
                        items.append(
                            RawNewsItem(
                                source_id=self.source_id,
                                publisher_name="NSE India",
                                title=title[:400],
                                canonical_url=url,
                                published_at_utc=pub,
                                snippet=att_text[:1500] if att_text else None,
                                timestamp_precision="exact",
                                source_event_id=seq_id or None,
                                hinted_isins=[sec.isin],
                                match_method="scrip_code",
                                raw_payload={
                                    "symbol": sec.nse_symbol,
                                    "desc": desc,
                                    "attachment": att_file or None,
                                },
                            )
                        )
                except Exception as exc:
                    errors.append(f"{sec.primary_ticker}: {type(exc).__name__}: {exc}")
                time.sleep(0.4)

        if not items and errors:
            raise RuntimeError(" | ".join(errors[:5]))
        return items
