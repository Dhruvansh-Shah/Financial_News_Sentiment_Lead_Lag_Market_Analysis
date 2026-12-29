import { useCallback, useEffect, useState } from 'react';
import { Clock, ExternalLink, FileText, Info, RefreshCw, ShieldCheck } from 'lucide-react';
import { fetchTickerNews } from '../lib/api';
import type { NewsItem } from '../types/api';
import {
  formatEventType,
  formatIstUtc,
  formatScore,
  formatSessionBucket,
  isFiniteNum,
  modelDisplayName,
  safeExternalUrl,
} from '../lib/format';

interface NewsTimelineProps {
  ticker: string;
  availableEventTypes?: string[];
}

const PAGE_SIZE = 20;

export function NewsTimeline({ ticker, availableEventTypes = [] }: NewsTimelineProps) {
  const [tier, setTier] = useState<'ALL' | 'A' | 'B' | 'C'>('ALL');
  const [sentiment, setSentiment] = useState<string>('');
  const [precision, setPrecision] = useState<string>('');
  const [eventType, setEventType] = useState<string>('');
  const [relevantOnly, setRelevantOnly] = useState(true);

  const [items, setItems] = useState<NewsItem[]>([]);
  const [total, setTotal] = useState(0);
  const [sentimentStatus, setSentimentStatus] = useState<'ready' | 'warming_up'>('warming_up');
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    async (offset: number, append: boolean, signal?: AbortSignal) => {
      if (append) setLoadingMore(true);
      else setLoading(true);
      setError(null);

      try {
        const res = await fetchTickerNews(
          ticker,
          {
            relevant_only: relevantOnly,
            source_tier: tier === 'ALL' ? undefined : tier,
            event_type: eventType || undefined,
            sentiment_label: sentiment || undefined,
            precision: precision || undefined,
            limit: PAGE_SIZE,
            offset,
          },
          signal,
        );
        setTotal(res.total);
        setSentimentStatus(res.sentiment_status);
        setItems((prev) => (append ? [...prev, ...res.items] : res.items));
      } catch (err) {
        if ((err as Error).name === 'AbortError') return;
        setError((err as Error).message || 'Failed to load verified news timeline.');
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [ticker, relevantOnly, tier, eventType, sentiment, precision],
  );

  useEffect(() => {
    const ac = new AbortController();
    load(0, false, ac.signal);
    return () => ac.abort();
  }, [load]);

  const discoveredEventTypes = Array.from(
    new Set([
      ...availableEventTypes,
      ...items.map((i) => i.event_type).filter((x): x is string => Boolean(x)),
    ]),
  );

  return (
    <section className="panel" aria-label="Source-Verified News Timeline">
      <div className="panel-header" style={{ marginBottom: 14 }}>
        <div>
          <h3 className="panel-title">
            <ShieldCheck size={16} className="text-pos" />
            Source-Verified News Timeline
            <span className="badge badge-neu mono">{total}</span>
          </h3>
          <p className="panel-subtitle">
            Every headline links directly to its canonical publisher source with IST/UTC session bucket and per-model scores
          </p>
        </div>
        <button
          type="button"
          className="filter-chip"
          onClick={() => load(0, false)}
          disabled={loading}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
        >
          <RefreshCw size={12} />
          Refresh
        </button>
      </div>

      {/* Tier Tabs */}
      <div className="control-bar">
        <div className="segmented" role="tablist" aria-label="Source trust tier">
          {(
            [
              { key: 'ALL', label: 'All Tiers' },
              { key: 'A', label: 'Tier A · Official Filings' },
              { key: 'B', label: 'Tier B · Wires' },
              { key: 'C', label: 'Tier C · Social' },
            ] as const
          ).map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={tier === tab.key}
              className={`seg-btn ${tier === tab.key ? 'active' : ''}`}
              onClick={() => setTier(tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="control-group">
          <div className="chip-row" aria-label="Sentiment filter">
            {(
              [
                { value: '', label: 'All', cls: '' },
                { value: 'positive', label: 'Positive', cls: 'pos' },
                { value: 'negative', label: 'Negative', cls: 'neg' },
                { value: 'neutral', label: 'Neutral', cls: '' },
              ] as const
            ).map((opt) => (
              <button
                key={opt.label}
                type="button"
                className={`filter-chip ${opt.cls} ${sentiment === opt.value ? 'active' : ''}`}
                onClick={() => setSentiment(opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <select
            className="filter-select"
            value={precision}
            onChange={(e) => setPrecision(e.target.value)}
            aria-label="Timestamp precision"
          >
            <option value="">All Timestamps</option>
            <option value="exact">Exact Only</option>
            <option value="date_only">Date Only</option>
          </select>

          {discoveredEventTypes.length > 0 && (
            <select
              className="filter-select"
              value={eventType}
              onChange={(e) => setEventType(e.target.value)}
              aria-label="Event type"
            >
              <option value="">All Event Types</option>
              {discoveredEventTypes.map((et) => (
                <option key={et} value={et}>
                  {formatEventType(et)}
                </option>
              ))}
            </select>
          )}

          <button
            type="button"
            className={`filter-chip ${relevantOnly ? 'active' : ''}`}
            onClick={() => setRelevantOnly((v) => !v)}
          >
            Relevant Only
          </button>
        </div>
      </div>

      {sentimentStatus === 'warming_up' && !loading && (
        <div className="notice-banner info">
          <Info size={15} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            Local sentiment scoring is still warming up for these events. Headlines, session buckets,
            and verified publisher links are live.
          </span>
        </div>
      )}

      {error && (
        <div className="notice-banner">
          <Info size={15} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="news-list">
          {[0, 1, 2, 3].map((idx) => (
            <div key={idx} className="news-card">
              <div className="skeleton" style={{ height: 14, width: '38%' }} />
              <div className="skeleton" style={{ height: 18, width: '86%' }} />
              <div className="skeleton" style={{ height: 12, width: '60%' }} />
            </div>
          ))}
        </div>
      ) : items.length === 0 ? (
        <div className="state-box">
          <FileText size={22} className="text-muted" />
          <p className="state-title">No matching verified events</p>
          <p className="state-desc">
            Try widening your trust tier, sentiment, or timestamp precision filters — or disable
            &ldquo;Relevant Only&rdquo; to inspect raw ticker mentions.
          </p>
        </div>
      ) : (
        <>
          <div className="news-list">
            {items.map((item) => {
              const t = formatIstUtc(item.published_at_utc);
              const safeUrl = safeExternalUrl(item.canonical_url);
              const tierCode = ['A', 'B', 'C', 'D'].includes(item.trust_tier)
                ? item.trust_tier
                : 'D';
              const modelEntries = Object.entries(item.sentiment || {});

              return (
                <article key={item.event_id} className="news-card">
                  <div className="news-card-meta">
                    <span className={`tier-badge tier-${tierCode}`}>TIER {tierCode}</span>
                    <span className="badge badge-neu">{formatSessionBucket(item.session_bucket)}</span>
                    {item.timestamp_precision === 'exact' ? (
                      <span className="badge badge-accent">Exact TS</span>
                    ) : (
                      <span className="badge badge-warn">Date Only · T+1</span>
                    )}
                    {item.event_type && (
                      <span className="badge badge-neu">{formatEventType(item.event_type)}</span>
                    )}
                    {isFiniteNum(item.materiality) && (
                      <span className="mono text-secondary" style={{ fontSize: 11 }}>
                        Mat {(item.materiality * 100).toFixed(0)}%
                      </span>
                    )}
                    {item.coverage_count > 1 && (
                      <span className="badge badge-social mono">×{item.coverage_count} src</span>
                    )}
                    <span
                      className="news-time"
                      title={t.utc}
                      style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4 }}
                    >
                      <Clock size={11} />
                      {t.ist}
                      {t.relative ? ` (${t.relative})` : ''}
                    </span>
                  </div>

                  <h4 className="news-headline">
                    {safeUrl ? (
                      <a href={safeUrl} target="_blank" rel="noopener noreferrer">
                        {item.title}
                      </a>
                    ) : (
                      item.title
                    )}
                  </h4>

                  {item.snippet && <p className="news-snippet">{item.snippet}</p>}

                  <div className="news-card-footer">
                    <div className="news-model-chips">
                      {modelEntries.length > 0 ? (
                        modelEntries.map(([mName, mVal]) => {
                          const disp = modelDisplayName(mName);
                          const lbl = (mVal.label || 'neutral').toLowerCase();
                          return (
                            <span
                              key={mName}
                              className={`model-score-chip ${lbl}`}
                              title={`${disp.label} (${mVal.model_version || mName}) · confidence ${
                                isFiniteNum(mVal.confidence)
                                  ? `${(mVal.confidence * 100).toFixed(0)}%`
                                  : '—'
                              }`}
                            >
                              {disp.short} {formatScore(mVal.score)}
                            </span>
                          );
                        })
                      ) : item.primary_sentiment_label ? (
                        <span className={`model-score-chip ${item.primary_sentiment_label}`}>
                          {item.primary_sentiment_label} {formatScore(item.primary_sentiment_score)}
                        </span>
                      ) : (
                        <span className="model-score-chip">Sentiment pending</span>
                      )}
                    </div>

                    {safeUrl && (
                      <a
                        href={safeUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="publisher-link"
                      >
                        {item.publisher_name || item.source_name}
                        <ExternalLink size={12} />
                      </a>
                    )}
                  </div>
                </article>
              );
            })}
          </div>

          {items.length < total && (
            <button
              type="button"
              className="load-more-btn"
              disabled={loadingMore}
              onClick={() => load(items.length, true)}
            >
              {loadingMore
                ? 'Loading more verified events…'
                : `Load more (${total - items.length} remaining)`}
            </button>
          )}
        </>
      )}
    </section>
  );
}
