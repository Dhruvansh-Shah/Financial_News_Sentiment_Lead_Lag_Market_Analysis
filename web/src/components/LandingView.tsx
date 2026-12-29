import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpDown,
  ChevronRight,
  Info,
  Sparkles,
  TrendingUp,
  Zap,
} from 'lucide-react';
import { fetchProofOverview } from '../lib/api';
import type {
  HealthResponse,
  PrecisionMode,
  ProofOverviewResponse,
  TickerItem,
  TickerScore,
} from '../types/api';
import {
  classificationMeta,
  formatCarPct,
  formatCompactNumber,
  formatINR,
  formatInt,
  formatPct,
  formatStat,
  isFiniteNum,
  shortTicker,
} from '../lib/format';
import { SearchBar } from './SearchBar';
import { CarChart } from './CarChart';

interface LandingViewProps {
  tickers: TickerItem[];
  health: HealthResponse | null;
  tickersLoading: boolean;
  onSelectTicker: (ticker: string) => void;
}

type SortKey = 'news_relevant_count' | 'latest_close' | 'delivery_pct' | 'car_post_0_p5' | 'change_1d_pct';

function EdgeRow({
  item,
  onSelect,
  tone,
}: {
  item: TickerScore;
  onSelect: (ticker: string) => void;
  tone: 'pos' | 'neg';
}) {
  const cls = classificationMeta(item.classification);
  return (
    <button type="button" className="ticker-edge-row" onClick={() => onSelect(item.ticker)}>
      <div className="edge-row-left">
        <div className="edge-row-top">
          <span className="edge-row-symbol">{shortTicker(item.ticker)}</span>
          <span className={`badge ${cls.badgeClass}`}>{cls.short}</span>
        </div>
        <span className="edge-row-sub">
          {item.company_name || item.sector || 'NIFTY 50'}
          {item.n_events > 0 ? ` · ${item.n_events} events` : ''}
        </span>
      </div>
      <div className="edge-row-right">
        <span className={`edge-row-val ${tone === 'pos' ? 'text-pos' : 'text-neg'}`}>
          {formatCarPct(item.car_post_0_p5)}
        </span>
        <span className="edge-row-meta">
          pre {formatCarPct(item.car_pre_m5_0)}
          {isFiniteNum(item.t_stat) ? ` · t=${formatStat(item.t_stat, 1)}` : ''}
        </span>
      </div>
    </button>
  );
}

export function LandingView({
  tickers,
  health,
  tickersLoading,
  onSelectTicker,
}: LandingViewProps) {
  const [precision, setPrecision] = useState<PrecisionMode>('all');
  const [proof, setProof] = useState<ProofOverviewResponse | null>(null);
  const [proofLoading, setProofLoading] = useState(true);
  const [proofError, setProofError] = useState<string | null>(null);
  const [showBands, setShowBands] = useState(true);

  const [sectorFilter, setSectorFilter] = useState('');
  const [classFilter, setClassFilter] = useState('');
  const [sortKey, setSortKey] = useState<SortKey>('news_relevant_count');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');

  useEffect(() => {
    const ac = new AbortController();
    setProofLoading(true);
    setProofError(null);
    fetchProofOverview(precision, ac.signal)
      .then((data) => setProof(data))
      .catch((err) => {
        if ((err as Error).name === 'AbortError') return;
        setProofError((err as Error).message || 'Could not reach proof overview endpoint.');
      })
      .finally(() => setProofLoading(false));
    return () => ac.abort();
  }, [precision]);

  const sectors = useMemo(() => {
    return Array.from(
      new Set(tickers.map((t) => t.sector).filter((s): s is string => Boolean(s))),
    ).sort();
  }, [tickers]);

  const filteredTickers = useMemo(() => {
    const list = tickers.filter((t) => {
      if (sectorFilter && t.sector !== sectorFilter) return false;
      if (classFilter && t.news_classification !== classFilter) return false;
      return true;
    });
    return [...list].sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      const aNum = isFiniteNum(av) ? av : -Infinity;
      const bNum = isFiniteNum(bv) ? bv : -Infinity;
      return sortDir === 'desc' ? bNum - aNum : aNum - bNum;
    });
  }, [tickers, sectorFilter, classFilter, sortKey, sortDir]);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) setSortDir((d) => (d === 'desc' ? 'asc' : 'desc'));
    else {
      setSortKey(key);
      setSortDir('desc');
    }
  };

  // Real totals from proof overview, falling back to live DB counts from /api/health
  const totals = proof?.totals;
  const totalEvents =
    totals?.events_total ?? health?.databases.news_db.counts.news_events ?? null;
  const officialFilings = totals?.official_filings ?? null;
  const yearsOhlcv = totals?.years_ohlcv ?? null;
  const securitiesCount =
    totals?.securities_count ?? health?.databases.market_db.counts.securities_nifty50 ?? null;
  const scoredCount =
    totals?.sentiment_scored_count ?? health?.databases.news_db.counts.news_sentiment ?? null;

  // Quick-pick chips drawn from real leaders or highest-news tickers
  const quickPicks = useMemo(() => {
    if (proof && proof.top_news_followers.length > 0) {
      return proof.top_news_followers.slice(0, 5).map((t) => ({
        ticker: t.ticker,
        hint: formatCarPct(t.car_post_0_p5, 1),
        tone: 'pos' as const,
      }));
    }
    return [...tickers]
      .sort((a, b) => (b.news_relevant_count ?? 0) - (a.news_relevant_count ?? 0))
      .slice(0, 5)
      .map((t) => ({
        ticker: t.ticker,
        hint: `${t.news_relevant_count} ev`,
        tone: 'neu' as const,
      }));
  }, [proof, tickers]);

  // Pos-Neg CAR spread at t+5 for the hero proof badge
  const heroSpread = useMemo(() => {
    const agg = proof?.aggregate_car;
    if (!agg) return null;
    const p = agg.positive.find((pt) => pt.day === 5)?.mean;
    const n = agg.negative.find((pt) => pt.day === 5)?.mean;
    if (!isFiniteNum(p) || !isFiniteNum(n)) return null;
    return p - n;
  }, [proof]);

  return (
    <div>
      {/* 1. Proof-First Hero */}
      <section className="hero" aria-label="Lead-Lag India Overview">
        <div className="hero-eyebrow">
          <Sparkles size={12} />
          Live NSE · BSE Empirical Proof
        </div>
        <h1 className="hero-title">
          Institutions paid $25k/yr to see this.{' '}
          <span className="hero-highlight">You see the proof free.</span>
        </h1>
        <p className="hero-subtitle">
          Measure whether Indian NIFTY 50 stocks actually drift after verified NSE/BSE corporate
          news — or were already priced in before the headline hit. Zero lookahead, split-adjusted,
          source-linked.
        </p>

        <SearchBar tickers={tickers} onSelect={onSelectTicker} />

        {quickPicks.length > 0 && (
          <div className="quick-picks">
            <span className="quick-picks-label">
              {proof && proof.top_news_followers.length > 0 ? 'Top drift:' : 'Most covered:'}
            </span>
            {quickPicks.map((qp) => (
              <button
                key={qp.ticker}
                type="button"
                className="quick-chip"
                onClick={() => onSelectTicker(qp.ticker)}
              >
                <span style={{ color: 'var(--text-primary)', fontWeight: 600 }}>
                  {shortTicker(qp.ticker)}
                </span>
                <span className={qp.tone === 'pos' ? 'text-pos' : 'text-muted'}>{qp.hint}</span>
              </button>
            ))}
          </div>
        )}
      </section>

      {/* 2. Aggregate Proof Chart */}
      <section className="panel-elevated" style={{ marginTop: 10 }} aria-label="Aggregate CAR Proof Chart">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">
              Aggregate Post-News Drift (CAR t−5 → t+5)
              {heroSpread !== null && (
                <span className="badge badge-pos mono">
                  Pos−Neg Spread {formatCarPct(heroSpread)}
                </span>
              )}
            </h2>
            <p className="panel-subtitle">
              Market-model Cumulative Abnormal Returns across verified NSE/BSE events (OLS estimated strictly on [t−120, t−10])
            </p>
          </div>
          <div className="control-group">
            <button
              type="button"
              className={`filter-chip ${showBands ? 'active' : ''}`}
              onClick={() => setShowBands((v) => !v)}
            >
              95% CI
            </button>
            <div className="segmented" role="tablist" aria-label="Timestamp precision">
              {(
                [
                  { key: 'all', label: 'All Events' },
                  { key: 'exact', label: 'Exact TS' },
                  { key: 'date_only', label: 'Date Only' },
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
          </div>
        </div>

        <div className="chart-legend-inline" style={{ marginBottom: 8 }}>
          <span className="legend-item">
            <span className="legend-swatch" style={{ background: 'var(--pos)' }} />
            Positive news ({proof?.aggregate_car?.event_counts.positive ?? 0})
          </span>
          <span className="legend-item">
            <span className="legend-swatch" style={{ background: 'var(--neg)' }} />
            Negative news ({proof?.aggregate_car?.event_counts.negative ?? 0})
          </span>
          <span className="legend-item">
            <span className="legend-swatch" style={{ background: 'var(--neu)' }} />
            Neutral ({proof?.aggregate_car?.event_counts.neutral ?? 0})
          </span>
        </div>

        {proofError && (
          <div className="notice-banner">
            <AlertTriangle size={15} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>
              Backend API unreachable ({proofError}). Ensure FastAPI is running on{' '}
              <code className="mono">http://localhost:8000</code> or set{' '}
              <code className="mono">VITE_API_BASE</code>.
            </span>
          </div>
        )}

        {proofLoading ? (
          <div className="skeleton" style={{ height: 340, width: '100%' }} />
        ) : (
          <CarChart
            mode="daily"
            daily={proof?.aggregate_car}
            showBands={showBands}
            height="lg"
            emptyTitle={
              proof?.status === 'warming_up'
                ? 'Aggregate proof curve is warming up'
                : 'No aggregate CAR points for this filter'
            }
            emptyDescription={
              proof?.note ||
              'Once sentiment scoring and event-study analytics write outputs/analytics/proof_overview.json, the real Pos/Neg/Neu CAR curve appears here automatically.'
            }
          />
        )}
      </section>

      {/* 3. Verified Scale Stats */}
      <section className="stats-strip" aria-label="Verified Platform Scale">
        <div className="stat-card">
          <span className="stat-label">Verified Events</span>
          <span className="stat-value">{formatCompactNumber(totalEvents)}</span>
          <span className="stat-hint">
            {totals && isFiniteNum(totals.exact_events)
              ? `${formatCompactNumber(totals.exact_events)} exact-timestamp`
              : scoredCount !== null
                ? `${formatCompactNumber(scoredCount)} sentiment rows`
                : 'Live news.db count'}
          </span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Historical OHLCV</span>
          <span className="stat-value">
            {isFiniteNum(yearsOhlcv) ? `${yearsOhlcv.toFixed(0)} yrs` : '—'}
          </span>
          <span className="stat-hint">
            {totals?.ohlcv_start_date
              ? `${totals.ohlcv_start_date.slice(0, 4)}–${(totals.ohlcv_end_date || '').slice(0, 4)} split-adjusted`
              : 'NIFTY 50 + Sensex backfill'}
          </span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Official Filings</span>
          <span className="stat-value">{formatCompactNumber(officialFilings)}</span>
          <span className="stat-hint">Tier A NSE / BSE disclosures</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Tracked Universe</span>
          <span className="stat-value">{formatInt(securitiesCount)}</span>
          <span className="stat-hint">
            {totals && isFiniteNum(totals.sources_active)
              ? `${totals.sources_active} active feeds`
              : 'NIFTY 50 constituents'}
          </span>
        </div>
      </section>

      {/* 4. Top News Followers vs Priced-In Warnings */}
      <section className="section-block two-col-equal" aria-label="News-Following Leaders and Priced-In Warnings">
        <div className="panel">
          <div className="panel-header" style={{ marginBottom: 12 }}>
            <div>
              <h2 className="panel-title">
                <TrendingUp size={15} className="text-pos" />
                Top News-Following Stocks
              </h2>
              <p className="panel-subtitle">Strongest post-news CAR[0,+5] continuation drift</p>
            </div>
          </div>
          {proof && proof.top_news_followers.length > 0 ? (
            <div className="ticker-edge-list">
              {proof.top_news_followers.slice(0, 6).map((item) => (
                <EdgeRow key={item.ticker} item={item} onSelect={onSelectTicker} tone="pos" />
              ))}
            </div>
          ) : (
            <div className="state-box" style={{ padding: '24px 16px' }}>
              <Info size={18} className="text-muted" />
              <p className="state-desc">
                News-following rankings appear here once per-ticker event studies finish computing.
              </p>
            </div>
          )}
        </div>

        <div className="panel">
          <div className="panel-header" style={{ marginBottom: 12 }}>
            <div>
              <h2 className="panel-title">
                <AlertTriangle size={15} className="text-neg" />
                Already Priced-In Warnings
              </h2>
              <p className="panel-subtitle">Moved before announcement, stalled or faded after</p>
            </div>
          </div>
          {proof && proof.top_priced_in.length > 0 ? (
            <div className="ticker-edge-list">
              {proof.top_priced_in.slice(0, 6).map((item) => (
                <EdgeRow key={item.ticker} item={item} onSelect={onSelectTicker} tone="neg" />
              ))}
            </div>
          ) : (
            <div className="state-box" style={{ padding: '24px 16px' }}>
              <Info size={18} className="text-muted" />
              <p className="state-desc">
                Priced-in leak warnings appear here once pre- vs post-news CAR windows are scored.
              </p>
            </div>
          )}
        </div>
      </section>

      {/* 5. Publisher Speed & Edge Leaderboard */}
      <section className="section-block panel" aria-label="Publisher Speed and Edge Leaderboard">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">
              <Zap size={15} className="text-warn" />
              Publisher Speed &amp; Edge Leaderboard
            </h2>
            <p className="panel-subtitle">
              Ranked by post-publication Pos−Neg CAR spread, directional hit rate, and lead time (minimum event threshold applied)
            </p>
          </div>
        </div>

        {!proof || proof.publishers.length === 0 ? (
          <div className="state-box" style={{ padding: '26px 16px' }}>
            <Info size={18} className="text-muted" />
            <p className="state-title">Publisher leaderboard warming up</p>
            <p className="state-desc">
              Waiting for <code className="mono">outputs/analytics/publishers.json</code> from the
              event-study pipeline.
            </p>
          </div>
        ) : (
          <>
            <div className="table-wrap desktop-table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Publisher</th>
                    <th>Tier</th>
                    <th className="num">Events</th>
                    <th className="num">Pos−Neg Spread</th>
                    <th className="num">Hit Rate</th>
                    <th className="num">Avg Lead</th>
                    <th className="num">Edge Score</th>
                  </tr>
                </thead>
                <tbody>
                  {proof.publishers.slice(0, 12).map((pub, idx) => {
                    const tierCode = ['A', 'B', 'C', 'D'].includes(pub.trust_tier)
                      ? pub.trust_tier
                      : 'D';
                    return (
                      <tr key={pub.source_id || pub.publisher_name}>
                        <td className="mono text-muted">{idx + 1}</td>
                        <td style={{ fontWeight: 500 }}>{pub.publisher_name}</td>
                        <td>
                          <span className={`tier-badge tier-${tierCode}`}>TIER {tierCode}</span>
                        </td>
                        <td className="num">{formatInt(pub.n_events)}</td>
                        <td
                          className={`num ${
                            isFiniteNum(pub.pos_neg_spread) && pub.pos_neg_spread > 0
                              ? 'text-pos'
                              : isFiniteNum(pub.pos_neg_spread) && pub.pos_neg_spread < 0
                                ? 'text-neg'
                                : ''
                          }`}
                        >
                          {formatCarPct(pub.pos_neg_spread)}
                        </td>
                        <td className="num">
                          {formatPct(pub.hit_rate, { signed: false, isDecimal: true, digits: 1 })}
                        </td>
                        <td className="num text-secondary">
                          {isFiniteNum(pub.avg_lead_minutes)
                            ? `${pub.avg_lead_minutes > 0 ? '+' : ''}${Math.round(pub.avg_lead_minutes)}m`
                            : '—'}
                        </td>
                        <td className="num text-accent">{formatStat(pub.edge_score, 2)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="mobile-card-list">
              {proof.publishers.slice(0, 10).map((pub, idx) => {
                const tierCode = ['A', 'B', 'C', 'D'].includes(pub.trust_tier)
                  ? pub.trust_tier
                  : 'D';
                return (
                  <div key={pub.source_id || pub.publisher_name} className="mobile-row-card">
                    <div className="mobile-row-head">
                      <span style={{ fontWeight: 600 }}>
                        <span className="mono text-muted" style={{ marginRight: 6 }}>
                          #{idx + 1}
                        </span>
                        {pub.publisher_name}
                      </span>
                      <span className={`tier-badge tier-${tierCode}`}>TIER {tierCode}</span>
                    </div>
                    <div className="mobile-row-grid">
                      <div>
                        <div className="mobile-kv-label">Spread</div>
                        <div className="mobile-kv-val text-pos">
                          {formatCarPct(pub.pos_neg_spread)}
                        </div>
                      </div>
                      <div>
                        <div className="mobile-kv-label">Hit Rate</div>
                        <div className="mobile-kv-val">
                          {formatPct(pub.hit_rate, { signed: false, isDecimal: true, digits: 1 })}
                        </div>
                      </div>
                      <div>
                        <div className="mobile-kv-label">Events</div>
                        <div className="mobile-kv-val">{formatInt(pub.n_events)}</div>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </section>

      {/* 6. NIFTY 50 Universe Screener */}
      <section className="section-block panel" aria-label="NIFTY 50 Universe Screener">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">NIFTY 50 Screener</h2>
            <p className="panel-subtitle">
              Click any stock to open its interactive CAR event study &amp; source-verified news timeline
            </p>
          </div>
          <div className="control-group">
            <select
              className="filter-select"
              value={sectorFilter}
              onChange={(e) => setSectorFilter(e.target.value)}
              aria-label="Filter by sector"
            >
              <option value="">All Sectors</option>
              {sectors.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <select
              className="filter-select"
              value={classFilter}
              onChange={(e) => setClassFilter(e.target.value)}
              aria-label="Filter by news-following label"
            >
              <option value="">All Regimes</option>
              <option value="follows_news">Follows News</option>
              <option value="priced_in">Already Priced In</option>
              <option value="overnight_gap">Gap Move</option>
              <option value="mixed">Mixed</option>
            </select>
          </div>
        </div>

        {tickersLoading ? (
          <div className="skeleton" style={{ height: 220, width: '100%' }} />
        ) : filteredTickers.length === 0 ? (
          <div className="state-box" style={{ padding: '24px 16px' }}>
            <p className="state-desc">No stocks matched your current filters.</p>
          </div>
        ) : (
          <>
            <div className="table-wrap desktop-table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Stock</th>
                    <th>Sector</th>
                    <th className="num sortable" onClick={() => toggleSort('latest_close')}>
                      Close <ArrowUpDown size={11} style={{ verticalAlign: 'middle' }} />
                    </th>
                    <th className="num sortable" onClick={() => toggleSort('change_1d_pct')}>
                      1D <ArrowUpDown size={11} style={{ verticalAlign: 'middle' }} />
                    </th>
                    <th className="num sortable" onClick={() => toggleSort('delivery_pct')}>
                      Delivery % <ArrowUpDown size={11} style={{ verticalAlign: 'middle' }} />
                    </th>
                    <th className="num sortable" onClick={() => toggleSort('news_relevant_count')}>
                      Events <ArrowUpDown size={11} style={{ verticalAlign: 'middle' }} />
                    </th>
                    <th>News-Following</th>
                    <th className="num sortable" onClick={() => toggleSort('car_post_0_p5')}>
                      CAR[0,+5] <ArrowUpDown size={11} style={{ verticalAlign: 'middle' }} />
                    </th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {filteredTickers.map((t) => {
                    const cls = classificationMeta(t.news_classification);
                    return (
                      <tr
                        key={t.ticker}
                        className="clickable"
                        onClick={() => onSelectTicker(t.ticker)}
                      >
                        <td>
                          <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                            {shortTicker(t.ticker)}
                          </div>
                          <div style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
                            {t.company_name}
                          </div>
                        </td>
                        <td className="text-secondary" style={{ fontSize: 12 }}>
                          {t.sector || '—'}
                        </td>
                        <td className="num">{formatINR(t.latest_close)}</td>
                        <td
                          className={`num ${
                            isFiniteNum(t.change_1d_pct) && t.change_1d_pct > 0
                              ? 'text-pos'
                              : isFiniteNum(t.change_1d_pct) && t.change_1d_pct < 0
                                ? 'text-neg'
                                : 'text-muted'
                          }`}
                        >
                          {formatPct(t.change_1d_pct)}
                        </td>
                        <td className="num text-accent">
                          {isFiniteNum(t.delivery_pct) ? `${t.delivery_pct.toFixed(1)}%` : '—'}
                        </td>
                        <td className="num">{formatInt(t.news_relevant_count)}</td>
                        <td>
                          <span className={`badge ${cls.badgeClass}`}>{cls.label}</span>
                        </td>
                        <td
                          className={`num ${
                            isFiniteNum(t.car_post_0_p5) && t.car_post_0_p5 > 0
                              ? 'text-pos'
                              : isFiniteNum(t.car_post_0_p5) && t.car_post_0_p5 < 0
                                ? 'text-neg'
                                : 'text-muted'
                          }`}
                        >
                          {formatCarPct(t.car_post_0_p5)}
                        </td>
                        <td className="num text-muted">
                          <ChevronRight size={15} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="mobile-card-list">
              {filteredTickers.map((t) => {
                const cls = classificationMeta(t.news_classification);
                return (
                  <button
                    key={t.ticker}
                    type="button"
                    className="mobile-row-card"
                    onClick={() => onSelectTicker(t.ticker)}
                  >
                    <div className="mobile-row-head">
                      <div>
                        <div className="mono" style={{ fontWeight: 700, fontSize: 14 }}>
                          {shortTicker(t.ticker)}
                        </div>
                        <div style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
                          {t.company_name}
                        </div>
                      </div>
                      <span className={`badge ${cls.badgeClass}`}>{cls.short}</span>
                    </div>
                    <div className="mobile-row-grid">
                      <div>
                        <div className="mobile-kv-label">Close</div>
                        <div className="mobile-kv-val">{formatINR(t.latest_close, 0)}</div>
                      </div>
                      <div>
                        <div className="mobile-kv-label">Delivery</div>
                        <div className="mobile-kv-val text-accent">
                          {isFiniteNum(t.delivery_pct) ? `${t.delivery_pct.toFixed(1)}%` : '—'}
                        </div>
                      </div>
                      <div>
                        <div className="mobile-kv-label">Events</div>
                        <div className="mobile-kv-val">{formatInt(t.news_relevant_count)}</div>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
