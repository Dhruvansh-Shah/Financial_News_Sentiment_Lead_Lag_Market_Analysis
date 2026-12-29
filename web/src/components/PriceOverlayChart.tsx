import { useMemo, useState } from 'react';
import {
  Area,
  Bar,
  CartesianGrid,
  ComposedChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { TrendingUp } from 'lucide-react';
import type { AttentionPoint, PriceSeriesPoint } from '../types/api';
import { formatINR, formatPct, formatShortDate, isFiniteNum } from '../lib/format';

type RangeKey = '1M' | '3M' | '6M' | '1Y' | 'ALL';

const RANGE_DAYS: Record<RangeKey, number> = {
  '1M': 23,
  '3M': 66,
  '6M': 130,
  '1Y': 252,
  ALL: 99999,
};

interface PriceOverlayChartProps {
  priceSeries: PriceSeriesPoint[];
  attentionSeries: AttentionPoint[];
}

export function PriceOverlayChart({ priceSeries, attentionSeries }: PriceOverlayChartProps) {
  const [range, setRange] = useState<RangeKey>('6M');
  const [showDelivery, setShowDelivery] = useState(true);

  const chartData = useMemo(() => {
    const attnMap = new Map<string, AttentionPoint>();
    for (const a of attentionSeries) attnMap.set(a.date, a);

    const sliced = priceSeries.slice(-RANGE_DAYS[range]);
    return sliced.map((p) => {
      const a = attnMap.get(p.date);
      return {
        date: p.date,
        price: p.adj_close ?? p.close,
        rawClose: p.close,
        delivery: p.delivery_pct,
        wikiViews: a?.value ?? null,
        wikiZ: a?.zscore ?? null,
      };
    });
  }, [priceSeries, attentionSeries, range]);

  const hasDelivery = chartData.some((d) => isFiniteNum(d.delivery));
  const rangeChange = useMemo(() => {
    if (chartData.length < 2) return null;
    const first = chartData[0].price;
    const last = chartData[chartData.length - 1].price;
    if (!isFiniteNum(first) || !isFiniteNum(last) || first === 0) return null;
    return ((last - first) / first) * 100;
  }, [chartData]);

  const strokeColor = rangeChange !== null && rangeChange < 0 ? '#f43f5e' : '#38bdf8';
  const fillId = rangeChange !== null && rangeChange < 0 ? 'priceGradNeg' : 'priceGradPos';

  if (priceSeries.length === 0) {
    return (
      <div className="panel">
        <div className="panel-header">
          <div>
            <h3 className="panel-title">Price &amp; NSE Delivery %</h3>
            <p className="panel-subtitle">Split-adjusted daily close overlaid with institutional delivery %</p>
          </div>
        </div>
        <div className="state-box" style={{ minHeight: 200 }}>
          <TrendingUp size={22} className="text-muted" />
          <p className="state-title">No price bars returned</p>
          <p className="state-desc">Market DB daily OHLCV bars for this symbol are not available yet.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="panel">
      <div className="panel-header">
        <div>
          <h3 className="panel-title">
            Price &amp; NSE Delivery %
            {rangeChange !== null && (
              <span className={`badge ${rangeChange >= 0 ? 'badge-pos' : 'badge-neg'} mono`}>
                {formatPct(rangeChange)} ({range})
              </span>
            )}
          </h3>
          <p className="panel-subtitle">
            Split-adjusted close (adj_close) with optional NSE delivery % bars
          </p>
        </div>
        <div className="control-group">
          {hasDelivery && (
            <button
              type="button"
              className={`filter-chip ${showDelivery ? 'active' : ''}`}
              onClick={() => setShowDelivery((v) => !v)}
            >
              Delivery %
            </button>
          )}
          <div className="segmented" role="tablist" aria-label="Price range">
            {(['1M', '3M', '6M', '1Y', 'ALL'] as RangeKey[]).map((key) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={range === key}
                className={`seg-btn ${range === key ? 'active' : ''}`}
                onClick={() => setRange(key)}
              >
                {key}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="chart-container-sm">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={chartData} margin={{ top: 8, right: 24, left: 0, bottom: 2 }}>
            <defs>
              <linearGradient id="priceGradPos" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#38bdf8" stopOpacity={0.22} />
                <stop offset="100%" stopColor="#38bdf8" stopOpacity={0.01} />
              </linearGradient>
              <linearGradient id="priceGradNeg" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#f43f5e" stopOpacity={0.22} />
                <stop offset="100%" stopColor="#f43f5e" stopOpacity={0.01} />
              </linearGradient>
            </defs>
            <CartesianGrid stroke="rgba(255,255,255,0.05)" strokeDasharray="3 4" vertical={false} />
            <XAxis
              dataKey="date"
              tickFormatter={formatShortDate}
              minTickGap={34}
              stroke="rgba(255,255,255,0.1)"
              tick={{ fill: '#8b9bb0', fontSize: 10.5, fontFamily: 'JetBrains Mono, monospace' }}
            />
            <YAxis
              yAxisId="price"
              domain={['auto', 'auto']}
              tickFormatter={(v: number) => `₹${Math.round(v)}`}
              stroke="rgba(255,255,255,0.06)"
              tick={{ fill: '#8b9bb0', fontSize: 10.5, fontFamily: 'JetBrains Mono, monospace' }}
              width={64}
            />
            {showDelivery && hasDelivery && (
              <YAxis
                yAxisId="del"
                orientation="right"
                domain={[0, 100]}
                hide
              />
            )}
            <Tooltip
              content={({ active, payload }) => {
                if (!active || !payload || !payload.length) return null;
                const d = payload[0].payload as (typeof chartData)[number];
                return (
                  <div className="chart-tooltip">
                    <div className="tooltip-title">{formatShortDate(d.date)}</div>
                    <div className="tooltip-row">
                      <span className="tooltip-label">Adj. Close</span>
                      <span>{formatINR(d.price)}</span>
                    </div>
                    {isFiniteNum(d.delivery) && (
                      <div className="tooltip-row">
                        <span className="tooltip-label">NSE Delivery</span>
                        <span className="text-accent">{d.delivery.toFixed(1)}%</span>
                      </div>
                    )}
                    {isFiniteNum(d.wikiViews) && (
                      <div className="tooltip-row">
                        <span className="tooltip-label">Wiki Views</span>
                        <span>
                          {Math.round(d.wikiViews)}
                          {isFiniteNum(d.wikiZ)
                            ? ` (${d.wikiZ > 0 ? '+' : ''}${d.wikiZ.toFixed(1)}σ)`
                            : ''}
                        </span>
                      </div>
                    )}
                  </div>
                );
              }}
            />
            {showDelivery && hasDelivery && (
              <Bar
                yAxisId="del"
                dataKey="delivery"
                fill="rgba(56, 189, 248, 0.16)"
                radius={[2, 2, 0, 0]}
                isAnimationActive={false}
              />
            )}
            <Area
              yAxisId="price"
              type="monotone"
              dataKey="price"
              stroke={strokeColor}
              strokeWidth={2}
              fill={`url(#${fillId})`}
              isAnimationActive={false}
            />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
