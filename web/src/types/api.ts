export type PrecisionMode = 'all' | 'exact' | 'date_only';
export type NewsClassification = 'follows_news' | 'priced_in' | 'overnight_gap' | 'mixed' | null;
export type SourceTier = 'A' | 'B' | 'C' | 'D';
export type SentimentLabel = 'positive' | 'negative' | 'neutral';

export interface CarPoint {
  day: number;
  mean: number | null;
  se: number | null;
  ci_low: number | null;
  ci_high: number | null;
  n: number;
}

export interface IntradayPoint {
  hour: number;
  mean: number | null;
  se: number | null;
  ci_low: number | null;
  ci_high: number | null;
  n: number;
}

export interface CarEventCounts {
  positive: number;
  negative: number;
  neutral: number;
  total: number;
}

export interface DailyCarSeries {
  precision?: PrecisionMode;
  window_days: number[];
  positive: CarPoint[];
  negative: CarPoint[];
  neutral: CarPoint[];
  event_counts: CarEventCounts;
}

export interface IntradayCarSeries {
  window_hours: number[];
  positive: IntradayPoint[];
  negative: IntradayPoint[];
  neutral: IntradayPoint[];
  event_counts: CarEventCounts;
  note?: string | null;
}

export interface TickerScore {
  ticker: string;
  company_name?: string | null;
  sector?: string | null;
  tier?: number | null;
  classification: NewsClassification;
  score: number | null;
  car_pre_m5_0: number | null;
  car_post_0_p5: number | null;
  t_stat: number | null;
  p_value: number | null;
  n_events: number;
  latest_close?: number | null;
}

export interface PublisherEdge {
  source_id: string;
  publisher_name: string;
  trust_tier: SourceTier | string;
  n_events: number;
  avg_abs_car_post: number | null;
  pos_neg_spread: number | null;
  hit_rate: number | null;
  avg_lead_minutes: number | null;
  edge_score: number | null;
}

export interface ModelComparison {
  model_name: string;
  model_version: string | null;
  n_events: number;
  spearman_ic: number | null;
  p_value: number | null;
  hit_rate: number | null;
  pos_neg_car_spread: number | null;
  learned_weight: number | null;
  oos_ic: number | null;
  oos_r2: number | null;
}

export interface ModelSummary {
  best_model: string | null;
  learned_weights: Record<string, number> | null;
  models: ModelComparison[];
}

export interface HealthResponse {
  status: 'ok' | 'degraded';
  generated_at_utc: string;
  databases: {
    news_db: {
      ok: boolean;
      counts: {
        sources: number;
        news_events: number;
        news_events_exact: number;
        news_events_date_only: number;
        news_event_tickers: number;
        news_sentiment: number;
        ingestion_runs: number;
        ingestion_dlq: number;
      };
      sentiment_models: Array<{
        model_name: string;
        model_version: string;
        count: number;
      }>;
    };
    market_db: {
      ok: boolean;
      counts: {
        securities: number;
        securities_nifty50: number;
        price_bars_1d: number;
        price_bars_1h: number;
        delivery_pct_rows: number;
        attention_metrics: number;
      };
    };
  };
  analytics: {
    ready: boolean;
    files: {
      proof_overview: boolean;
      model_weights: boolean;
      publishers: boolean;
    };
    ticker_files_count: number;
  };
  last_fetch_utc: string | null;
  stale_feeds: Array<{
    source_id: string;
    source_name: string;
    trust_tier: string;
    last_status: string | null;
    last_fetch_utc: string | null;
    hours_since_fetch: number | null;
    total_ingested: number;
    total_errors: number;
    reason: string;
  }>;
  warnings: string[];
}

export interface ProofOverviewResponse {
  status: 'ready' | 'warming_up';
  generated_at_utc: string | null;
  totals: {
    events_total: number;
    relevant_events: number;
    exact_events: number;
    date_only_events: number;
    official_filings: number;
    sources_active: number;
    securities_count: number;
    years_ohlcv: number | null;
    ohlcv_start_date: string | null;
    ohlcv_end_date: string | null;
    sentiment_scored_count: number;
  };
  aggregate_car: DailyCarSeries | null;
  top_news_followers: TickerScore[];
  top_priced_in: TickerScore[];
  publishers: PublisherEdge[];
  model_summary: ModelSummary | null;
  note?: string | null;
}

export interface TickerItem {
  ticker: string;
  nse_symbol: string | null;
  bse_scrip_code: string | null;
  isin: string;
  company_name: string;
  sector: string | null;
  industry: string | null;
  tier: number;
  exchange: string;
  benchmark_ticker: string | null;
  latest_close: number | null;
  latest_adj_close: number | null;
  latest_bar_date: string | null;
  change_1d_pct: number | null;
  delivery_pct: number | null;
  delivery_date: string | null;
  news_count: number;
  news_relevant_count: number;
  exact_news_count: number;
  filing_count: number;
  last_news_utc: string | null;
  news_following_score: number | null;
  news_classification: NewsClassification;
  car_post_0_p5: number | null;
  t_stat: number | null;
}

export interface TickersResponse {
  count: number;
  items: TickerItem[];
}

export interface SentimentChannelBucket {
  score: number | null;
  n_events: number;
  effective_weight: number | null;
  latest_event_utc: string | null;
}

export interface PriceSeriesPoint {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  adj_close: number | null;
  volume: number | null;
  delivery_pct: number | null;
}

export interface AttentionPoint {
  date: string;
  value: number;
  zscore: number | null;
}

export interface TickerOverviewResponse {
  security: {
    ticker: string;
    nse_symbol: string | null;
    bse_scrip_code: string | null;
    isin: string;
    company_name: string;
    sector: string | null;
    industry: string | null;
    tier: number;
    exchange: string;
    benchmark_ticker: string | null;
  };
  latest: {
    close: number | null;
    adj_close: number | null;
    bar_date: string | null;
    change_1d_pct: number | null;
    volume: number | null;
    delivery_pct: number | null;
    delivery_date: string | null;
    wiki_views: number | null;
    wiki_date: string | null;
    wiki_zscore: number | null;
  };
  price_series: PriceSeriesPoint[];
  delivery_series: Array<{ date: string; delivery_pct: number | null }>;
  attention_series: AttentionPoint[];
  sentiment_channels: {
    status: 'ready' | 'warming_up' | string;
    half_life_days: number | null;
    filing_tier_a: SentimentChannelBucket | null;
    media_tier_b: SentimentChannelBucket | null;
    social_tier_c: SentimentChannelBucket | null;
    by_model: Record<string, SentimentChannelBucket | Record<string, unknown>> | null;
  };
  news_following: TickerScore | null;
  news_summary: {
    total: number;
    relevant: number;
    exact: number;
    date_only: number;
    filings_tier_a: number;
    media_tier_b: number;
    social_tier_c: number;
    last_event_utc: string | null;
  };
}

export interface PerModelSentiment {
  model_version: string | null;
  label: SentimentLabel | string;
  score: number | null;
  confidence: number | null;
  scored_at_utc: string | null;
}

export interface NewsItem {
  event_id: string;
  source_id: string;
  source_name: string;
  source_type: string;
  trust_tier: SourceTier | string;
  publisher_name: string;
  title: string;
  snippet: string | null;
  canonical_url: string;
  published_at_utc: string;
  session_date: string;
  session_bucket: string;
  timestamp_precision: 'exact' | 'date_only' | string;
  coverage_count: number;
  is_duplicate: boolean;
  is_relevant: boolean | null;
  relevance_score: number | null;
  materiality: number | null;
  event_type: string | null;
  match_method: string | null;
  is_primary: boolean;
  sentiment: Record<string, PerModelSentiment>;
  primary_sentiment_label: SentimentLabel | string | null;
  primary_sentiment_score: number | null;
}

export interface TickerNewsResponse {
  ticker: string;
  total: number;
  limit: number;
  offset: number;
  sentiment_status: 'ready' | 'warming_up';
  items: NewsItem[];
}

export interface EventStudyResponse {
  ticker: string;
  status: 'ready' | 'warming_up';
  generated_at_utc: string | null;
  precision: PrecisionMode;
  news_following: TickerScore | null;
  daily_car: DailyCarSeries | null;
  intraday_car: IntradayCarSeries | null;
  by_source_tier: Record<string, DailyCarSeries | null> | null;
  by_event_type: Record<string, DailyCarSeries | null> | null;
  model_comparison: ModelComparison[];
  learned_weights: Record<string, number> | null;
  best_model: string | null;
}
