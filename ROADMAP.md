# Production Architecture Roadmap & TODOs

## 1. News Ingestion & Entity/Context Layer
- [ ] **AI Context & Relevance Checking (1.3):** Add an API-router-backed LLM classification step (e.g., OpenRouter) to verify whether a headline is actually *about* the matched ticker as a material financial event vs. an incidental mention (e.g., "Apple" fruit vs. AAPL, or passing listicle mentions).
- [ ] **Live News Architecture (1.4):** Replace static Kaggle CSV ingestion with a unified news ingestion pipeline (e.g., Polygon/Benzinga/Finnhub/SEC EDGAR/RSS) supporting historical backfill + streaming, deduplication (syndicated reprints), and exact publication timestamps (market-hours vs. after-hours alignment).

## 2. Sentiment Analysis Engine
- [ ] **Replace Arbitrary `0.70 / 0.30` Weights (4.3):** Backtest FinBERT vs. Loughran-McDonald weights (or learn optimal blending via Ridge/Logistic/XGBoost meta-learner on out-of-sample forward returns).
- [ ] **Time-Decay & Volume Weighting (4.3):** Replace the flat daily mean in `notebook_02` with exponential time-decay weighting (so fresher/pre-market news carries higher weight than stale news) and novelty/surprise scoring (abnormal news volume vs. 30-day baseline).
- [ ] **Self-Learning / Adaptive Feedback Loop (4.3):** Build an online/periodic retraining pipeline that logs realized post-news abnormal returns (alpha) and updates calibration/lexicon weights via walk-forward cross-validation (avoiding overfitting to noise).

## 3. Granger Causality & Lead-Lag Econometrics
- [ ] **Bidirectional Granger Testing (2.1):** Test both `X → Y` and `Y → X` (and cross-ticker `sentiment_i → return_j` + `return_i → return_j`) to distinguish true leaders from bidirectional feedback loops.
- [ ] **Multiple-Testing Correction (2.2):** Apply Benjamini-Hochberg FDR (or Bonferroni) across all $N \times \text{MAXLAG}$ tests instead of raw `p < 0.05`.
- [ ] **Rolling / Sliding-Window Lead-Lag (2.4):** Replace the static full-sample `sum(k * corr(k))` in `notebook_03` with a rolling-window lead-lag estimator (with peak-lag or weighted-positive-lag scoring, plus market/sector factor neutralization so market-wide beta isn't mistaken for stock-to-stock lead-lag).

## 4. Network Graph & Signal Generation
- [ ] **Directed Weighted Graph (3.1):** Upgrade `nx.Graph()` in `notebook_04` to `nx.DiGraph()` where edge `i → j` represents `i` leading `j`, using PageRank / HITS (Hub & Authority scores) and net outflow.
- [ ] **Deterministic Clustering & Continuous Roles (3.2, 3.3):** Set `random_state` (or switch to Leiden / Spectral / Hierarchical clustering) and expose continuous leadership scores alongside discrete labels.

## 5. Production Infrastructure & Testing
- [ ] **Modular Python Package:** Extract notebook logic into `src/` modules with config management, structured logging, and Airflow/Prefect/Dagster orchestration.
- [ ] **Test Suite:** Populate `tests/` (`unit`, `integration`, `backtest`, `stress`, `performance`).
