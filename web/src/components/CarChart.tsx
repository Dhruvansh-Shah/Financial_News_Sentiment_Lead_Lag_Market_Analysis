import { useMemo } from 'react';
import {
  Area,
  ComposedChart,
  CartesianGrid,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Activity } from 'lucide-react';
import type { CarPoint, DailyCarSeries, IntradayCarSeries, IntradayPoint } from '../types/api';
import { carToPctValue, isFiniteNum } from '../lib/format';

interface CarChartProps {
  mode: 'daily' | 'intraday';
  daily?: DailyCarSeries | null;
  intraday?: IntradayCarSeries | null;
  showBands?: boolean;
  height?: 'md' | 'lg';
  emptyTitle?: string;
  emptyDescription?: string;
}

interface ChartDatum {
  x: number;
  label: string;
  pos: number | null;
  posBand: [number, number] | null;
  posN: number;
  neg: number | null;
  negBand: [number, number] | null;
  negN: number;
  neu: number | null;
  neuBand: [number, number] | null;
  neuN: number;
}

function toPointMap<T extends CarPoint | IntradayPoint>(
  arr: T[] | undefined,
  keyFn: (p: T) => number,
): Map<number, T> {
  const map = new Map<number, T>();
  if (!arr) return map;
  for (const pt of arr) {
    map.set(keyFn(pt), pt);
  }
  return map;
}

function makeDatum(
  x: number,
  label: string,
  pos?: CarPoint | IntradayPoint,
  neg?: CarPoint | IntradayPoint,
  neu?: CarPoint | IntradayPoint,
): ChartDatum {
  const band = (p?: CarPoint | IntradayPoint): [number, number] | null => {
    if (!p) return null;
    const lo = carToPctValue(p.ci_low);
    const hi = carToPctValue(p.ci_high);
    if (!isFiniteNum(lo) || !isFiniteNum(hi)) return null;
    return [lo, hi];
  };
  return {
    x,
    label,
    pos: carToPctValue(pos?.mean),
    posBand: band(pos),
    posN: pos?.n ?? 0,
    neg: carToPctValue(neg?.mean),
    negBand: band(neg),
    negN: neg?.n ?? 0,
    neu: carToPctValue(neu?.mean),
    neuBand: band(neu),
    neuN: neu?.n ?? 0,
  };
}

function CustomTooltip({
  active,
  payload,
  mode,
}: {
  active?: boolean;
  payload?: Array<{ payload?: ChartDatum }>;
  mode: 'daily' | 'intraday';
}) {
  if (!active || !payload || !payload.length || !payload[0].payload) return null;
  const d = payload[0].payload;
  const fmt = (v: number | null) =>
    isFiniteNum(v) ? `${v > 0 ? '+' : ''}${v.toFixed(2)}%` : '—';
  const fmtBand = (b: [number, number] | null) =>
    b ? `[${fmt(b[0])}, ${fmt(b[1])}]` : null;

  const phase =
    d.x < 0
      ? 'Pre-News Window'
      : d.x === 0
        ? mode === 'daily'
          ? 'Event Day (t = 0)'
          : 'Event Hour (0h)'
        : 'Post-News Drift';

  return (
    <div className="chart-tooltip">
      <div className="tooltip-title">
        {d.label} · <span className="text-muted">{phase}</span>
      </div>
      <div className="tooltip-row">
        <span className="tooltip-label">
          <span className="tooltip-dot" style={{ background: 'var(--pos)' }} />
          Positive (n={d.posN})
        </span>
        <span className="text-pos">{fmt(d.pos)}</span>
      </div>
      {fmtBand(d.posBand) && (
        <div className="tooltip-row" style={{ marginTop: 1, fontSize: 10.5, color: 'var(--text-muted)' }}>
          <span>95% CI</span>
          <span>{fmtBand(d.posBand)}</span>
        </div>
      )}
      <div className="tooltip-row">
        <span className="tooltip-label">
          <span className="tooltip-dot" style={{ background: 'var(--neg)' }} />
          Negative (n={d.negN})
        </span>
        <span className="text-neg">{fmt(d.neg)}</span>
      </div>
      {fmtBand(d.negBand) && (
        <div className="tooltip-row" style={{ marginTop: 1, fontSize: 10.5, color: 'var(--text-muted)' }}>
          <span>95% CI</span>
          <span>{fmtBand(d.negBand)}</span>
        </div>
      )}
      <div className="tooltip-row">
        <span className="tooltip-label">
          <span className="tooltip-dot" style={{ background: 'var(--neu)' }} />
          Neutral (n={d.neuN})
        </span>
        <span className="text-secondary">{fmt(d.neu)}</span>
      </div>
    </div>
  );
}

export function CarChart({
  mode,
  daily,
  intraday,
  showBands = true,
  height = 'md',
  emptyTitle = 'CAR curve warming up',
  emptyDescription = 'Run the sentiment & event-study pipeline to populate empirical Cumulative Abnormal Return curves from verified NSE/BSE events.',
}: CarChartProps) {
  const data = useMemo<ChartDatum[]>(() => {
    if (mode === 'daily' && daily) {
      const posMap = toPointMap(daily.positive, (p) => p.day);
      const negMap = toPointMap(daily.negative, (p) => p.day);
      const neuMap = toPointMap(daily.neutral, (p) => p.day);
      const xs =
        daily.window_days && daily.window_days.length > 0
          ? daily.window_days
          : Array.from(new Set([...posMap.keys(), ...negMap.keys(), ...neuMap.keys()])).sort(
              (a, b) => a - b,
            );
      return xs.map((d) =>
        makeDatum(d, d === 0 ? 't=0' : d > 0 ? `t+${d}` : `t${d}`, posMap.get(d), negMap.get(d), neuMap.get(d)),
      );
    }

    if (mode === 'intraday' && intraday) {
      const posMap = toPointMap(intraday.positive, (p) => p.hour);
      const negMap = toPointMap(intraday.negative, (p) => p.hour);
      const neuMap = toPointMap(intraday.neutral, (p) => p.hour);
      const xs =
        intraday.window_hours && intraday.window_hours.length > 0
          ? intraday.window_hours
          : Array.from(new Set([...posMap.keys(), ...negMap.keys(), ...neuMap.keys()])).sort(
              (a, b) => a - b,
            );
      return xs.map((h) =>
        makeDatum(h, h === 0 ? '0h' : h > 0 ? `+${h}h` : `${h}h`, posMap.get(h), negMap.get(h), neuMap.get(h)),
      );
    }

    return [];
  }, [mode, daily, intraday]);

  const hasAnyLine = data.some((d) => isFiniteNum(d.pos) || isFiniteNum(d.neg) || isFiniteNum(d.neu));

  if (!hasAnyLine) {
    return (
      <div className="state-box" style={{ minHeight: height === 'lg' ? 310 : 260 }}>
        <Activity size={24} className="text-muted" />
        <p className="state-title">{emptyTitle}</p>
        <p className="state-desc">{emptyDescription}</p>
      </div>
    );
  }

  const maxX = data[data.length - 1]?.x ?? 5;

  return (
    <div className={height === 'lg' ? 'chart-container-lg' : 'chart-container'}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 14, right: 16, left: 0, bottom: 6 }}>
          <CartesianGrid stroke="rgba(255,255,255,0.055)" strokeDasharray="3 4" vertical={false} />

          {/* Post-news subtle shaded zone */}
          <ReferenceArea x1={0} x2={maxX} fill="rgba(56, 189, 248, 0.045)" strokeOpacity={0} />

          <XAxis
            dataKey="x"
            type="number"
            domain={['dataMin', 'dataMax']}
            tickCount={Math.min(data.length, 13)}
            tickFormatter={(val: number) =>
              mode === 'daily'
                ? val === 0
                  ? 't=0'
                  : val > 0
                    ? `t+${val}`
                    : `t${val}`
                : val === 0
                  ? '0h'
                  : val > 0
                    ? `+${val}h`
                    : `${val}h`
            }
            stroke="rgba(255,255,255,0.12)"
            tick={{ fill: '#8b9bb0', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
          />
          <YAxis
            tickFormatter={(val: number) => `${val > 0 ? '+' : ''}${val.toFixed(1)}%`}
            stroke="rgba(255,255,255,0.08)"
            tick={{ fill: '#8b9bb0', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
            width={58}
          />

          <ReferenceLine y={0} stroke="rgba(255,255,255,0.22)" strokeWidth={1} />
          <ReferenceLine
            x={0}
            stroke="rgba(56, 189, 248, 0.65)"
            strokeDasharray="4 4"
            strokeWidth={1.5}
            label={{
              value: mode === 'daily' ? 'NEWS t=0' : 'EVENT 0h',
              position: 'insideTopRight',
              fill: '#38bdf8',
              fontSize: 10,
              fontFamily: 'JetBrains Mono, monospace',
            }}
          />

          <Tooltip content={<CustomTooltip mode={mode} />} />

          {showBands && (
            <>
              <Area
                type="monotone"
                dataKey="posBand"
                fill="rgba(16, 185, 129, 0.14)"
                stroke="none"
                isAnimationActive={false}
                connectNulls
              />
              <Area
                type="monotone"
                dataKey="negBand"
                fill="rgba(244, 63, 94, 0.13)"
                stroke="none"
                isAnimationActive={false}
                connectNulls
              />
            </>
          )}

          <Line
            type="monotone"
            dataKey="neu"
            stroke="#8b9bb0"
            strokeWidth={1.75}
            strokeDasharray="4 3"
            dot={{ r: 2.2, fill: '#8b9bb0', strokeWidth: 0 }}
            activeDot={{ r: 4.5, fill: '#aebccb' }}
            connectNulls
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey="neg"
            stroke="#f43f5e"
            strokeWidth={2.3}
            dot={{ r: 3, fill: '#f43f5e', strokeWidth: 0 }}
            activeDot={{ r: 5, fill: '#fb7185' }}
            connectNulls
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey="pos"
            stroke="#10b981"
            strokeWidth={2.3}
            dot={{ r: 3, fill: '#10b981', strokeWidth: 0 }}
            activeDot={{ r: 5, fill: '#34d399' }}
            connectNulls
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
