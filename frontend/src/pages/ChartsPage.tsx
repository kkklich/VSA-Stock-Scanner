// Stock detail / charts page — the "detail" half of the master–detail dashboard.
// Now backed by GET /api/stocks/{ticker}/signals via the useStockDetail hook.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ExternalLink, Loader2, MoreHorizontal } from 'lucide-react'
import {
  StockChart,
  type FormingCandle,
  type MethodOverlay,
  type VisibleSpan,
} from '../components/StockChart'
import { LiveChip } from '../components/LivePrice'
import {
  ChartMethodLegend,
  type ChartMethodLegendItem,
} from '../components/ChartMethodLegend'
import { CompanyPicker } from '../components/CompanyPicker'
import { FavoriteButton } from '../components/FavoriteButton'
import { JournalPanel } from '../components/JournalPanel'
import { AiAnalysisCard } from '../components/AiAnalysisCard'
import { TrustScoreCard } from '../components/TrustScoreCard'
import { TradeSimulationCard } from '../components/TradeSimulationCard'
import { AnalyticsSummaryCard } from '../components/AnalyticsSummaryCard'
import { RatingHistoryCard } from '../components/RatingHistoryCard'
import { VolumeCard } from '../components/VolumeCard'
import { InvestmentCard } from '../components/InvestmentCard'
import { InsiderActivityCard } from '../components/InsiderActivityCard'
import { InstitutionalHoldingsCard } from '../components/InstitutionalHoldingsCard'
import { StockHoldingsCard } from '../components/StockHoldingsCard'
import { DeferredSection } from '../components/DeferredSection'
import {
  Card,
  CardTitle,
  DisclaimerNote,
  InfoTip,
  MarketBadge,
  RatingMeter,
  SignalBadge,
} from '../components/ui'
import { useStockDetail } from '../hooks/useStockDetail'
import { useStockHoldings } from '../hooks/useStockHoldings'
import { useMethods } from '../hooks/useMethods'
import { usePersistentState } from '../hooks/usePersistentState'
import { useFundamentals } from '../hooks/useFundamentals'
import { useTickerVolume } from '../hooks/useTickerVolume'
import { useInsiderTransactions } from '../hooks/useInsiderTransactions'
import { useInstitutionalHoldings } from '../hooks/useInstitutionalHoldings'
import { institutionalMarkers } from '../lib/institutionalMarkers'
import type {
  ApiFundamentals,
  ChartInterval,
  SignalVerdict,
  WeeklyAgreement,
} from '../api/stocksApi'
import {
  deltaTone,
  fmtCompactPln,
  fmtMoney,
  fmtPct,
  fmtSigned,
  majorCurrency,
  ratingTone,
  safeHttpUrl,
} from '../lib/format'
import { methodColorsFor, useChartPalette } from '../lib/chartTheme'
import { canonicalTicker, displayTicker, GPW_MARKET, marketOfTicker } from '../lib/markets'
import { CLASSIC_VSA_ENABLED, isMethodActive } from '../lib/methodStatus'
import { fmtLiveTime, notTradedYet } from '../lib/live'
import { stockTradeMarkers } from '../lib/stockTradeMarkers'

// ── Trading-method chart overlays ─────────────────────────────────────────────

/** Method id whose overlay is the built-in VSA arrows (from `vsaSignals`). */
const VSA_METHOD_ID = 'vsa'
/** Layer id for reported insider buys and sells on the chart. */
const INSIDER_METHOD_ID = 'insider'
const INSTITUTIONAL_METHOD_ID = 'institutional13f'
const PERSONAL_TRADES_ID = 'personal-trades'
/*
 * Two colour channels on one chart. WHICH method: VSA draws arrows, and every
 * other method draws dots in its own fixed colour (`methodColorsFor`, keyed by
 * method id). GOOD OR BAD news: VSA's arrows and every method's label are
 * green (positive), red (negative) or grey (a pattern seen, not taken) —
 * `markerColor`. Both come from `lib/chartTheme`, so they follow the
 * light/dark theme.
 */

/** localStorage key for which methods are drawn on the stock chart. */
const CHART_METHODS_KEY = 'stockpilot:chart-methods:v1'

// ── Chart time ranges ─────────────────────────────────────────────────────────

/**
 * Selectable chart bar sizes, in the order they appear on the toolbar.
 *
 * `1d` is the app's native timeframe — the rating, the ranking and the trading
 * methods are all computed on daily bars, and stay daily whichever timeframe
 * the chart shows. The others change only what is drawn: `1w` is aggregated
 * from the same daily bars, and the intraday sizes are fetched live for the
 * chart (the app does not store intraday history, so how far back they reach is
 * capped by the data provider — see `maxDays`).
 *
 * `barsPerSession` distinguishes daily sessions from other bar sizes in the
 * chart label.
 */
const INTERVAL_OPTIONS = [
  { key: '30m', label: '30m', barsPerSession: 17, maxDays: 60 },
  { key: '1h', label: '1H', barsPerSession: 9, maxDays: 730 },
  { key: '4h', label: '4H', barsPerSession: 2, maxDays: 730 },
  { key: '1d', label: '1D', barsPerSession: 1, maxDays: null },
  { key: '1w', label: '1W', barsPerSession: 0.2, maxDays: null },
] as const satisfies readonly {
  key: ChartInterval
  label: string
  barsPerSession: number
  maxDays: number | null
}[]

const DEFAULT_INTERVAL: ChartInterval = '1d'

/**
 * Time ranges offered per bar size. They differ because the useful — and the
 * *available* — window does: two years of 30-minute candles is both unreadable
 * and more than the provider serves, while three months of weekly ones is 13
 * candles. Each range is a number of calendar days back (`null` = everything
 * stored).
 */
const INTERVAL_RANGES: Record<
  ChartInterval,
  readonly { key: string; days: number | null }[]
> = {
  '30m': [
    { key: '5D', days: 7 },
    { key: '10D', days: 14 },
    { key: '1M', days: 30 },
    { key: '2M', days: 60 },
  ],
  '1h': [
    { key: '1M', days: 30 },
    { key: '3M', days: 92 },
    { key: '6M', days: 183 },
    { key: '1Y', days: 365 },
    { key: '2Y', days: 730 },
  ],
  '4h': [
    { key: '1M', days: 30 },
    { key: '3M', days: 92 },
    { key: '6M', days: 183 },
    { key: '1Y', days: 365 },
    { key: '2Y', days: 730 },
  ],
  '1d': [
    { key: '3M', days: 92 },
    { key: '6M', days: 183 },
    { key: '1Y', days: 365 },
    { key: '2Y', days: 730 },
    { key: 'MAX', days: null },
  ],
  '1w': [
    { key: '1Y', days: 365 },
    { key: '2Y', days: 730 },
    { key: '5Y', days: 1826 },
    { key: 'MAX', days: null },
  ],
}

/** Range each bar size opens on — enough candles to read, not so many they blur. */
const DEFAULT_RANGE: Record<ChartInterval, string> = {
  '30m': '1M',
  '1h': '3M',
  '4h': '6M',
  '1d': '1Y',
  '1w': '2Y',
}

function intervalOption(interval: ChartInterval) {
  return INTERVAL_OPTIONS.find((o) => o.key === interval) ?? INTERVAL_OPTIONS[3]
}

function rangesFor(interval: ChartInterval) {
  return INTERVAL_RANGES[interval]
}

/**
 * Scroll-to-change-range tuning. "Show me further back" is either panning more
 * than `PAN_PAST_START_BARS` past the oldest loaded candle, or zooming out
 * until the viewport is `ZOOM_OUT_FACTOR` times wider than the loaded data
 * (which is what a wheel-zoom anchored near the right edge looks like — the
 * window grows past the newest bar rather than past the oldest one). Zooming
 * in keeps the loaded history: a narrow view may still show old dates that a
 * shorter range would discard. At rest the viewport is only a few bars wider
 * than the data, so the zoom-out factor has margin. The cooldown keeps one
 * gesture to a single step.
 */
const PAN_PAST_START_BARS = 8
const ZOOM_OUT_FACTOR = 1.15
const STEP_COOLDOWN_MS = 700

/** API `fromDate` (YYYY-MM-DD) for a range; MAX asks far enough back for everything. */
function rangeFromDate(interval: ChartInterval, key: string): string {
  const opt = rangesFor(interval).find((r) => r.key === key)
  if (opt?.days == null) return '2000-01-01'
  const d = new Date()
  d.setDate(d.getDate() - opt.days)
  return d.toISOString().slice(0, 10)
}

// ── Sub-components ────────────────────────────────────────────────────────────

/** Small uppercase divider inside the fundamentals card. */
function CardSection({ label, info }: { label: string; info?: string }) {
  return (
    <div className="flex items-center gap-1.5 border-t border-slate-800 pt-3 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
      {label}
      {info && <InfoTip text={info} />}
    </div>
  )
}

/** Percent value with directional colour; "—" when not available. */
function PctValue({ pct }: { pct: number | null | undefined }) {
  if (pct == null) return <span className="text-slate-600">—</span>
  return (
    <span className={'tabular-nums ' + deltaTone(pct)}>{fmtPct(pct)}</span>
  )
}

function FundamentalsCard({
  data,
  loading,
  sector,
}: {
  data: ApiFundamentals | null
  loading: boolean
  sector: string | null
}) {
  const { t } = useTranslation()
  const m = data?.metrics
  const r = data?.priceReturns

  // Yahoo already reports the dividend yield AS A PERCENT (KGHM: 0.51 = 0.51%,
  // cross-checked against dividendRate 1.5 PLN ÷ price 306 ≈ 0.49%). An older
  // "if < 1 it must be a fraction, so ×100" heuristic lived here and turned
  // every sub-1% yield into a wild 51%-style figure — never reintroduce it:
  // a fraction and a small percentage are indistinguishable from the value
  // alone, so trust the documented unit instead of guessing.
  const divYield = m?.dividendYield ?? null

  // ROE/ROA arrive as fractions (0.184 = 18.4%).
  const asPct = (v: number | null | undefined) =>
    v == null ? '—' : `${(v * 100).toFixed(1)}%`
  // Revenue and income are in the currency the company REPORTS in; the
  // market cap is in the major unit of the currency its shares trade in (HSBC:
  // pounds for the cap, dollars for the accounts).
  const reportCurrency = m?.financialCurrency ?? majorCurrency(data?.currency)
  const capCurrency = majorCurrency(data?.currency)
  const asMoney = (v: number | null | undefined, currency: string) =>
    v == null ? '—' : `${fmtCompactPln(v)} ${currency}`

  const rows: [string, string][] = [
    [t('chart.fundamentals.sector'), data?.sector ?? sector ?? '—'],
    [t('chart.fundamentals.industry'), data?.industry ?? '—'],
    [t('chart.fundamentals.marketCap'), asMoney(m?.marketCap, capCurrency)],
    [t('chart.fundamentals.pe'), m?.peRatio != null ? m.peRatio.toFixed(1) : '—'],
    [t('chart.fundamentals.eps'), m?.eps != null ? m.eps.toFixed(2) : '—'],
    [t('chart.fundamentals.dividendYield'), divYield != null ? `${divYield.toFixed(2)}%` : '—'],
    [t('chart.fundamentals.employees'), data?.employees != null ? data.employees.toLocaleString('en-US') : '—'],
  ]

  // Price returns. "Since …" always has a value once there are two bars, so
  // it is the honest fallback while the stored history is still short.
  const returnRows: [string, number | null | undefined][] = [
    [t('chart.fundamentals.thisYear'), r?.ytdPct],
    [t('chart.fundamentals.oneYear'), r?.y1Pct],
    [t('chart.fundamentals.threeYears'), r?.y3Pct],
    [t('chart.fundamentals.fiveYears'), r?.y5Pct],
  ]

  const incomeRows: [string, string][] = [
    [t('chart.fundamentals.revenue12m'), asMoney(data?.ttmRevenue, reportCurrency)],
    [t('chart.fundamentals.netIncome12m'), asMoney(data?.ttmNetIncome, reportCurrency)],
    [t('chart.fundamentals.roe'), asPct(m?.returnOnEquity)],
    [t('chart.fundamentals.roa'), asPct(m?.returnOnAssets)],
  ]

  // Investment spending (capex) has moved to its own InvestmentCard next to
  // this one — it is fed the same fundamentals payload, so no extra fetch.

  return (
    <Card>
      <CardTitle>
        {t('chart.fundamentals.title')}{' '}
        <InfoTip text={t('chart.fundamentals.info')} />
      </CardTitle>
      <dl className="space-y-2 px-4 pb-4 text-sm">
        {loading && !data ? (
          <div className="flex items-center gap-2 py-2 text-slate-500">
            <Loader2 size={14} className="animate-spin" /> {t('common.loading')}
          </div>
        ) : (
          <>
            {rows.map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-slate-500">{k}</dt>
                <dd className="text-right font-medium text-slate-200">{v}</dd>
              </div>
            ))}

            <CardSection
              label={t('chart.fundamentals.priceReturn')}
              info={t('chart.fundamentals.priceReturnInfo')}
            />
            {returnRows.map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-slate-500">{k}</dt>
                <dd className="text-right font-medium">
                  <PctValue pct={v} />
                </dd>
              </div>
            ))}
            {r?.maxPct != null && (
              <div className="flex justify-between gap-3">
                <dt className="text-slate-500">
                  {r.maxFromDate
                    ? t('chart.fundamentals.since', { date: r.maxFromDate })
                    : t('chart.fundamentals.allTime')}
                </dt>
                <dd className="text-right font-medium">
                  <PctValue pct={r.maxPct} />
                </dd>
              </div>
            )}

            <CardSection
              label={t('chart.fundamentals.income')}
              info={t('chart.fundamentals.incomeInfo')}
            />
            {incomeRows.map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-slate-500">{k}</dt>
                <dd className="text-right font-medium text-slate-200">{v}</dd>
              </div>
            ))}

            {safeHttpUrl(data?.website) && (
              <div className="flex justify-between gap-3">
                <dt className="text-slate-500">{t('chart.fundamentals.www')}</dt>
                <dd className="text-right font-medium">
                  <a
                    href={safeHttpUrl(data?.website)!}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-emerald-400 hover:underline"
                  >
                    {data!.website!.replace(/^https?:\/\/(www\.)?/, '')}
                    <ExternalLink size={12} />
                  </a>
                </dd>
              </div>
            )}
            {data?.description && (
              <p className="border-t border-slate-800 pt-3 text-xs leading-relaxed text-slate-400">
                {data.description.length > 260
                  ? data.description.slice(0, 260) + '…'
                  : data.description}
              </p>
            )}
          </>
        )}
      </dl>
    </Card>
  )
}

/**
 * Tone for the weekly agreement line: green when the higher timeframe backs the
 * daily call, rose when it contradicts it, muted when it says nothing either
 * way. Same emerald/rose language as the dashboard's "1W" chip.
 */
const weeklyAgreementTone: Record<WeeklyAgreement, string> = {
  confirms: 'text-emerald-400',
  conflicts: 'text-rose-400',
  neutral: 'text-slate-400',
}

function RatingCard({
  currentRating,
  ratingChange,
  weeklyRating,
  weeklySignal,
  weeklyAgreement,
}: {
  currentRating: number
  ratingChange: number
  /** Weekly (1W) VSA read; all three are null when history is too short. */
  weeklyRating: number | null
  weeklySignal: SignalVerdict | null
  weeklyAgreement: WeeklyAgreement | null
}) {
  const { t } = useTranslation()
  const tone = ratingTone(currentRating)
  // The weekly read exists only when the backend could form ~30 weekly bars —
  // and only on a backend new enough to send it at all, hence the null checks
  // rather than a single `available` flag.
  const hasWeekly = weeklyRating !== null && weeklySignal !== null
  return (
    <Card>
      <CardTitle right={<MoreHorizontal size={16} className="text-slate-600" />}>
        {t('chart.rating.title')}{' '}
        <InfoTip text={t('chart.rating.info')} />
      </CardTitle>
      <div className="px-4 pb-4">
        <div className="text-xs font-medium text-slate-500">
          {t('chart.rating.daily')}
        </div>
        <div className="flex items-end gap-2">
          <span className={'text-5xl font-bold tabular-nums ' + tone.text}>
            {currentRating}
          </span>
          <span className="mb-1 text-xs text-slate-500">{t('chart.rating.outOf')}</span>
        </div>
        <div className="mt-3 space-y-1 text-sm">
          <div className="flex justify-between">
            <span className="text-slate-500">{t('chart.rating.ratingChange')}</span>
            <span className={deltaTone(ratingChange)}>
              {fmtSigned(ratingChange)}
            </span>
          </div>
        </div>

        {/* Weekly (multi-timeframe) confirmation of the daily rating above.
            The ranking has carried this for every stock since 2026-09-04 but
            only the dashboard's compact "1W" chip ever showed it; here it is
            the full read — rating, verdict and what it means for the daily
            call — sitting directly under the number it qualifies. It is a
            DAILY-derived read and does not follow the chart's bar size. */}
        <div className="mt-4 border-t border-slate-800 pt-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-slate-500">
              {t('chart.rating.weekly')}{' '}
              <InfoTip text={t('chart.rating.weeklyInfo')} />
            </span>
            {hasWeekly && <SignalBadge verdict={weeklySignal} />}
          </div>
          {hasWeekly ? (
            <>
              <div className="mt-2">
                <RatingMeter rating={weeklyRating} />
              </div>
              {weeklyAgreement && (
                <p
                  className={
                    'mt-2 text-xs leading-relaxed ' +
                    weeklyAgreementTone[weeklyAgreement]
                  }
                >
                  {t(`chart.rating.agreement.${weeklyAgreement}`)}
                </p>
              )}
            </>
          ) : (
            <p className="mt-2 text-xs leading-relaxed text-slate-500">
              {t('chart.rating.weeklyUnavailable')}
            </p>
          )}
        </div>
      </div>
    </Card>
  )
}

// ── Loading / error placeholders ──────────────────────────────────────────────

function LoadingState() {
  const { t } = useTranslation()
  return (
    <div className="flex items-center justify-center py-24">
      <div className="flex flex-col items-center gap-4 text-slate-400">
        <Loader2 size={36} className="animate-spin text-emerald-500" />
        <p className="text-sm">{t('chart.loading')}</p>
      </div>
    </div>
  )
}

function ErrorState({ message, ticker }: { message: string; ticker: string }) {
  const { t } = useTranslation()
  return (
    <div className="flex items-center justify-center py-24">
      <div className="max-w-md rounded-xl border border-rose-500/30 bg-rose-500/10 p-6 text-center">
        <p className="font-semibold text-rose-300">
          {t('chart.failedToLoad', { ticker: ticker.toUpperCase() })}
        </p>
        <p className="mt-1 text-sm text-slate-400">{message}</p>
      </div>
    </div>
  )
}

/**
 * Shown when the backend answers 404: Yahoo publishes no intraday candles for
 * this company. Deliberately NOT styled as an error — nothing went wrong, the
 * bar size just does not exist here — and it names the way out (1D / 1W).
 */
function NoIntradayState({
  ticker,
  interval,
}: {
  ticker: string
  interval: ChartInterval
}) {
  const { t } = useTranslation()
  const label = intervalOption(interval).label
  return (
    <div className="flex items-center justify-center py-24">
      <div className="max-w-md rounded-xl border border-slate-800 bg-slate-900 p-6 text-center">
        <p className="font-semibold text-slate-200">
          {t('chart.noIntradayTitle', {
            ticker: ticker.toUpperCase(),
            interval: label,
          })}
        </p>
        <p className="mt-1 text-sm text-slate-400">{t('chart.noIntradayBody')}</p>
      </div>
    </div>
  )
}

// ── Page ──────────────────────────────────────────────────────────────────────

function VolumeSection({ ticker }: { ticker: string }) {
  const { data, loading } = useTickerVolume(ticker)
  return <VolumeCard data={data} loading={loading} />
}

function FundamentalsSection({ ticker, sector }: { ticker: string; sector: string | null }) {
  const { data, loading } = useFundamentals(ticker)
  return <div className="flex flex-col gap-4">
    <FundamentalsCard data={data} loading={loading} sector={sector} />
    <InvestmentCard data={data} loading={loading} />
  </div>
}

export function ChartsPage() {
  const { t } = useTranslation()
  const { ticker: routeTicker = 'kgh' } = useParams<{ ticker: string }>()
  const ticker = canonicalTicker(routeTicker)
  const { owner, holdings, retry: retryHoldings } = useStockHoldings(ticker)
  const institutional = useInstitutionalHoldings(ticker)
  const [showPersonalTrades, setShowPersonalTrades] = useState(true)

  // Chart bar size and time range — together they drive the interval and
  // fromDate sent to the signals endpoint. The range list depends on the bar
  // size (a 30-minute chart has no "2Y"), so the two move together below.
  const [interval, setIntervalKey] = useState<ChartInterval>(DEFAULT_INTERVAL)
  const [range, setRange] = useState<string>(DEFAULT_RANGE[DEFAULT_INTERVAL])
  const fromDate = useMemo(() => rangeFromDate(interval, range), [interval, range])
  const { data, loading, error, noDataForInterval } = useStockDetail(
    ticker,
    fromDate,
    interval,
  )
  // The API returns the canonical ticker.
  const requestedTicker = ticker.trim().toUpperCase().replace(/\.WA$/, '')
  const companyName = data?.ticker === requestedTicker ? data.name : null
  const tabTitle = companyName?.trim().replace(/\s+S\.?A\.?$/i, '') || displayTicker(requestedTicker)
  useEffect(() => {
    document.title = tabTitle
  }, [tabTitle])

  // Insider/13F and personal holdings are also chart layers, so load them with
  // the chart. Independent tools below mount only when approaching the viewport.
  const [includeAllInsider, setIncludeAllInsider] = useState(false)
  const {
    data: insiderData, loading: insiderLoading, error: insiderError, refresh: refreshInsiders,
  } = useInsiderTransactions(
    ticker,
    includeAllInsider,
  )

  // Tells the chart how to treat the next data swap: `true` keeps the current
  // view (seamless, for a scroll/zoom-driven range change), `false` fits the
  // new range to the view (for an explicit button click). Read by the chart
  // when the re-fetched data lands, so a ref — not state — carries it across
  // the async gap without its own re-render.
  const preserveViewRef = useRef(false)

  const selectRange = useCallback((key: string, preserveView = false) => {
    preserveViewRef.current = preserveView
    setRange(key)
  }, [])

  // Switching bar size also resets the range: the ranges on offer differ per
  // interval, so the one that was selected may not exist on the new one (and
  // "2Y" of 30-minute candles is not something the provider serves anyway).
  const selectInterval = useCallback((next: ChartInterval) => {
    preserveViewRef.current = false
    const nextRange = DEFAULT_RANGE[next]
    setIntervalKey(next)
    setRange(nextRange)
  }, [])

  // Scroll-driven range switching: scrolling/zooming out past the oldest loaded
  // bar steps up to the next longer range, keeping all loaded candles available.
  // Shorter ranges are selected explicitly with the toolbar, never by zooming.
  const stepCooldown = useRef(0)

  const handleSpanSettled = useCallback(
    ({ barsBefore, visibleBars, totalBars }: VisibleSpan) => {
      if (loading || totalBars === 0) return
      if (Date.now() < stepCooldown.current) return

      const options = rangesFor(interval)
      const index = options.findIndex((r) => r.key === range)
      // Either the view runs off the left of the loaded slice, or it has been
      // zoomed out wider than the slice — both mean "show me further back".
      const wantsOlder =
        barsBefore < -PAN_PAST_START_BARS ||
        visibleBars > totalBars * ZOOM_OUT_FACTOR
      const next = wantsOlder ? options[index + 1] : undefined
      if (!next) return

      stepCooldown.current = Date.now() + STEP_COOLDOWN_MS
      // Scroll/zoom-driven change: keep the view so the extra history slides in
      // seamlessly instead of the chart snapping to fit the new range.
      selectRange(next.key, true)
    },
    [loading, interval, range, selectRange],
  )

  // ── Trading-method chart overlays ───────────────────────────────────────────
  // Which methods are drawn on the chart. `null` (default) = show all. VSA's
  // markers are the built-in arrows (from `vsaSignals`); every other method's
  // markers come from `data.methodSignals`.
  const palette = useChartPalette()
  const { methods: catalogue } = useMethods()
  const [chartMethods, setChartMethods] = usePersistentState<string[] | null>(
    CHART_METHODS_KEY,
    null,
  )
  const isMethodShown = useCallback(
    (id: string) => chartMethods === null || chartMethods.includes(id),
    [chartMethods],
  )

  // Non-VSA overlay groups on this chart, each in its method's own colour (so
  // the legend swatch and the dots always match, and a method keeps its colour
  // when another is added or removed).
  const methodGroups = useMemo(() => {
    const groups = (data?.methodSignals ?? []).filter((g) => isMethodActive(g.methodId))
    const colors = methodColorsFor(
      groups.map((g) => g.methodId),
      palette,
    )
    return groups.map((g) => ({ ...g, color: colors[g.methodId] }))
  }, [data, palette])

  const visibleInsiderMarkers = useMemo(() => {
    if (!data || data.intraday || !insiderData?.chartMarkers) return []
    const firstDate = data.history[0]?.time ?? ''
    return insiderData.chartMarkers.filter(
      (m) => !firstDate || m.date >= firstDate,
    )
  }, [data, insiderData])

  const visibleInstitutionalMarkers = useMemo(() => institutionalMarkers(
    institutional.data?.holdings ?? [], data?.history ?? [], Boolean(data?.intraday),
    data?.interval === '1w',
  ), [institutional.data, data])

  const allChartMethodIds = useMemo(
    () => [
      ...(CLASSIC_VSA_ENABLED ? [VSA_METHOD_ID] : []),
      ...methodGroups.map((g) => g.methodId),
      INSIDER_METHOD_ID,
      INSTITUTIONAL_METHOD_ID,
    ],
    [methodGroups],
  )

  const toggleChartMethod = useCallback(
    (id: string) => {
      if (id === PERSONAL_TRADES_ID) {
        setShowPersonalTrades(previous => !previous)
        return
      }
      setChartMethods((prev) => {
        const base = prev ?? allChartMethodIds
        return base.includes(id) ? base.filter((m) => m !== id) : [...base, id]
      })
    },
    [allChartMethodIds, setChartMethods],
  )

  // Overlays actually drawn: the selected non-VSA methods + Insider layer.
  const overlays = useMemo<MethodOverlay[]>(() => {
    const list: MethodOverlay[] = methodGroups
      .filter((g) => isMethodShown(g.methodId))
      .map((g) => ({
        methodId: g.methodId,
        color: g.color,
        signals: g.signals,
      }))
    if (isMethodShown(INSIDER_METHOD_ID) && visibleInsiderMarkers.length > 0) {
      list.push({
        methodId: INSIDER_METHOD_ID,
        color: palette.bull,
        directionalColor: true,
        signals: visibleInsiderMarkers.map((m) => ({
          date: m.date,
          label: m.label,
          type: m.type,
        })),
      })
    }
    if (isMethodShown(INSTITUTIONAL_METHOD_ID) && visibleInstitutionalMarkers.length) {
      list.push({ methodId: INSTITUTIONAL_METHOD_ID, color: palette.neutral,
        signals: visibleInstitutionalMarkers })
    }
    return list
  }, [methodGroups, isMethodShown, visibleInsiderMarkers, visibleInstitutionalMarkers, palette])

  // VSA arrows cover the fetched chart range when the method is selected.
  const vsaChartSignals = useMemo(
    () => (CLASSIC_VSA_ENABLED && isMethodShown(VSA_METHOD_ID) ? data?.vsaSignals ?? [] : []),
    [isMethodShown, data],
  )

  // Today's session so far (live prices), drawn after the finished candles on
  // the DAILY chart only: a weekly candle is a whole week, and an intraday
  // chart already shows today's bars. Not drawn before the stock's first trade
  // of the day — it would be a flat line at yesterday's close.
  const formingCandle = useMemo<FormingCandle | null>(() => {
    const live = data?.live
    if (!live || data.interval !== '1d' || data.intraday || notTradedYet(live)) return null
    return {
      time: live.sessionDate,
      open: live.open,
      high: live.high,
      low: live.low,
      close: live.price,
      volume: live.volume,
    }
  }, [data])

  const personalTradeMarkers = useMemo(() => {
    if (!data || !holdings || holdings === 'error') return []
    return stockTradeMarkers(
      holdings.wallets.flatMap(wallet => wallet.trades),
      data.history,
      data.interval ?? DEFAULT_INTERVAL,
      formingCandle?.time,
      trades => {
        const trade = trades[0]
        const side = t(`portfolio.stockHoldings.chart.${trade.side}`)
        if (trades.length > 1) return `${side} ×${trades.length}`
        const price = fmtMoney(Number(trade.price), trade.currency)
        const pnl = trade.side === 'sell' ? trade.realizedPnl : null
        const result = pnl === null ? '' : ` · ${pnl > 0 ? '+' : ''}${fmtMoney(pnl, trade.currency)}`
        return `${side} · ${price}${result}`
      },
    )
  }, [holdings, data, formingCandle, t])

  // Legend / chooser rows: VSA first, then each overlay method, then Insiders.
  const legendItems = useMemo<ChartMethodLegendItem[]>(() => {
    if (!data) return []
    const vsaName = catalogue.find((m) => m.id === VSA_METHOD_ID)?.name ?? 'VSA'
    return [
      ...(CLASSIC_VSA_ENABLED ? [
      {
        id: VSA_METHOD_ID,
        name: vsaName,
        shape: 'arrow' as const,
        color: palette.bull,
        count: data.vsaSignals.length,
        selected: isMethodShown(VSA_METHOD_ID),
      },
      ] : []),
      ...methodGroups.map((g) => ({
        id: g.methodId,
        name: g.name,
        shape: 'circle' as const,
        color: g.color,
        count: g.signals.length,
        selected: isMethodShown(g.methodId),
      })),
      ...(!data.intraday
        ? [
            {
              id: INSIDER_METHOD_ID,
              name: t('insider.legendLabel'),
              shape: 'circle' as const,
              color: palette.bull,
              count: visibleInsiderMarkers.length,
              selected: isMethodShown(INSIDER_METHOD_ID),
            },
          ]
        : []),
      ...(personalTradeMarkers.length ? [{
        id: PERSONAL_TRADES_ID,
        name: t('portfolio.stockHoldings.chart.label'),
        shape: 'arrow' as const,
        color: palette.bull,
        count: personalTradeMarkers.length,
        selected: showPersonalTrades,
      }] : []),
      ...(institutional.supported && !data.intraday ? [{
        id: INSTITUTIONAL_METHOD_ID,
        name: t('institutional.legend'),
        shape: 'square' as const,
        color: palette.neutral,
        count: visibleInstitutionalMarkers.length,
        selected: isMethodShown(INSTITUTIONAL_METHOD_ID),
      }] : []),
    ]
  }, [
    data,
    catalogue,
    methodGroups,
    visibleInsiderMarkers.length,
    visibleInstitutionalMarkers.length,
    institutional.supported,
    isMethodShown,
    palette,
    personalTradeMarkers.length,
    showPersonalTrades,
    t,
  ])

  const stockHoldings = owner === undefined ? null : (
    <StockHoldingsCard key={`${owner}:${ticker}`} holdings={holdings} quote={data} onRetry={retryHoldings} />
  )
  // "This company has no intraday history" is information, not a failure, so it
  // never shows the red panel. When the previous (daily) chart is still in
  // hand — which it always is, since the page opens on 1D and the hook keeps
  // the old data across an interval switch — the page keeps rendering and only
  // the chart area is replaced, so the bar-size buttons stay reachable and the
  // user can click straight back to 1D.
  const chartError = error && !noDataForInterval ? error : null
  if (!data || chartError) {
    return (
      <div className="flex flex-col gap-4 p-4 sm:p-6">
        {loading && !data ? <LoadingState />
          : noDataForInterval ? <NoIntradayState ticker={ticker} interval={interval} />
          : chartError ? <ErrorState message={chartError} ticker={ticker} />
          : null}
        {!loading && (noDataForInterval || chartError) && stockHoldings}
      </div>
    )
  }

  const tone = ratingTone(data.currentRating)

  return (
    <div className="flex flex-col gap-4 p-4 sm:p-6">
      {/* Asset header — pinned under the top bar (negative margins let it span
          the full width) so the company, price and rating stay in view while
          scrolling through the cards below. */}
      <div className="sticky top-0 z-30 -mx-4 -mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-slate-800 bg-slate-950/90 px-4 py-3 backdrop-blur sm:-mx-6 sm:-mt-6 sm:px-6">
        <CompanyPicker ticker={data.ticker} name={data.name} />
        {data.market && data.market !== GPW_MARKET && (
          <span className="text-xs text-slate-500">
            <MarketBadge market={data.market} className="mr-1" />
            {data.exchange}
          </span>
        )}
        <FavoriteButton key={data.ticker} ticker={data.ticker} />
        <span className="text-xl font-semibold text-slate-200">
          {fmtMoney(data.lastPrice, data.currency)}
        </span>
        <span className={'text-sm font-medium ' + deltaTone(data.priceChangePct)}>
          {fmtPct(data.priceChangePct)}
        </span>
        {/* Today's price so far while the exchange trades; the rating beside
            it stays the last finished session's. */}
        {data.live && <LiveChip live={data.live} />}
        {CLASSIC_VSA_ENABLED && (
        <span
          className={
            'ml-auto rounded-md px-2.5 py-1 text-sm font-semibold ring-1 ring-inset ' +
            tone.badge
          }
        >
          {t('chart.vsaBadge', { rating: data.currentRating })}
        </span>
        )}
      </div>

      <DisclaimerNote />

      {/* Chart and supporting analysis */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_300px]">
        <div className="flex min-w-0 flex-col gap-4">
          <Card className="p-3">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2 px-1">
              <span className="flex items-center gap-2 text-sm font-medium text-slate-300">
                {displayTicker(data.ticker)} · {intervalOption(interval).label}
                {/* Hidden while the requested bar size has no data: `data` is
                    then the previous interval's series, and its bar count
                    would describe a chart that is not on screen. */}
                {!noDataForInterval && (
                  <span className="text-xs font-normal text-slate-500">
                    {intervalOption(interval).barsPerSession === 1
                      ? t('chart.sessions', { count: data.history.length })
                      : t('chart.bars', { count: data.history.length })}
                  </span>
                )}
                {loading && (
                  <Loader2 size={14} className="animate-spin text-slate-500" />
                )}
              </span>
              <div className="flex flex-wrap items-center gap-2">
                <div
                  role="group"
                  aria-label={t('chart.intervalGroup')}
                  title={t('chart.intervalHint')}
                  className="flex overflow-hidden rounded-lg border border-slate-700"
                >
                  {INTERVAL_OPTIONS.map((option) => (
                    <button
                      key={option.key}
                      type="button"
                      onClick={() => selectInterval(option.key)}
                      aria-pressed={interval === option.key}
                      title={t('chart.intervalTitle', { interval: option.label })}
                      className={
                        'px-2.5 py-1 text-xs font-medium transition-colors ' +
                        (interval === option.key
                          ? 'bg-slate-700 text-slate-100'
                          : 'bg-slate-900 text-slate-400 hover:bg-slate-800 hover:text-slate-200')
                      }
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
                <div
                  role="group"
                  aria-label={t('chart.timeRangeGroup')}
                  title={t('chart.timeRangeHint')}
                  className="flex overflow-hidden rounded-lg border border-slate-700"
                >
                  {rangesFor(interval).map(({ key }) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => selectRange(key)}
                      aria-pressed={range === key}
                      title={
                        key === 'MAX'
                          ? t('chart.rangeTitleMax')
                          : t('chart.rangeTitleLast', { range: key })
                      }
                      className={
                        'px-2.5 py-1 text-xs font-medium transition-colors ' +
                        (range === key
                          ? 'bg-slate-700 text-slate-100'
                          : 'bg-slate-900 text-slate-400 hover:bg-slate-800 hover:text-slate-200')
                      }
                    >
                      {key}
                    </button>
                  ))}
                </div>
              </div>
            </div>
            {/* On an intraday chart, say plainly what is different: the bars are
                fetched live (the app stores only end-of-day history, so how far
                back they go is capped), and the daily-calibrated method overlays
                are switched off rather than silently recomputed on the wrong
                bar size. The rating in the header stays the daily one. */}
            {data.intraday && !noDataForInterval && (
              <p className="mb-2 px-1 text-xs text-slate-500">
                {t('chart.intradayNote', {
                  from: data.historyStart ?? '—',
                  interval: intervalOption(interval).label,
                })}
              </p>
            )}
            {/* The hollow last candle is today's session so far: say so, and
                that the analysis has not looked at it. */}
            {formingCandle && data.live && !noDataForInterval && (
              <p className="mb-2 px-1 text-xs text-slate-500">
                {t('live.chartNote', { time: fmtLiveTime(data.live.asOf) })}
              </p>
            )}
            {noDataForInterval ? (
              // Stand in for the chart rather than for the page: the bar-size
              // buttons above stay on screen, so getting back to 1D is one
              // click away.
              <NoIntradayState ticker={ticker} interval={interval} />
            ) : (
              <>
                <ChartMethodLegend
                  items={legendItems}
                  onToggle={toggleChartMethod}
                />
                <div className="h-[300px] w-full sm:h-[420px]">
                  <StockChart
                    key={`${ticker}:${interval}`}
                    candles={data.history}
                    signals={vsaChartSignals}
                    overlays={overlays}
                    tradeMarkers={showPersonalTrades ? personalTradeMarkers : undefined}
                    forming={formingCandle}
                    onSpanSettled={handleSpanSettled}
                    preserveViewRef={preserveViewRef}
                  />
                </div>
              </>
            )}
          </Card>
          {institutional.supported && <InstitutionalHoldingsCard key={ticker}
            data={institutional.data} loading={institutional.loading}
            failed={institutional.failed} onRetry={institutional.retry}
          />}
          <InsiderActivityCard
            data={insiderData}
            loading={insiderLoading}
            includeAll={includeAllInsider}
            onToggleIncludeAll={setIncludeAllInsider}
            error={insiderError}
            onRefresh={marketOfTicker(ticker) === GPW_MARKET ? refreshInsiders : undefined}
          />
          {CLASSIC_VSA_ENABLED && <RatingHistoryCard ticker={ticker} />}
          <DeferredSection title={t('chart.simulation.title')}>
            <TradeSimulationCard ticker={ticker} />
          </DeferredSection>
          <DeferredSection title={t('journal.title')}>
            <JournalPanel ticker={ticker} data={data} overlays={overlays} signals={vsaChartSignals} loading={loading} />
          </DeferredSection>
          {stockHoldings}
        </div>

        {/* Right: consolidated summary, volume, fundamentals / investment /
            rating / AI insight */}
        <div className="flex flex-col gap-4">
          <DeferredSection title={t('chart.summary.title')}>
            <AnalyticsSummaryCard ticker={ticker} />
          </DeferredSection>
          <DeferredSection title={t('chart.volume.title')}>
            <VolumeSection ticker={ticker} />
          </DeferredSection>
          <DeferredSection title={t('chart.fundamentals.title')}>
            <FundamentalsSection ticker={ticker} sector={data.sector} />
          </DeferredSection>
          {CLASSIC_VSA_ENABLED && (
          <RatingCard
            currentRating={data.currentRating}
            ratingChange={data.ratingChange}
            weeklyRating={data.weeklyRating ?? null}
            weeklySignal={data.weeklySignal ?? null}
            weeklyAgreement={data.weeklyAgreement ?? null}
          />
          )}
          {CLASSIC_VSA_ENABLED && <AiAnalysisCard ticker={ticker} />}
          {CLASSIC_VSA_ENABLED && <TrustScoreCard ticker={ticker} />}
        </div>
      </div>
    </div>
  )
}
