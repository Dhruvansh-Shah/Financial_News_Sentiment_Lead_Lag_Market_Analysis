"""Local zero-API-cost financial sentiment scorers (MPS with CPU fallback).

Models are stored and returned SEPARATELY — never blended with hardcoded weights:
  1. ``finbert``          (``ProsusAI/finbert``)
  2. ``finbert_india``    (``Vansh180/FinBERT-India-v1``, graceful skip if unavailable)
  3. ``loughran_mcdonald`` (``v2024``, strict regex word tokenization stripping punctuation)
"""

from __future__ import annotations

import html
import logging
import math
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

logger = logging.getLogger(__name__)

VALID_LABELS = ("positive", "negative", "neutral")

# Canonical model identifiers matching news_sentiment (model_name, model_version)
FINBERT_NAME = "finbert"
FINBERT_VERSION = "ProsusAI/finbert"

FINBERT_INDIA_NAME = "finbert_india"
FINBERT_INDIA_VERSION = "Vansh180/FinBERT-India-v1"

LM_NAME = "loughran_mcdonald"
LM_VERSION = "v2024"

# Strict ASCII word tokenizer (strips all punctuation, digits, symbols)
_WORD_RE = re.compile(r"[A-Za-z]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_MISSING_STRINGS = frozenset({"", "nan", "none", "null", "n/a", "na"})


@dataclass(frozen=True)
class SentimentResult:
    """Single model sentiment output for one event."""

    model_name: str
    model_version: str
    score: float  # signed continuous in [-1.0, +1.0]
    label: str  # "positive" | "negative" | "neutral"
    confidence: float  # finite in [0.0, 1.0]


def _clamp_finite(value: float, lo: float, hi: float, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return max(lo, min(hi, v))


def clean_text(value: object) -> str:
    """Safely normalize arbitrary text/NaN/None into clean plain text."""
    if value is None:
        return ""
    if isinstance(value, float):
        if math.isnan(value) or not math.isfinite(value):
            return ""
        return str(value)
    if not isinstance(value, str):
        # Catch numpy/pandas scalars safely without hard-requiring pandas
        try:
            if math.isnan(value):  # type: ignore[arg-type]
                return ""
        except Exception:
            pass
        text = str(value)
    else:
        text = value

    if text.strip().lower() in _MISSING_STRINGS:
        return ""
    text = html.unescape(text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def build_event_text(title: object, snippet: object = None, max_chars: int = 1800) -> str:
    """Combine event title and optional snippet cleanly without duplication."""
    t = clean_text(title)
    s = clean_text(snippet)
    if not t and not s:
        return ""
    if not s:
        return t[:max_chars]
    if not t:
        return s[:max_chars]
    t_low = t.lower()
    s_low = s.lower()
    if s_low in t_low:
        return t[:max_chars]
    if t_low in s_low:
        return s[:max_chars]
    sep = " " if t[-1] in ".!?:;" else ". "
    return f"{t}{sep}{s}"[:max_chars]


def tokenize_words(text: object) -> list[str]:
    """Regex word tokenizer that strips ALL punctuation, numbers, and symbols."""
    cleaned = clean_text(text)
    if not cleaned:
        return []
    return _WORD_RE.findall(cleaned.lower())


def get_best_device(preferred: str | None = None) -> str:
    """Select MPS on Apple Silicon if available, else CUDA, else CPU."""
    import torch

    if preferred is not None:
        pref = preferred.strip().lower()
        if pref == "mps":
            if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                return "mps"
            logger.warning("MPS requested but unavailable; falling back to CPU.")
            return "cpu"
        if pref == "cuda":
            if torch.cuda.is_available():
                return "cuda"
            logger.warning("CUDA requested but unavailable; falling back to CPU.")
            return "cpu"
        if pref == "cpu":
            return "cpu"
        raise ValueError(f"Unsupported device {preferred!r}; choose 'mps', 'cuda', or 'cpu'.")

    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _neutral_result(model_name: str, model_version: str) -> SentimentResult:
    return SentimentResult(
        model_name=model_name,
        model_version=model_version,
        score=0.0,
        label="neutral",
        confidence=0.0,
    )


def _normalize_label(raw_label: str) -> str:
    lbl = str(raw_label).strip().lower()
    if "pos" in lbl or lbl == "bullish":
        return "positive"
    if "neg" in lbl or lbl == "bearish":
        return "negative"
    if "neu" in lbl:
        return "neutral"
    return lbl


class LoughranMcDonaldScorer:
    """Loughran-McDonald financial sentiment lexicon with strict regex tokenization."""

    model_name = LM_NAME
    model_version = LM_VERSION

    def __init__(self) -> None:
        self.positive_words: frozenset[str] = frozenset()
        self.negative_words: frozenset[str] = frozenset()
        self._load_lexicon()

    def _load_lexicon(self) -> None:
        import csv
        import os

        import pysentiment2 as ps

        csv_path = os.path.join(os.path.dirname(ps.__file__), "static", "LM.csv")
        pos_words: set[str] = set()
        neg_words: set[str] = set()

        if os.path.exists(csv_path):
            # Read exact unstemmed word forms directly from the bundled LM dictionary CSV
            # so regex word tokenization matches real inflections (e.g. "profits"/"losses"/"gained").
            with open(csv_path, "r", encoding="utf-8", errors="replace") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    word = (row.get("Word") or "").strip().lower()
                    if not word or not word.isalpha():
                        continue
                    try:
                        is_pos = int(row.get("Positive") or 0) > 0
                        is_neg = int(row.get("Negative") or 0) > 0
                    except ValueError:
                        continue
                    if is_pos:
                        pos_words.add(word)
                    if is_neg:
                        neg_words.add(word)
        else:
            # Fallback to pysentiment2.LM sets if static CSV layout changes
            lm = ps.LM()
            pos_raw = getattr(lm, "_posset", None) or set()
            neg_raw = getattr(lm, "_negset", None) or set()
            pos_words = {w.strip().lower() for w in pos_raw if w and w.strip().isalpha()}
            neg_words = {w.strip().lower() for w in neg_raw if w and w.strip().isalpha()}

        if not pos_words or not neg_words:
            raise RuntimeError("Could not load positive/negative word sets from Loughran-McDonald dictionary")

        self.positive_words = frozenset(pos_words)
        self.negative_words = frozenset(neg_words)
        logger.info(
            "Loaded Loughran-McDonald lexicon (%s): %d positive, %d negative words.",
            self.model_version,
            len(self.positive_words),
            len(self.negative_words),
        )

    @property
    def is_available(self) -> bool:
        return bool(self.positive_words and self.negative_words)

    def score_text(self, text: object) -> SentimentResult:
        tokens = tokenize_words(text)
        if not tokens:
            return _neutral_result(self.model_name, self.model_version)

        pos_hits = 0
        neg_hits = 0
        pos_set = self.positive_words
        neg_set = self.negative_words
        for tok in tokens:
            if tok in pos_set:
                pos_hits += 1
            elif tok in neg_set:
                neg_hits += 1

        total_hits = pos_hits + neg_hits
        if total_hits == 0:
            return _neutral_result(self.model_name, self.model_version)

        polarity = _clamp_finite((pos_hits - neg_hits) / total_hits, -1.0, 1.0)
        if polarity > 0.0:
            label = "positive"
        elif polarity < 0.0:
            label = "negative"
        else:
            label = "neutral"

        # Scale confidence by both directional agreement and matched term evidence
        evidence_factor = min(1.0, math.sqrt(total_hits / 4.0))
        confidence = _clamp_finite(abs(polarity) * evidence_factor, 0.0, 1.0)

        return SentimentResult(
            model_name=self.model_name,
            model_version=self.model_version,
            score=round(polarity, 6),
            label=label,
            confidence=round(confidence, 6),
        )

    def score_batch(self, texts: Sequence[object], batch_size: int = 1024) -> list[SentimentResult]:
        del batch_size  # kept for uniform scorer interface
        return [self.score_text(t) for t in texts]


class TransformerSentimentScorer:
    """Batched HuggingFace sequence-classification scorer with MPS/CPU fallback."""

    def __init__(
        self,
        model_name: str,
        model_version: str,
        *,
        device: str | None = None,
        max_length: int = 256,
        local_files_only: bool = False,
        fallback_label_map: dict[int, str] | None = None,
    ) -> None:
        self.model_name = model_name
        self.model_version = model_version
        self.device = get_best_device(device)
        self.max_length = max_length
        self.local_files_only = local_files_only
        self._fallback_label_map = fallback_label_map

        self._torch = None
        self._tokenizer = None
        self._model = None
        self._pos_idx: int | None = None
        self._neg_idx: int | None = None
        self._neu_idx: int | None = None
        self._idx_to_label: dict[int, str] = {}
        self.available = False
        self.load_error: str | None = None

        self._load()

    def _load(self) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self._torch = torch
        try:
            tokenizer = AutoTokenizer.from_pretrained(
                self.model_version,
                local_files_only=self.local_files_only,
            )
            model = AutoModelForSequenceClassification.from_pretrained(
                self.model_version,
                local_files_only=self.local_files_only,
            )
        except Exception as exc:
            self.available = False
            self.load_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "Failed to load model %s (%s): %s",
                self.model_name,
                self.model_version,
                self.load_error,
            )
            return

        # Resolve id2label mapping dynamically and safely
        id2label_raw = getattr(model.config, "id2label", None) or {}
        idx_map: dict[int, str] = {}
        for k, v in id2label_raw.items():
            try:
                idx = int(k)
            except (TypeError, ValueError):
                continue
            norm = _normalize_label(v)
            if norm in VALID_LABELS:
                idx_map[idx] = norm

        if set(idx_map.values()) != set(VALID_LABELS):
            if self._fallback_label_map and set(self._fallback_label_map.values()) == set(VALID_LABELS):
                logger.warning(
                    "Model %s id2label=%r did not resolve cleanly; using explicit fallback %r.",
                    self.model_version,
                    id2label_raw,
                    self._fallback_label_map,
                )
                idx_map = dict(self._fallback_label_map)
            else:
                self.available = False
                self.load_error = f"Unrecognized id2label mapping: {id2label_raw!r}"
                logger.warning("Model %s unusable: %s", self.model_version, self.load_error)
                return

        self._idx_to_label = idx_map
        for idx, lbl in idx_map.items():
            if lbl == "positive":
                self._pos_idx = idx
            elif lbl == "negative":
                self._neg_idx = idx
            elif lbl == "neutral":
                self._neu_idx = idx

        model.eval()
        try:
            model.to(self.device)
        except Exception as exc:
            logger.warning(
                "Moving %s to %s failed (%s); falling back to CPU.",
                self.model_version,
                self.device,
                exc,
            )
            self.device = "cpu"
            model.to("cpu")

        self._tokenizer = tokenizer
        self._model = model
        self.available = True
        logger.info(
            "Loaded %s (%s) on device=%s label_map=%s",
            self.model_name,
            self.model_version,
            self.device,
            self._idx_to_label,
        )

    @property
    def is_available(self) -> bool:
        return self.available

    def _run_forward(self, batch_texts: list[str]) -> list[SentimentResult]:
        assert self._torch is not None and self._tokenizer is not None and self._model is not None
        assert self._pos_idx is not None and self._neg_idx is not None and self._neu_idx is not None
        torch = self._torch

        def _infer_on_current_device() -> "torch.Tensor":
            enc = self._tokenizer(
                batch_texts,
                padding=True,
                truncation=True,
                max_length=self.max_length,
                return_tensors="pt",
            )
            enc = {k: v.to(self.device) for k, v in enc.items()}
            with torch.inference_mode():
                logits = self._model(**enc).logits
                probs = torch.softmax(logits.float(), dim=-1)
            return probs.detach().cpu()

        try:
            probs = _infer_on_current_device()
        except Exception as exc:
            if self.device != "cpu":
                logger.warning(
                    "Inference error on %s for %s (%s); permanently falling back to CPU.",
                    self.device,
                    self.model_name,
                    exc,
                )
                self.device = "cpu"
                self._model.to("cpu")
                probs = _infer_on_current_device()
            else:
                raise

        results: list[SentimentResult] = []
        probs_list = probs.tolist()
        for row in probs_list:
            p_pos = _clamp_finite(row[self._pos_idx], 0.0, 1.0)
            p_neg = _clamp_finite(row[self._neg_idx], 0.0, 1.0)
            p_neu = _clamp_finite(row[self._neu_idx], 0.0, 1.0)
            total = p_pos + p_neg + p_neu
            if total <= 0.0 or not math.isfinite(total):
                results.append(_neutral_result(self.model_name, self.model_version))
                continue
            p_pos /= total
            p_neg /= total
            p_neu /= total

            score = _clamp_finite(p_pos - p_neg, -1.0, 1.0)
            if p_pos >= p_neg and p_pos >= p_neu:
                label, conf = "positive", p_pos
            elif p_neg >= p_pos and p_neg >= p_neu:
                label, conf = "negative", p_neg
            else:
                label, conf = "neutral", p_neu

            results.append(
                SentimentResult(
                    model_name=self.model_name,
                    model_version=self.model_version,
                    score=round(score, 6),
                    label=label,
                    confidence=round(_clamp_finite(conf, 0.0, 1.0), 6),
                )
            )
        return results

    def score_text(self, text: object) -> SentimentResult:
        return self.score_batch([text], batch_size=1)[0]

    def score_batch(
        self,
        texts: Sequence[object],
        batch_size: int = 64,
    ) -> list[SentimentResult]:
        if not self.available:
            raise RuntimeError(f"Model {self.model_name} ({self.model_version}) is unavailable: {self.load_error}")
        n = len(texts)
        if n == 0:
            return []

        results: list[SentimentResult] = [_neutral_result(self.model_name, self.model_version)] * n
        valid_items: list[tuple[int, str]] = []
        for idx, raw in enumerate(texts):
            cleaned = clean_text(raw)
            if cleaned:
                valid_items.append((idx, cleaned))

        if not valid_items:
            return results

        # Sort by character length to minimize padding inside transformer batches
        valid_items.sort(key=lambda item: len(item[1]))

        bs = max(1, int(batch_size))
        for start in range(0, len(valid_items), bs):
            chunk = valid_items[start : start + bs]
            chunk_texts = [t for _, t in chunk]
            chunk_res = self._run_forward(chunk_texts)
            for (orig_idx, _), res in zip(chunk, chunk_res):
                results[orig_idx] = res

        return results


def build_scorer(
    model_name: str,
    *,
    device: str | None = None,
    max_length: int = 256,
    local_files_only: bool = False,
):
    """Factory creating one standalone sentiment scorer by canonical model_name."""
    key = model_name.strip().lower()
    if key == FINBERT_NAME:
        return TransformerSentimentScorer(
            FINBERT_NAME,
            FINBERT_VERSION,
            device=device,
            max_length=max_length,
            local_files_only=local_files_only,
        )
    if key == FINBERT_INDIA_NAME:
        return TransformerSentimentScorer(
            FINBERT_INDIA_NAME,
            FINBERT_INDIA_VERSION,
            device=device,
            max_length=max_length,
            local_files_only=local_files_only,
        )
    if key == LM_NAME:
        return LoughranMcDonaldScorer()
    raise ValueError(
        f"Unknown sentiment model {model_name!r}; expected one of "
        f"{(FINBERT_NAME, FINBERT_INDIA_NAME, LM_NAME)}"
    )


def build_all_scorers(
    model_names: Iterable[str] = (LM_NAME, FINBERT_NAME, FINBERT_INDIA_NAME),
    *,
    device: str | None = None,
    max_length: int = 256,
) -> list:
    """Instantiate all requested scorers, gracefully skipping unavailable downloads."""
    scorers = []
    for name in model_names:
        try:
            scorer = build_scorer(name, device=device, max_length=max_length)
            if getattr(scorer, "is_available", False):
                scorers.append(scorer)
            else:
                logger.warning(
                    "Skipping unavailable model %s (reason: %s)",
                    name,
                    getattr(scorer, "load_error", "unknown"),
                )
        except Exception as exc:
            logger.warning("Skipping model %s due to initialization error: %s", name, exc)
    return scorers
