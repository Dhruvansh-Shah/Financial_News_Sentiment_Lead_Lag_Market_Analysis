"""Strict, fast, zero-token multi-ticker entity matcher keyed by ISIN."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from src.core.models import Security


@dataclass(frozen=True)
class EntityMatch:
    isin: str
    ticker: str
    match_method: str
    match_term: str
    is_primary: bool


class EntityMatcher:
    """Matches headlines/snippets to one or more securities using compiled word-boundary regexes."""

    def __init__(self, securities: Iterable[Security]):
        self.securities = list(securities)
        self.by_isin: dict[str, Security] = {s.isin: s for s in self.securities}
        self.by_ticker: dict[str, Security] = {}
        self.by_bse_code: dict[str, Security] = {}
        self._compiled: list[tuple[Security, list[tuple[str, re.Pattern[str]]], list[re.Pattern[str]]]] = []

        for sec in self.securities:
            self.by_ticker[sec.primary_ticker.upper()] = sec
            if sec.nse_symbol:
                self.by_ticker[sec.nse_symbol.upper()] = sec
            if sec.bse_scrip_code:
                self.by_bse_code[str(sec.bse_scrip_code).strip()] = sec

            raw_aliases = list(sec.aliases or [])
            if sec.company_name and sec.company_name not in raw_aliases:
                raw_aliases.append(sec.company_name)
            # Sort longest first so "Tata Motors" matches cleanly before shorter variants
            raw_aliases = sorted({a.strip() for a in raw_aliases if a and a.strip()}, key=len, reverse=True)

            alias_patterns: list[tuple[str, re.Pattern[str]]] = []
            for alias in raw_aliases:
                # Case-sensitive for ALL-CAPS symbols/acronyms (TCS, ITC, SBI, RELIANCE, WIPRO)
                # so ordinary English words like "reliance on" never trigger a match.
                flags = 0 if (alias.isupper() and any(ch.isalpha() for ch in alias)) else re.IGNORECASE
                pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", flags)
                alias_patterns.append((alias, pat))

            exclude_patterns = [
                re.compile(rf"(?<![A-Za-z0-9]){re.escape(ex.strip())}(?![A-Za-z0-9])", re.IGNORECASE)
                for ex in (sec.exclude_terms or []) if ex and ex.strip()
            ]
            self._compiled.append((sec, alias_patterns, exclude_patterns))

    def match(
        self,
        title: str,
        snippet: str | None = None,
        hinted_isins: Iterable[str] = (),
        hinted_tickers: Iterable[str] = (),
        hinted_method: str | None = None,
    ) -> list[EntityMatch]:
        matches: dict[str, EntityMatch] = {}
        full_text = f"{title} {snippet or ''}"

        # 1. Explicit hints (e.g., BSE scrip code, NSE symbol from filing, dataset ticker column)
        for isin in hinted_isins:
            sec = self.by_isin.get(isin)
            if sec:
                matches[sec.isin] = EntityMatch(
                    isin=sec.isin,
                    ticker=sec.primary_ticker,
                    match_method=hinted_method or "scrip_code",
                    match_term=isin,
                    is_primary=True,
                )

        for tok in hinted_tickers:
            key = str(tok).strip().upper()
            sec = self.by_ticker.get(key) or self.by_bse_code.get(key)
            if sec and sec.isin not in matches:
                matches[sec.isin] = EntityMatch(
                    isin=sec.isin,
                    ticker=sec.primary_ticker,
                    match_method=hinted_method or "query_target",
                    match_term=tok,
                    is_primary=True,
                )

        # 2. Text alias scan across ALL securities in the universe (reverse matching!)
        for sec, alias_patterns, exclude_patterns in self._compiled:
            if sec.isin in matches:
                continue
            if any(ep.search(full_text) for ep in exclude_patterns):
                continue
            # Check title first (primary=True), then snippet (primary=False)
            hit_term = None
            is_primary = False
            for term, pat in alias_patterns:
                if pat.search(title):
                    hit_term = term
                    is_primary = True
                    break
            if hit_term is None and snippet:
                for term, pat in alias_patterns:
                    if pat.search(snippet):
                        hit_term = term
                        is_primary = False
                        break
            if hit_term is not None:
                matches[sec.isin] = EntityMatch(
                    isin=sec.isin,
                    ticker=sec.primary_ticker,
                    match_method="alias_exact",
                    match_term=hit_term,
                    is_primary=is_primary,
                )

        return list(matches.values())
