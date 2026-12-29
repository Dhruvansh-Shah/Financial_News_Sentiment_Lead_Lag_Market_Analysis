import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  Flame,
  Info,
  ShieldCheck,
} from 'lucide-react';
import { fetchEventStudy, fetchTickerOverview } from '../lib/api';
import type {
  DailyCarSeries,
  EventStudyResponse,
  PrecisionMode,
  TickerOverviewResponse,
} from '../types/api';
import {
  classificationMeta,
  formatCarPct,
  formatEventType,
  formatINR,
  formatInt,
  formatPValue,
  formatPct,
  formatStat,
  isFiniteNum,
  shortTicker,
} from '../lib/format';
import { CarChart } from './CarChart';
import { PriceOverlayChart } from './PriceOverlayChart';
import { ModelTransparencyPanel } from './ModelTransparencyPanel';
import { NewsTimeline } from './NewsTimeline';

interface StockDeepDiveViewProps {
  ticker: string;
  onBack: () => void;
}

export function StockDeepDiveView({ ticker, onBack }: StockDeepDiveViewProps) {
  const [overview, setOverview] = useState<TickerOverviewResponse | null>(null);
  const [study, setStudy] = useState<EventStudyResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Interactive Event Study controls
  const [horizon, setHorizon] = useState<'daily' | 'intraday'>('daily');
  const [precision, setPrecision] = useState<PrecisionMode>('all');
  const [showBands, setShowBands] = useState(true);
  const [selectedEventType, setSelectedEventType] = useState<string>('');
  const [selectedTier, setSelectedTier] = useState<string>('');

  useEffect(() => {
    setSelectedEventType('');
    setSelectedTier('');
  }, [ticker]);

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    setError(null);
    fetchTickerOverview(ticker, 365, ac.signal)
      .then((data) => setOverview(data))
      .catch((err) => {
        if ((err as Error).name === 'AbortError') return;
        setError((err as Error).message || `Could not load ${ticker}`);
      })
      .finally(() => setLoading(false));
    return () => ac.abort();
  }, [ticker]);

  useEffect(() => {
    const ac = new AbortController();
    fetchEventStudy(
      ticker,
      {
        precision: horizon === 'intraday' ? 'exact' : precision,
        event_type: selectedEventType || undefined,
      },
      ac.signal,
    )
      .then((data) => setStudy(data))
      .catch((err) => {
        if ((err as Error).name === 'AbortError') return;
        setStudy(null);
      });
    return () => ac.abort();
  }, [ticker, precision, horizon, selectedEventType]);

  // Select active daily CAR series (optionally narrowed by source_tier or event_type)
  const activeDailyCar = useMemo<DailyCarSeries | null>(() => {
    if (!study) return null;
    if (selectedTier && study.by_source_tier && study.by_source_tier[selectedTier]) {
      return study.by_source_tier[selectedTier];
    }
    if (selectedEventType && study.by_event_type && study.by_event_type[selectedEventType]) {
      return study.by_event_type[selectedEventType];
    }
    return study.daily_car;
  }, [study, selectedTier, selectedEventType]);

  const availableEventTypes = useMemo(() => {
    if (!study?.by_event_type) return [];
    return Object.keys(study.by_event_type).filter(Boolean);
  }, [study]);

  const availableTiers = useMemo(() => {
    if (!study?.by_source_tier) return [];
    return ['A', 'B', 'C'].filter((t) => Boolean(study.by_source_tier?.[t]));
  }, [study]);

  const nf = study?.news_following || overview?.news_following || null;
  const cls = classificationMeta(nf?.classification);
  const wikiZ = overview?.latest.wiki_zscore ?? null;
  const wikiSpike = isFiniteNum(wikiZ) && wikiZ >= 1.5;

  // Derived spread at t+5 (or +12h)
  const spreadStat = useMemo(() => {
    if (horizon === 'daily' && activeDailyCar) {
      const p = activeDailyCar.positive.find((pt) => pt.day === 5)?.mean;
      const n = activeDailyCar.negative.find((pt) => pt.day === 5)?.mean;
      return isFiniteNum(p) && isFiniteNum(n) ? p - n : null;
    }
    if (horizon === 'intraday' && study?.intraday_car) {
      const lastH = Math.max(...study.intraday_car.window_hours, 0);
      const p = study.intraday_car.positive.find((pt) => pt.hour === lastH)?.mean;
      const n = study.intraday_car.negative.find((pt) => pt.hour === lastH)?.mean;
      return isFiniteNum(p) && isFiniteNum(n) ? p - n : null;
    }
    return null;
  }, [horizon, activeDailyCar, study]);

  return (
    <div>
      <button type="button" className="back-btn" onClick={onBack}>
        <ArrowLeft size={14} />
        Back to Proof Overview
      </button>

      {error && (
        <div className="notice-banner">
          <AlertTriangle size={15} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>{error}</span>
        </div>
      )}

      {/* Ticker Header */}
      <header className="ticker-header" aria-label={`${ticker} Header`}>
        <div className="ticker-title-group">
          <div className="ticker-symbol-row">
            <h1 className="ticker-symbol">{shortTicker(ticker)}</h1>
            <span className={`badge badge-lg ${cls.badgeClass}`}>
              <ShieldCheck size={13} />
              {cls.label}
            </span>
            {wikiSpike && (
              <span className="badge badge-social badge-lg mono">
                <Flame size={13} />
                Buzz +{wikiZ!.toFixed(1)}σ
              </span>
            )}
          </div>
          <div className="ticker-company">
            {loading ? 'Loading security profile…' : overview?.security.company_name || ticker}
          </div>
          <div className="ticker-meta-row mono">
            {overview?.security.exchange && <span>{overview.security.exchange}</span>}
            {overview?.security.sector && <span>· {overview.security.sector}</span>}
            {overview?.security.isin && <span>· {overview.security.isin}</span>}
            {overview?.security.bse_scrip_code && (
              <span>· BSE {overview.security.bse_scrip_code}</span>
            )}
          </div>
        </div>

        <div className="ticker-metrics-strip">
          <div className="hero-metric">
            <span className="hero-metric-label">Close (INR)</span>
            <span className="hero-metric-val">{formatINR(overview?.latest.close)}</span>
            <span
              className={`hero-metric-sub ${
                isFiniteNum(overview?.latest.change_1d_pct) && overview!.latest.change_1d_pct! > 0
                  ? 'text-pos'
                  : isFiniteNum(overview?.latest.change_1d_pct) &&
                      overview!.latest.change_1d_pct! < 0
                    ? 'text-neg'
                    : 'text-muted'
              }`}
            >
              {formatPct(overview?.latest.change_1d_pct)} 1D
            </span>
          </div>

          <div className="hero-metric">
            <span className="hero-metric-label">NSE Delivery</span>
            <span className="hero-metric-val text-accent">
              {isFiniteNum(overview?.latest.delivery_pct)
                ? `${overview!.latest.delivery_pct!.toFixed(1)}%`
                : '—'}
            </span>
            <span className="hero-metric-sub text-muted">
              {overview?.latest.delivery_date || 'Latest session'}
            </span>
          </div>

          <div className="hero-metric">
            <span className="hero-metric-label">Wiki Buzz</span>
            <span
              className={`hero-metric-val ${
                wikiSpike ? 'text-accent' : ''
              }`}
            >
              {isFiniteNum(wikiZ) ? `${wikiZ > 0 ? '+' : ''}${wikiZ.toFixed(1)}σ` : '—'}
            </span>
            <span className="hero-metric-sub text-muted">
              {isFiniteNum(overview?.latest.wiki_views)
                ? `${formatInt(overview!.latest.wiki_views)} views`
                : 'Retail attention'}
            </span>
          </div>

          <div className="hero-metric">
            <span className="hero-metric-label">Verified Events</span>
            <span className="hero-metric-val">
              {formatInt(overview?.news_summary.relevant ?? null)}
            </span>
            <span className="hero-metric-sub text-muted">
              {overview
                ? `${overview.news_summary.exact} exact · ${overview.news_summary.filings_tier_a} Tier A`
                : 'Loading…'}
            </span>
          </div>
        </div>
      </header>

      {/* Main Two-Column Terminal Grid */}
      <div className="terminal-grid">
        {/* Left Primary Analytical Column */}
        <div className="terminal-col">
          <section className="panel-elevated" aria-label="Pre vs Post News CAR Chart">
            <div className="panel-header" style={{ marginBottom: 12 }}>
              <div>
                <h2 className="panel-title">
                  Pre- vs Post-News CAR Event Study
                  {spreadStat !== null && (
                    <span className="badge badge-pos mono">
                      Spread {formatCarPct(spreadStat)}
                    </span>
                  )}
                </h2>
                <p className="panel-subtitle">
                  {horizon === 'intraday'
                    ? 'Hourly abnormal returns [-6h, +12h] — strictly exact-timestamp events only'
                    : 'Daily abnormal returns [t−5, t+5] vs NIFTY 50 market model (alpha/beta on [t−120, t−10])'}
                </p>
              </div>
              <div className="control-group">
                <div className="segmented" role="tablist" aria-label="Chart horizon">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={horizon === 'daily'}
                    className={`seg-btn ${horizon === 'daily' ? 'active' : ''}`}
                    onClick={() => setHorizon('daily')}
                  >
                    Daily t−5..t+5
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={horizon === 'intraday'}
                    className={`seg-btn ${horizon === 'intraday' ? 'active' : ''}`}
                    onClick={() => setHorizon('intraday')}
                  >
                    1h Intraday
                  </button>
                </div>
              </div>
            </div>

            {/* Precision, CI & Tier Controls */}
            <div className="control-bar">
              <div className="control-group">
                {horizon === 'daily' && (
                  <div className="segmented" role="tablist" aria-label="Timestamp precision">
                    {(
                      [
                        { key: 'all', label: 'All Historical' },
                        { key: 'exact', label: 'Exact Only' },
                        { key: 'date_only', label: 'Date Only (T+1)' },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.key}
                        type="button"
                        role="tab"
                        aria-selected={precision === opt.key}
                        className={`seg-btn ${precision === opt.key ? 'active' : ''}`}
                        onClick={() => setPrecision(opt.key)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                )}

                <button
                  type="button"
                  className={`filter-chip ${showBands ? 'active' : ''}`}
                  onClick={() => setShowBands((v) => !v)}
                >
                  95% CI Bands
                </button>
              </div>

              {horizon === 'daily' && availableTiers.length > 0 && (
                <div className="chip-row" aria-label="Source tier breakdown">
                  <button
                    type="button"
                    className={`filter-chip ${selectedTier === '' ? 'active' : ''}`}
                    onClick={() => setSelectedTier('')}
                  >
                    All Tiers
                  </button>
                  {availableTiers.map((t) => (
                    <button
                      key={t}
                      type="button"
                      className={`filter-chip ${selectedTier === t ? 'active' : ''}`}
                      onClick={() => {
                        setSelectedTier(selectedTier === t ? '' : t);
                        setSelectedEventType('');
                      }}
                    >
                      Tier {t}
                    </button>
                  ))}
                </div>
              )}
            </div>

            {horizon === 'daily' && availableEventTypes.length > 0 && (
              <div className="chip-row" style={{ marginBottom: 12 }} aria-label="Event type filters">
                <button
                  type="button"
                  className={`filter-chip ${selectedEventType === '' ? 'active' : ''}`}
                  onClick={() => setSelectedEventType('')}
                >
                  All Event Types
                </button>
                {availableEventTypes.slice(0, 8).map((et) => (
                  <button
                    key={et}
                    type="button"
                    className={`filter-chip ${selectedEventType === et ? 'active' : ''}`}
                    onClick={() => {
                      setSelectedEventType(selectedEventType === et ? '' : et);
                      setSelectedTier('');
                    }}
                  >
                    {formatEventType(et)}
                  </button>
                ))}
              </div>
            )}

            {horizon === 'intraday' && study?.intraday_car?.note && (
              <div className="notice-banner info">
                <Info size={14} style={{ flexShrink: 0, marginTop: 1 }} />
                <span>{study.intraday_car.note}</span>
              </div>
            )}

            <div className="chart-legend-inline" style={{ marginBottom: 8 }}>
              <span className="legend-item">
                <span className="legend-swatch" style={{ background: 'var(--pos)' }} />
                Positive (
                {horizon === 'daily'
                  ? activeDailyCar?.event_counts.positive ?? 0
                  : study?.intraday_car?.event_counts.positive ?? 0}
                )
              </span>
              <span className="legend-item">
                <span className="legend-swatch" style={{ background: 'var(--neg)' }} />
                Negative (
                {horizon === 'daily'
                  ? activeDailyCar?.event_counts.negative ?? 0
                  : study?.intraday_car?.event_counts.negative ?? 0}
                )
              </span>
              <span className="legend-item">
                <span className="legend-swatch" style={{ background: 'var(--neu)' }} />
                Neutral (
                {horizon === 'daily'
                  ? activeDailyCar?.event_counts.neutral ?? 0
                  : study?.intraday_car?.event_counts.neutral ?? 0}
                )
              </span>
            </div>

            <CarChart
              mode={horizon}
              daily={activeDailyCar}
              intraday={study?.intraday_car}
              showBands={showBands}
              height="md"
              emptyTitle={
                horizon === 'intraday'
                  ? 'No 1h intraday CAR overlap yet'
                  : (study?.status === 'warming_up' || (activeDailyCar?.event_counts.total ?? 0) === 0)
                    ? 'Event study is warming up'
                    : 'Insufficient events for this filter'
              }
              emptyDescription={
                horizon === 'intraday'
                  ? 'Intraday 1h event studies strictly require exact-timestamp events overlapping hourly OHLCV bars (date_only rows are excluded to prevent lookahead).'
                  : 'Once the event-study worker publishes outputs/analytics/tickers/' +
                    ticker +
                    '.json, interactive CAR curves will render here.'
              }
            />

            <div className="car-summary-strip">
              <div className="car-kpi">
                <span className="car-kpi-label">Post-News CAR[0,+5]</span>
                <span
                  className={`car-kpi-val ${
                    isFiniteNum(nf?.car_post_0_p5) && nf!.car_post_0_p5! > 0
                      ? 'text-pos'
                      : isFiniteNum(nf?.car_post_0_p5) && nf!.car_post_0_p5! < 0
                        ? 'text-neg'
                        : 'text-secondary'
                  }`}
                >
                  {formatCarPct(nf?.car_post_0_p5)}
                </span>
              </div>
              <div className="car-kpi">
                <span className="car-kpi-label">Pre-News CAR[−5,0]</span>
                <span className="car-kpi-val text-secondary">
                  {formatCarPct(nf?.car_pre_m5_0)}
                </span>
              </div>
              <div className="car-kpi">
                <span className="car-kpi-label">t-stat / p-value</span>
                <span className="car-kpi-val">
                  {isFiniteNum(nf?.t_stat) ? formatStat(nf!.t_stat, 2) : '—'}{' '}
                  <span className="text-muted" style={{ fontSize: 11 }}>
                    ({formatPValue(nf?.p_value)})
                  </span>
                </span>
              </div>
              <div className="car-kpi">
                <span className="car-kpi-label">Score / n</span>
                <span className="car-kpi-val text-accent">
                  {isFiniteNum(nf?.score) ? formatStat(nf!.score, 2) : '—'}{' '}
                  <span className="text-muted" style={{ fontSize: 11 }}>
                    n={nf?.n_events ?? 0}
                  </span>
                </span>
              </div>
            </div>
          </section>

          <PriceOverlayChart
            priceSeries={overview?.price_series ?? []}
            attentionSeries={overview?.attention_series ?? []}
          />
        </div>

        {/* Right Contextual Rail */}
        <aside className="terminal-col">
          <ModelTransparencyPanel
            models={study?.model_comparison ?? []}
            learnedWeights={study?.learned_weights ?? null}
            bestModel={study?.best_model ?? null}
            channels={
              overview?.sentiment_channels ?? {
                status: 'warming_up',
                half_life_days: null,
                filing_tier_a: null,
                media_tier_b: null,
                social_tier_c: null,
              }
            }
          />

          <div className="panel">
            <h3 className="panel-title" style={{ marginBottom: 8 }}>
              <Info size={14} className="text-accent" />
              Zero-Lookahead Guardrails
            </h3>
            <ul
              style={{
                margin: 0,
                paddingLeft: 18,
                fontSize: 12.5,
                color: 'var(--text-secondary)',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
              }}
            >
              <li>
                OLS market-model α/β estimated strictly on <code className="mono">[t−120, t−10]</code>.
              </li>
              <li>
                Returns use split-safe <code className="mono">adj_close</code> log returns vs{' '}
                <code className="mono">^NSEI</code> (Sensex pre-2007).
              </li>
              <li>
                <code className="mono">after_hours</code> filings map to the next NSE trading session.
              </li>
              <li>
                <code className="mono">date_only</code> archives evaluate conservatively from T+1 and
                never enter 1h intraday charts.
              </li>
            </ul>
          </div>
        </aside>
      </div>

      {/* Full-Width Verified News Timeline */}
      <div className="section-block">
        <NewsTimeline ticker={ticker} availableEventTypes={availableEventTypes} />
      </div>
    </div>
  );
}
