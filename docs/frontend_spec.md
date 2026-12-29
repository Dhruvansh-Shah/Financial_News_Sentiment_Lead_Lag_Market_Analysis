# Lead-Lag India — Frontend Architecture & Product Design Spec

## 1. Design Tool Availability Check (Google Stitch & ThreeUI MCP)
- **Google Stitch Design (`stitch_StitchMCP`)**: Not loaded / unavailable in this session's toolset.
- **ThreeUI MCP (`threeui`)**: Not loaded / unavailable in this session's toolset.
- **Resolution**: Implemented a bespoke, zero-bloat institutional-calm dark fintech design system using pure CSS custom properties (`web/src/styles/tokens.css`, `global.css`, `components.css`), `Inter` + `JetBrains Mono` (`tabular-nums`), `lucide-react` line icons, and `recharts` responsive vector charts.

## 2. Visual System & Tokens
- **Palette**: Institutional-calm obsidian dark mode (inspired by Koyfin / Linear / Quartr, avoiding loud neon crypto clutter).
  - Canvas `#07090D`, Card `#0D1117`, Elevated `#121821`, Hover `#171F2B`
  - Hairline borders: `rgba(255,255,255,0.075)` subtle, `rgba(255,255,255,0.11)` default
  - Positive / News-Following drift: `#10B981` (emerald)
  - Negative / Priced-In warning: `#F43F5E` (rose-coral)
  - Neutral / Date-Only baseline: `#8B9BB0` (steel)
  - Primary Accent / Tier A Official: `#38BDF8` (ice sky)
  - Tier B Wires / Gap Move: `#F59E0B` (amber)
  - Tier C Social / Attention Buzz: `#A78BFA` (violet)
- **Typography**: `Inter` for headings/UI, `JetBrains Mono` with `font-variant-numeric: tabular-nums` for prices, CAR percentages, t-stats, dates, counts, and sentiment scores.
- **Responsive Breakpoints**:
  - Desktop (`>1080px`): Full 2-column Deep-Dive terminal grid (`1.72fr / 1fr`), full sortable tables, inline compact topbar search (`⌘K`).
  - Tablet (`861–1080px`): Stacked single-column Deep-Dive panels; 2-column bento grids preserved.
  - Phone (`<=680px`): Tables swap cleanly to scannable stacked mobile cards (`desktop-table-wrap` → `mobile-card-list`), 2×2 metric strip, compact touch-friendly tabs & charts.

## 3. User Emotional & Analytical Workflow

### A. Landing / "Proof First" Hero (`LandingView.tsx`)
1. **High-conviction Hero**: Instant value statement (*"Institutions paid $25k/yr to see this. You see the proof free."*).
2. **Giant Search Autocomplete (`SearchBar.tsx`)**: Live client-filtered autocomplete backed by `GET /api/tickers` (supports symbol, NSE, BSE scrip code, company name, sector; full keyboard navigation `↑↓ Enter Esc`, `/` and `⌘K` shortcuts).
3. **Live Aggregate Proof Chart (`CarChart.tsx`)**: Pos/Neg/Neu CAR curve (`t-5..t+5`) from `GET /api/proof/overview?precision=all|exact|date_only`, with 95% confidence bands, `t=0` vertical marker, post-news tinted zone, and warming-up empty state when analytics files aren't ready yet.
4. **Verified Scale Strip**: Real counts from `/api/proof/overview` and `/api/health` (verified events, historical OHLCV years, Tier A official filings, tracked NIFTY 50 universe — never hardcoded mock numbers).
5. **Top News-Following vs Already Priced-In Bento**: Actionable clickable rows routing straight into the Deep-Dive Workspace.
6. **Publisher Speed & Edge Leaderboard**: Ranked table (desktop) / stacked cards (mobile) with trust tier badge, event count, Pos−Neg spread, hit rate, average lead minutes, and edge score.
7. **NIFTY 50 Screener**: Sector and regime filters, sortable numeric columns, instant click-through to any ticker.

### B. Interactive Stock Deep-Dive Workspace (`StockDeepDiveView.tsx`)
1. **Ticker Header**: Symbol, News-Following classification pill (`Follows News` / `Already Priced In` / `Gap Move` / `Mixed` / `Pending Study`), Wikipedia buzz spike badge (`≥ +1.5σ`), `INR` close + 1D change, NSE delivery %, Wiki views/z-score, verified event count.
2. **Interactive Pre- vs Post-News CAR Chart (`CarChart.tsx`)**:
   - Horizon toggle: `Daily t-5..t+5` vs `1h Intraday` (strictly `exact` timestamps only).
   - Precision toggle: `All Historical` / `Exact Only` / `Date Only (T+1)`.
   - 95% CI band toggle, Source Tier chips (`Tier A/B/C`), and Event Type chips (dynamically derived from payload).
   - Summary KPI strip: `CAR[0,+5]`, `CAR[-5,0]`, `t-stat / p-value`, `Score / n`.
3. **Price, Delivery % & Attention Overlay (`PriceOverlayChart.tsx`)**: Split-adjusted `adj_close` area chart overlaid with NSE delivery % bars and timeframe selector (`1M / 3M / 6M / 1Y / ALL`).
4. **Sentiment Model Transparency Panel (`ModelTransparencyPanel.tsx`)**: Side-by-side comparison of `FinBERT`, `FinBERT-India`, and `Loughran-McDonald` showing empirically learned walk-forward weights (zero hardcoded `0.70/0.30`), OOS IC, hit rate, and Pos−Neg CAR spread — plus Channel-Split exponential time-decayed sentiment bars (`Tier A Filings`, `Tier B Wires`, `Tier C Social`).
5. **Source-Verified News Timeline (`NewsTimeline.tsx`)**:
   - Tier tabs: `All Tiers`, `Tier A · Official Filings`, `Tier B · Wires`, `Tier C · Social`.
   - Filters: Sentiment chips, Timestamp Precision selector, Event Type selector, `Relevant Only` toggle.
   - Cards display IST timestamp (UTC tooltip), session bucket badge, materiality %, syndication coverage count, inline per-model sentiment chips (`FB`, `FB-IN`, `LM`), and direct clickable canonical publisher link (`target="_blank" rel="noopener noreferrer"`, protocol-validated via `safeExternalUrl`).
   - Incremental pagination (`Load more`).

## 4. API Contract & Environment Configuration
- Base URL configured via `VITE_API_BASE` (defaults to `http://localhost:8000`).
- Strict TypeScript interfaces in `web/src/types/api.ts` locked to `@api-worker`'s FastAPI contract (#8):
  - `GET /api/health`
  - `GET /api/proof/overview?precision=all|exact|date_only`
  - `GET /api/tickers`
  - `GET /api/tickers/{ticker}/overview?days=365`
  - `GET /api/tickers/{ticker}/news?...`
  - `GET /api/tickers/{ticker}/event-study?precision=...&event_type=...`
- Hash-based routing (`#/`, `#/ticker/RELIANCE.NS`) works cleanly on any static host without server rewrite configuration.
- Zero fake/hardcoded numbers in any production fetch path; clean loading skeletons and warming-up states throughout.

## 5. Verification Commands
```bash
cd web
npm install
npm run build     # TypeScript type-check (tsc -b) + Vite production bundle
npm run preview   # Serve dist/ locally
```
