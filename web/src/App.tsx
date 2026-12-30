import { useCallback, useEffect, useState } from 'react';
import { Activity, ExternalLink } from 'lucide-react';
import { API_BASE, fetchHealth, fetchTickers } from './lib/api';
import type { HealthResponse, TickerItem } from './types/api';
import { shortTicker } from './lib/format';
import { SearchBar } from './components/SearchBar';
import { LandingView } from './components/LandingView';
import { StockDeepDiveView } from './components/StockDeepDiveView';
import { GalleryHeading } from './shaders/neuform-isolated/NeuformIsolatedEffects';

function parseTickerFromHash(): string | null {
  const hash = window.location.hash || '';
  const m = hash.match(/^#\/ticker\/([^/?#]+)/i);
  return m ? decodeURIComponent(m[1]).toUpperCase() : null;
}

export default function App() {
  const [selectedTicker, setSelectedTicker] = useState<string | null>(() => parseTickerFromHash());
  const [tickers, setTickers] = useState<TickerItem[]>([]);
  const [tickersLoading, setTickersLoading] = useState(true);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState(false);

  useEffect(() => {
    const onHashChange = () => {
      setSelectedTicker(parseTickerFromHash());
      window.scrollTo({ top: 0, behavior: 'smooth' });
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  useEffect(() => {
    const ac = new AbortController();
    fetchTickers({}, ac.signal)
      .then((res) => setTickers(res.items || []))
      .catch(() => {
        setTickers([]);
      })
      .finally(() => setTickersLoading(false));

    fetchHealth(ac.signal)
      .then((res) => {
        setHealth(res);
        setHealthError(false);
      })
      .catch(() => {
        setHealthError(true);
      });

    return () => ac.abort();
  }, []);

  const openTicker = useCallback((ticker: string) => {
    const normalized = ticker.toUpperCase();
    window.location.hash = `#/ticker/${encodeURIComponent(normalized)}`;
    setSelectedTicker(normalized);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, []);

  const goHome = useCallback(() => {
    window.location.hash = '#/';
    setSelectedTicker(null);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, []);

  const hasSentiment = (health?.databases.news_db.counts.news_sentiment ?? 0) > 0;
  const isFullyReady = Boolean(health?.status === 'ok' && health.analytics.ready && hasSentiment);

  const healthDotClass = healthError ? 'err' : isFullyReady ? 'ok' : 'warn';

  const healthText = healthError
    ? 'API Offline'
    : !health
      ? 'Checking…'
      : isFullyReady
        ? 'Live · Ready'
        : 'Warming Up';

  return (
    <div className="app-shell" style={{ position: 'relative' }}>
      <div
        className="shader-frame"
        aria-hidden="true"
        style={{
          position: 'fixed',
          inset: 0,
          zIndex: 0,
          opacity: 0.22,
          pointerEvents: 'none',
          overflow: 'hidden',
        }}
      >
        <GalleryHeading
          variant="vertical-loop"
          mode="dark"
          font="didone"
          weight="400"
          headlineSize={1.25}
          hue={0}
          saturation={1.0}
          brightness={1.0}
        />
      </div>
      <div style={{ position: 'relative', zIndex: 1 }}>
      <header className="topbar">
        <div className="topbar-inner">
          <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            <button type="button" className="brand-btn" onClick={goHome}>
              <span className="brand-mark" aria-hidden="true">
                <Activity size={16} strokeWidth={2.4} />
              </span>
              <span className="brand-text">
                Lead-Lag <span>India</span>
              </span>
              <span className="brand-market">NSE · BSE</span>
            </button>
          </div>

          {selectedTicker && (
            <div className="topbar-center">
              <SearchBar
                tickers={tickers}
                onSelect={openTicker}
                compact
                placeholder="Jump to ticker… (e.g. TCS, INFY)"
              />
            </div>
          )}

          <div className="topbar-right">
            <button
              type="button"
              className={`nav-pill ${!selectedTicker ? 'active' : ''}`}
              onClick={goHome}
            >
              Proof
            </button>
            {selectedTicker && (
              <span className="nav-pill nav-ticker-pill active mono" style={{ fontSize: 12 }}>
                {shortTicker(selectedTicker)}
              </span>
            )}
            <span
              className="health-pill"
              title={
                health
                  ? `news_db: ${health.databases.news_db.counts.news_events} events · market_db: ${health.databases.market_db.counts.price_bars_1d} daily bars`
                  : 'Checking FastAPI health endpoint'
              }
            >
              <span className={`status-dot ${healthDotClass}`} />
              <span className="health-label">{healthText}</span>
            </span>
          </div>
        </div>
      </header>

      <main className="main-content">
        {selectedTicker ? (
          <StockDeepDiveView ticker={selectedTicker} onBack={goHome} />
        ) : (
          <LandingView
            tickers={tickers}
            health={health}
            tickersLoading={tickersLoading}
            onSelectTicker={openTicker}
          />
        )}
      </main>

      <footer className="app-footer">
        <div className="footer-inner">
          <span>
            Lead-Lag India — Empirical news-drift research for NSE/BSE. Not investment advice.
          </span>
          <div className="footer-links">
            <span className="mono">OLS [t−120, t−10] · adj_close · date_only→T+1</span>
            <a
              href={`${API_BASE}/docs`}
              target="_blank"
              rel="noopener noreferrer"
              style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
            >
              API Docs
              <ExternalLink size={11} />
            </a>
          </div>
        </div>
      </footer>
      </div>
    </div>
  );
}
