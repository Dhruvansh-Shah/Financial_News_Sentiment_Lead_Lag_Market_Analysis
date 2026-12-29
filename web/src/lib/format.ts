import type { NewsClassification } from '../types/api';

export function isFiniteNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v);
}

export function formatINR(value: number | null | undefined, digits = 2): string {
  if (!isFiniteNum(value)) return '—';
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

export function formatCompactNumber(value: number | null | undefined): string {
  if (!isFiniteNum(value)) return '—';
  if (Math.abs(value) >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (Math.abs(value) >= 10_000) return `${(value / 1_000).toFixed(1)}K`;
  if (Math.abs(value) >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return new Intl.NumberFormat('en-IN').format(value);
}

export function formatInt(value: number | null | undefined): string {
  if (!isFiniteNum(value)) return '—';
  return new Intl.NumberFormat('en-IN').format(Math.round(value));
}

export function formatPct(
  value: number | null | undefined,
  { digits = 2, signed = true, isDecimal = false } = {},
): string {
  if (!isFiniteNum(value)) return '—';
  const pct = isDecimal ? value * 100 : value;
  const sign = signed && pct > 0 ? '+' : '';
  return `${sign}${pct.toFixed(digits)}%`;
}

/** Auto-detect whether CAR returned from analytics is decimal (e.g. 0.0124) vs pct (1.24).
 *  Standard event-study CAR values are decimal fractions (0.01 = 1%). */
export function carToPctValue(value: number | null | undefined): number | null {
  if (!isFiniteNum(value)) return null;
  return value * 100;
}

export function formatCarPct(value: number | null | undefined, digits = 2): string {
  if (!isFiniteNum(value)) return '—';
  const pct = value * 100;
  const sign = pct > 0 ? '+' : '';
  return `${sign}${pct.toFixed(digits)}%`;
}

export function formatScore(value: number | null | undefined, digits = 2): string {
  if (!isFiniteNum(value)) return '—';
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(digits)}`;
}

export function formatStat(value: number | null | undefined, digits = 2): string {
  if (!isFiniteNum(value)) return '—';
  return value.toFixed(digits);
}

export function formatPValue(p: number | null | undefined): string {
  if (!isFiniteNum(p)) return '—';
  if (p < 0.001) return '<0.001';
  if (p < 0.01) return p.toFixed(3);
  return p.toFixed(2);
}

export function shortTicker(ticker: string): string {
  return ticker.replace(/\.(NS|BO)$/i, '');
}

export function classificationMeta(c: NewsClassification | string | null | undefined): {
  label: string;
  badgeClass: string;
  short: string;
} {
  switch (c) {
    case 'follows_news':
      return { label: 'Follows News', badgeClass: 'badge-pos', short: 'Follows' };
    case 'priced_in':
      return { label: 'Already Priced In', badgeClass: 'badge-neg', short: 'Priced In' };
    case 'overnight_gap':
      return { label: 'Gap Move', badgeClass: 'badge-warn', short: 'Gap Move' };
    case 'mixed':
      return { label: 'Mixed Signal', badgeClass: 'badge-neu', short: 'Mixed' };
    default:
      return { label: 'Pending Study', badgeClass: 'badge-neu', short: 'Pending' };
  }
}

export function modelDisplayName(modelName: string): { label: string; short: string } {
  const key = modelName.toLowerCase();
  if (key === 'finbert_india') return { label: 'FinBERT-India', short: 'FB-IN' };
  if (key === 'finbert') return { label: 'FinBERT', short: 'FB' };
  if (key === 'loughran_mcdonald' || key === 'lm') return { label: 'Loughran-McDonald', short: 'LM' };
  return { label: modelName, short: modelName.slice(0, 6).toUpperCase() };
}

export function formatEventType(type: string | null | undefined): string {
  if (!type) return 'General';
  return type
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function formatSessionBucket(bucket: string | null | undefined): string {
  if (!bucket) return 'Session';
  switch (bucket.toLowerCase()) {
    case 'pre_open':
    case 'pre_market':
      return 'Pre-Open';
    case 'market_hours':
    case 'intraday':
      return 'Market Hrs';
    case 'after_hours':
    case 'post_market':
      return 'After-Hours';
    case 'weekend':
    case 'holiday':
      return 'Weekend/Hol';
    case 'date_only':
      return 'Date Only';
    default:
      return bucket.replace(/_/g, ' ');
  }
}

export function formatIstUtc(iso: string | null | undefined): {
  ist: string;
  utc: string;
  relative: string;
} {
  if (!iso) return { ist: '—', utc: '—', relative: '—' };
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return { ist: iso, utc: iso, relative: '' };

  const ist = new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date) + ' IST';

  const utc = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'UTC',
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date) + ' UTC';

  const diffMin = Math.round((Date.now() - date.getTime()) / 60000);
  let relative = '';
  if (diffMin >= 0 && diffMin < 60) relative = `${diffMin}m ago`;
  else if (diffMin >= 60 && diffMin < 1440) relative = `${Math.floor(diffMin / 60)}h ago`;
  else if (diffMin >= 1440 && diffMin < 43200) relative = `${Math.floor(diffMin / 1440)}d ago`;

  return { ist, utc, relative };
}

export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return parsed.href;
    return null;
  } catch {
    return null;
  }
}

export function formatShortDate(dateStr: string): string {
  const parts = dateStr.split('-');
  if (parts.length !== 3) return dateStr;
  const d = new Date(`${dateStr}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return dateStr;
  return new Intl.DateTimeFormat('en-IN', {
    day: '2-digit',
    month: 'short',
    year: '2-digit',
    timeZone: 'UTC',
  }).format(d);
}
