# Test Suite Architecture (Future Roadmap)

> **Note for AI Agents & Contributors:**
> This project is actively evolving toward a production-grade quantitative architecture.
> Do **not** skip testing when implementing new modules. Every production module must have coverage across the categories below.

## Test Categories

1. **`tests/unit/` — Unit & Function Integrity Tests**
   - Pure-function tests for sentiment scoring, time-decay weighting, lag/CCF math, FDR correction, and graph centrality/outflow calculations.
   - Edge cases: empty headlines, NaN/missing trading days, zero-variance return series, single-partition graphs.

2. **`tests/integration/` — Pipeline & Contract Tests**
   - End-to-end schema and data-contract checks between stages (`raw_prices` → `raw_news` → `sentiment_daily` → `lead_lag_matrix` / `granger_results` → `cluster_assignments`).
   - API / frontend JSON payload validation and determinism checks (e.g., seeded Louvain / Leiden).

3. **`tests/backtest/` — Walk-Forward & Statistical Integrity Tests**
   - Strict out-of-sample walk-forward validation (no lookahead bias / data leakage).
   - Transaction cost, slippage, and turnover sensitivity checks.
   - Multiple-testing correction (Benjamini-Hochberg FDR) verification.

4. **`tests/stress/` — Stress & Regime-Shift Tests**
   - Market crash regimes (e.g., 2020 COVID shock, high-volatility earnings days, news-drought periods).
   - Corrupted/malformed news feeds, rate-limited APIs, and stale data handling.

5. **`tests/performance/` — Performance & Scale Benchmarks**
   - Throughput benchmarks for FinBERT/LLM inference (articles/sec), Granger/VAR computation across $N$ tickers ($O(N^2)$ scaling), and memory footprint.
