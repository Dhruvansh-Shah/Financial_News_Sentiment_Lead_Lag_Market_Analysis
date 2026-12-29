import { Award, Info, Layers, Scale } from 'lucide-react';
import type { ModelComparison, SentimentChannelBucket } from '../types/api';
import {
  formatCarPct,
  formatPct,
  formatScore,
  formatStat,
  isFiniteNum,
  modelDisplayName,
} from '../lib/format';

interface ModelTransparencyPanelProps {
  models: ModelComparison[];
  learnedWeights: Record<string, number> | null;
  bestModel: string | null;
  channels: {
    status: string;
    half_life_days: number | null;
    filing_tier_a: SentimentChannelBucket | null;
    media_tier_b: SentimentChannelBucket | null;
    social_tier_c: SentimentChannelBucket | null;
  };
}

function ChannelBar({
  label,
  tier,
  bucket,
}: {
  label: string;
  tier: 'A' | 'B' | 'C';
  bucket: SentimentChannelBucket | null;
}) {
  const score = bucket?.score ?? null;
  const valid = isFiniteNum(score);
  const clamped = valid ? Math.max(-1, Math.min(1, score)) : 0;
  const widthPct = Math.abs(clamped) * 50;
  const leftPct = clamped >= 0 ? 50 : 50 - widthPct;
  const color = clamped > 0.05 ? 'var(--pos)' : clamped < -0.05 ? 'var(--neg)' : 'var(--neu)';

  return (
    <div className="channel-row">
      <div className="channel-row-top">
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
          <span className={`tier-badge tier-${tier}`}>TIER {tier}</span>
          <span style={{ color: 'var(--text-primary)', fontWeight: 500 }}>{label}</span>
          <span className="text-muted mono" style={{ fontSize: 10.5 }}>
            n={bucket?.n_events ?? 0}
          </span>
        </span>
        <span
          className={`mono ${
            clamped > 0.05 ? 'text-pos' : clamped < -0.05 ? 'text-neg' : 'text-secondary'
          }`}
          style={{ fontWeight: 600 }}
        >
          {valid ? formatScore(score) : '—'}
        </span>
      </div>
      <div className="sentiment-meter" aria-hidden="true">
        <div className="sentiment-meter-center" />
        {valid && (
          <div
            className="sentiment-meter-fill"
            style={{
              left: `${leftPct}%`,
              width: `${Math.max(widthPct, 1.5)}%`,
              background: color,
            }}
          />
        )}
      </div>
    </div>
  );
}

export function ModelTransparencyPanel({
  models,
  learnedWeights,
  bestModel,
  channels,
}: ModelTransparencyPanelProps) {
  const hasModels = models.length > 0;

  return (
    <div className="panel">
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title">
            <Scale size={15} className="text-accent" />
            Sentiment Model Transparency
          </h3>
          <p className="panel-subtitle">
            Empirical walk-forward weights — zero hardcoded 0.70 / 0.30 blend
          </p>
        </div>
      </div>

      {!hasModels ? (
        <div className="notice-banner info">
          <Info size={15} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            Model comparison &amp; learned weights are still warming up. Once scoring finishes,
            <strong> FinBERT</strong>, <strong>FinBERT-India</strong>, and{' '}
            <strong>Loughran-McDonald</strong> will appear here with out-of-sample IC, hit rate, and
            empirically learned weights.
          </span>
        </div>
      ) : (
        <div className="model-list">
          {models.map((m) => {
            const disp = modelDisplayName(m.model_name);
            const isWinner = bestModel === m.model_name;
            const weight =
              isFiniteNum(m.learned_weight)
                ? m.learned_weight
                : learnedWeights && isFiniteNum(learnedWeights[m.model_name])
                  ? learnedWeights[m.model_name]
                  : null;
            const weightPct = weight !== null ? Math.max(0, Math.min(100, weight * 100)) : 0;

            return (
              <div key={m.model_name} className={`model-card ${isWinner ? 'winner' : ''}`}>
                <div className="model-card-head">
                  <div>
                    <div className="model-name" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      {disp.label}
                      {isWinner && (
                        <span className="badge badge-pos" style={{ fontSize: 10, padding: '2px 6px' }}>
                          <Award size={10} />
                          Top Edge
                        </span>
                      )}
                    </div>
                    <div className="model-version">{m.model_version || m.model_name}</div>
                  </div>
                  <div style={{ textAlign: 'right' }}>
                    <div className="mono" style={{ fontSize: 14, fontWeight: 600 }}>
                      {weight !== null ? `${weightPct.toFixed(1)}%` : '—'}
                    </div>
                    <div style={{ fontSize: 10, color: 'var(--text-muted)', textTransform: 'uppercase' }}>
                      Weight
                    </div>
                  </div>
                </div>

                <div className="weight-bar-track" aria-label={`Learned weight ${weightPct.toFixed(1)}%`}>
                  <div className="weight-bar-fill" style={{ width: `${weightPct}%` }} />
                </div>

                <div className="model-stats-grid">
                  <div>
                    <div className="mobile-kv-label">OOS IC</div>
                    <div
                      className={`mono ${
                        isFiniteNum(m.oos_ic ?? m.spearman_ic) && (m.oos_ic ?? m.spearman_ic)! > 0
                          ? 'text-pos'
                          : 'text-secondary'
                      }`}
                      style={{ fontSize: 12, fontWeight: 600 }}
                    >
                      {formatStat(m.oos_ic ?? m.spearman_ic, 3)}
                    </div>
                  </div>
                  <div>
                    <div className="mobile-kv-label">Hit Rate</div>
                    <div className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
                      {formatPct(m.hit_rate, { signed: false, isDecimal: true, digits: 1 })}
                    </div>
                  </div>
                  <div>
                    <div className="mobile-kv-label">Pos−Neg CAR</div>
                    <div
                      className={`mono ${
                        isFiniteNum(m.pos_neg_car_spread) && m.pos_neg_car_spread > 0
                          ? 'text-pos'
                          : isFiniteNum(m.pos_neg_car_spread) && m.pos_neg_car_spread < 0
                            ? 'text-neg'
                            : 'text-secondary'
                      }`}
                      style={{ fontSize: 12, fontWeight: 600 }}
                    >
                      {formatCarPct(m.pos_neg_car_spread)}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div className="channel-list">
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: 12,
            marginBottom: 2,
          }}
        >
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
            <Layers size={13} className="text-accent" />
            Channel-Split Sentiment
          </span>
          <span className="text-muted mono" style={{ fontSize: 10.5 }}>
            {isFiniteNum(channels.half_life_days)
              ? `exp decay · t½=${channels.half_life_days}d`
              : 'exp decay'}
          </span>
        </div>
        <ChannelBar label="Official Filings" tier="A" bucket={channels.filing_tier_a} />
        <ChannelBar label="Wires & Press" tier="B" bucket={channels.media_tier_b} />
        <ChannelBar label="Social & Retail" tier="C" bucket={channels.social_tier_c} />
      </div>
    </div>
  );
}
