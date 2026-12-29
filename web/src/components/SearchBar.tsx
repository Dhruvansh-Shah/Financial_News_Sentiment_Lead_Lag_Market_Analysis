import { useEffect, useMemo, useRef, useState } from 'react';
import { Search, X } from 'lucide-react';
import type { TickerItem } from '../types/api';
import { classificationMeta, formatINR, formatPct, shortTicker } from '../lib/format';

interface SearchBarProps {
  tickers: TickerItem[];
  onSelect: (ticker: string) => void;
  placeholder?: string;
  compact?: boolean;
  autoFocus?: boolean;
}

export function SearchBar({
  tickers,
  onSelect,
  placeholder = 'Search any NSE/BSE stock... (e.g. RELIANCE, TCS, HDFCBANK)',
  compact = false,
  autoFocus = false,
}: SearchBarProps) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [highlightIdx, setHighlightIdx] = useState(0);
  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        inputRef.current?.focus();
        setOpen(true);
      } else if (e.key === '/' && document.activeElement?.tagName !== 'INPUT') {
        if (!compact) {
          e.preventDefault();
          inputRef.current?.focus();
          setOpen(true);
        }
      }
    };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [compact]);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = q
      ? tickers.filter((t) => {
          return (
            t.ticker.toLowerCase().includes(q) ||
            (t.nse_symbol && t.nse_symbol.toLowerCase().includes(q)) ||
            (t.bse_scrip_code && t.bse_scrip_code.toLowerCase().includes(q)) ||
            t.company_name.toLowerCase().includes(q) ||
            (t.sector && t.sector.toLowerCase().includes(q))
          );
        })
      : [...tickers].sort((a, b) => (b.news_relevant_count ?? 0) - (a.news_relevant_count ?? 0));
    return list.slice(0, 8);
  }, [query, tickers]);

  useEffect(() => {
    setHighlightIdx(0);
  }, [query]);

  const handleSelect = (ticker: string) => {
    setQuery('');
    setOpen(false);
    inputRef.current?.blur();
    onSelect(ticker);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (!open && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      setOpen(true);
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setHighlightIdx((i) => Math.min(i + 1, Math.max(matches.length - 1, 0)));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setHighlightIdx((i) => Math.max(i - 1, 0));
    } else if (e.key === 'Enter' && matches[highlightIdx]) {
      e.preventDefault();
      handleSelect(matches[highlightIdx].ticker);
    } else if (e.key === 'Escape') {
      setOpen(false);
      inputRef.current?.blur();
    }
  };

  return (
    <div ref={containerRef} className={`search-wrap ${compact ? 'compact' : ''}`}>
      <div className="search-input-box">
        <Search size={compact ? 15 : 19} className="search-icon" aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          className="search-input"
          value={query}
          autoFocus={autoFocus}
          onFocus={() => setOpen(true)}
          onChange={(e) => {
            setQuery(e.target.value);
            setOpen(true);
          }}
          onKeyDown={handleKeyDown}
          placeholder={placeholder}
          aria-label="Search NSE or BSE stock"
          role="combobox"
          aria-expanded={open}
          aria-autocomplete="list"
        />
        {query ? (
          <button
            type="button"
            className="search-clear"
            onClick={() => {
              setQuery('');
              inputRef.current?.focus();
            }}
            aria-label="Clear search"
          >
            <X size={compact ? 14 : 16} />
          </button>
        ) : (
          <kbd className="search-kbd">{compact ? '⌘K' : '/'}</kbd>
        )}
      </div>

      {open && (
        <div className="search-dropdown" role="listbox">
          {matches.length === 0 ? (
            <div className="search-empty">
              {tickers.length === 0
                ? 'Loading NIFTY 50 universe from backend…'
                : `No NSE/BSE stock matched "${query}"`}
            </div>
          ) : (
            matches.map((item, idx) => {
              const cls = classificationMeta(item.news_classification);
              const chg = item.change_1d_pct;
              return (
                <button
                  key={item.ticker}
                  type="button"
                  role="option"
                  aria-selected={idx === highlightIdx}
                  className={`search-option ${idx === highlightIdx ? 'highlighted' : ''}`}
                  onMouseEnter={() => setHighlightIdx(idx)}
                  onClick={() => handleSelect(item.ticker)}
                >
                  <div className="search-option-left">
                    <div className="search-option-symbol">
                      <span>{shortTicker(item.ticker)}</span>
                      <span className={`badge ${cls.badgeClass}`}>{cls.short}</span>
                    </div>
                    <div className="search-option-name">
                      {item.company_name}
                      {item.sector ? ` · ${item.sector}` : ''}
                    </div>
                  </div>
                  <div className="search-option-right">
                    <span className="mono" style={{ fontSize: 12.5, fontWeight: 600 }}>
                      {formatINR(item.latest_close)}
                    </span>
                    <span
                      className={`mono ${
                        chg !== null && chg > 0
                          ? 'text-pos'
                          : chg !== null && chg < 0
                            ? 'text-neg'
                            : 'text-muted'
                      }`}
                      style={{ fontSize: 11 }}
                    >
                      {chg !== null ? formatPct(chg) : `${item.news_relevant_count} events`}
                    </span>
                  </div>
                </button>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}
