import type {
  EventStudyResponse,
  HealthResponse,
  PrecisionMode,
  ProofOverviewResponse,
  TickerNewsResponse,
  TickerOverviewResponse,
  TickersResponse,
} from '../types/api';

const DEFAULT_API_BASE = 'http://localhost:8000';

export const API_BASE = (import.meta.env.VITE_API_BASE || DEFAULT_API_BASE).replace(/\/+$/, '');

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function fetchJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const url = `${API_BASE}${path}`;
  const res = await fetch(url, {
    signal,
    headers: { Accept: 'application/json' },
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body && typeof body.detail === 'string') {
        detail = body.detail;
      }
    } catch {
      // keep default status text
    }
    throw new ApiError(detail, res.status);
  }

  return (await res.json()) as T;
}

export function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return fetchJson<HealthResponse>('/api/health', signal);
}

export function fetchProofOverview(
  precision: PrecisionMode = 'all',
  signal?: AbortSignal,
): Promise<ProofOverviewResponse> {
  return fetchJson<ProofOverviewResponse>(
    `/api/proof/overview?precision=${encodeURIComponent(precision)}`,
    signal,
  );
}

export function fetchTickers(
  params: { q?: string; tier?: number; sector?: string } = {},
  signal?: AbortSignal,
): Promise<TickersResponse> {
  const qs = new URLSearchParams();
  if (params.q) qs.set('q', params.q);
  if (params.tier !== undefined) qs.set('tier', String(params.tier));
  if (params.sector) qs.set('sector', params.sector);
  const query = qs.toString();
  return fetchJson<TickersResponse>(`/api/tickers${query ? `?${query}` : ''}`, signal);
}

export function fetchTickerOverview(
  ticker: string,
  days = 365,
  signal?: AbortSignal,
): Promise<TickerOverviewResponse> {
  return fetchJson<TickerOverviewResponse>(
    `/api/tickers/${encodeURIComponent(ticker)}/overview?days=${days}`,
    signal,
  );
}

export interface NewsQueryParams {
  relevant_only?: boolean;
  source_tier?: string;
  event_type?: string;
  sentiment_label?: string;
  model_name?: string;
  precision?: string;
  limit?: number;
  offset?: number;
}

export function fetchTickerNews(
  ticker: string,
  params: NewsQueryParams = {},
  signal?: AbortSignal,
): Promise<TickerNewsResponse> {
  const qs = new URLSearchParams();
  if (params.relevant_only !== undefined) qs.set('relevant_only', String(params.relevant_only));
  if (params.source_tier) qs.set('source_tier', params.source_tier);
  if (params.event_type) qs.set('event_type', params.event_type);
  if (params.sentiment_label) qs.set('sentiment_label', params.sentiment_label);
  if (params.model_name) qs.set('model_name', params.model_name);
  if (params.precision) qs.set('precision', params.precision);
  if (params.limit !== undefined) qs.set('limit', String(params.limit));
  if (params.offset !== undefined) qs.set('offset', String(params.offset));
  const query = qs.toString();
  return fetchJson<TickerNewsResponse>(
    `/api/tickers/${encodeURIComponent(ticker)}/news${query ? `?${query}` : ''}`,
    signal,
  );
}

export function fetchEventStudy(
  ticker: string,
  params: { precision?: PrecisionMode; event_type?: string; model_name?: string } = {},
  signal?: AbortSignal,
): Promise<EventStudyResponse> {
  const qs = new URLSearchParams();
  if (params.precision) qs.set('precision', params.precision);
  if (params.event_type) qs.set('event_type', params.event_type);
  if (params.model_name) qs.set('model_name', params.model_name);
  const query = qs.toString();
  return fetchJson<EventStudyResponse>(
    `/api/tickers/${encodeURIComponent(ticker)}/event-study${query ? `?${query}` : ''}`,
    signal,
  );
}
