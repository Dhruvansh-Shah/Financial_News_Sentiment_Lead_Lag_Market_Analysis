"""URL canonicalization, deterministic hashing, and headline near-duplicate clustering."""

from __future__ import annotations

import hashlib
import re
from typing import Sequence
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from rapidfuzz import fuzz

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "utm_name", "fbclid", "gclid", "mc_cid", "mc_eid", "ref",
    "oc", "s", "t", "from", "ns_mchannel", "ns_source", "ns_campaign",
}

_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")
_WS_RE = re.compile(r"\s+")
_SUFFIX_RE = re.compile(
    r"\s+[-|–—]\s+(economic times|livemint|mint|business standard|moneycontrol|"
    r"cnbc-?tv18|ndtv profit|times now|reuters|bloomberg|financial express|"
    r"the hindu businessline|businessline|inc42|entrackr|finshots|yahoo finance|"
    r"cnbc|cnn|marketwatch|livemint\.com|the economic times).*$",
    re.IGNORECASE,
)


def canonicalize_url(raw_url: str) -> str:
    """Normalize URL by stripping fragments, tracking params, and trailing slashes."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    query_pairs = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    query_pairs.sort()
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((scheme, netloc, path, "", urlencode(query_pairs), ""))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_event_id(url_hash: str) -> str:
    return f"evt_{url_hash[:20]}"


def normalize_title(title: str) -> str:
    """Lowercase, strip publisher suffixes, punctuation, and collapse whitespace."""
    cleaned = _SUFFIX_RE.sub("", (title or "").strip())
    cleaned = cleaned.lower()
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned


def make_cluster_id(norm_title: str, session_date: str) -> str:
    return f"clu_{sha256_hex(f'{session_date}:{norm_title}')[:16]}"


def find_duplicate_cluster(
    norm_title: str,
    recent_clusters: Sequence[tuple[str, str]],
    threshold: float = 84.0,
) -> tuple[str | None, float]:
    """Check if normalized title matches an existing recent headline cluster.

    Returns (cluster_id, similarity_score) or (None, 0.0).
    """
    if not norm_title or len(norm_title) < 16:
        return None, 0.0
    best_cid: str | None = None
    best_score = 0.0
    for cid, existing_norm in recent_clusters:
        if not existing_norm:
            continue
        score = fuzz.token_set_ratio(norm_title, existing_norm)
        if score >= threshold and score > best_score:
            best_score = score
            best_cid = cid
    return best_cid, best_score
