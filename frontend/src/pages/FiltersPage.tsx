// Filters page — a full stock screener over the VSA ranking with saved
// presets. All criteria are applied server-side by GET /api/stocks/ranking
// (sector, rating band, signal + recency, price range, liquidity); a named
// combination can be saved as a preset and re-run in one click.

import { CLASSIC_VSA_ENABLED } from '../lib/methodStatus'
import { cloneElement, useEffect, useId, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { BookmarkPlus, Loader2, RotateCcw, X } from 'lucide-react'
import { Card, InfoTip, Pagination } from '../components/ui'
import { ColumnPicker } from '../components/ColumnPicker'
import { InstitutionalReportsBrowser } from '../components/InstitutionalReportsBrowser'
import { RankingCardList, RankingTable } from '../components/RankingTable'
import { SessionNote } from '../components/SessionNote'
import { LiveNote } from '../components/LivePrice'
import { SortMenu } from '../components/SortMenu'
import { useRanking, type RankingParams } from '../hooks/useRanking'
import { useCompanies } from '../hooks/useCompanies'
import { useFilterPresets } from '../hooks/useFilterPresets'
import { useMarketScope } from '../hooks/useMarkets'
import { ALL_MARKETS, GPW_MARKET } from '../lib/markets'
import { currencyLabel, fmtMoney } from '../lib/format'
import {
  sortOptionsFrom,
  useRankingColumns,
} from '../hooks/useRankingColumns'
import { useTableSort } from '../hooks/useTableSort'
import { useUrlState, textParam, booleanParam, numberParam, enumParam } from '../hooks/useUrlState'
import { RANKING_SORT_KEYS, sortParam } from '../lib/urlSort'
import { initialSortDir, tableMinWidth, toRenderColumns, type RankingColumn } from '../lib/rankingColumns'
import type { InsiderActivity, RankingSortKey } from '../api/stocksApi'
import type { SignalVerdict } from '../types'
import { SIGNAL_OPTIONS } from '../lib/filterOptions'
import {
  EMPTY_FILTERS,
  NEAR_52W_PCT,
  createPreset,
  filtersActive,
  range52wParams,
  type FilterPreset,
  type Range52w,
  type ScreenFilters,
} from '../lib/filterPresets'

const PAGE_SIZE = 25
const FILTER_KEYS = Object.keys(EMPTY_FILTERS) as (keyof ScreenFilters)[]
const INSIDER_PERIODS = [1, 7, 30, 90, EMPTY_FILTERS.insiderDays, 180, 365]
const warsawDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Warsaw' })

const INSIDER_ACTIVITIES: InsiderActivity[] = ['all', 'any', 'buy', 'sell', 'netBuy', 'netSell']
const INSIDER_SORT_KEYS = ['insiderLatestTransaction', 'insiderTotalValue', 'insiderValueLast30Days'] as const
const isInsiderSort = (key: RankingSortKey) => INSIDER_SORT_KEYS.some((value) => value === key)
const INSIDER_SORT_COLUMNS: RankingColumn[] = INSIDER_SORT_KEYS.map((key) => ({
  id: key, sortKey: key, labelKey: `insiderFilters.${key}`,
  infoKey: 'insiderFilters.sortInfo', align: 'right', sortAscFirst: false,
  defaultVisible: true, width: 170,
  cell: (row, { t }) => {
    const summary = row.insiderActivity
    if (!summary) return '—'
    if (key === 'insiderLatestTransaction') return summary.latestTransactionDate ?? '—'
    const value = key === 'insiderTotalValue' ? summary.totalValuePln : summary.valueLast30DaysPln
    return value == null ? t('insiderFilters.unknown') : fmtMoney(value, 'PLN')
  },
}))
const INSIDER_COLUMN: RankingColumn = {
  id: 'insiderActivity',
  labelKey: 'insiderFilters.amounts',
  infoKey: 'insiderFilters.info',
  sortKey: null,
  align: 'right',
  sortAscFirst: false,
  defaultVisible: true,
  width: 260,
  cell: (row, { t }) => {
    const summary = row.insiderActivity
    if (!summary) return '—'
    const sales = summary.salesValuePln
    const money = (value: number | null) => value === null ? t('insiderFilters.unknown') : fmtMoney(value, 'PLN')
    return (
      <div className="space-y-1 text-xs tabular-nums">
        <div className="text-emerald-400">
          {t('insider.purchases')}: {money(summary.purchasesValuePln)}
          <span className="block text-[10px] text-slate-500">
            {t('insider.tradesAndShares', { count: summary.purchasesCount, shares: summary.purchasesShares.toLocaleString('en-US') })}
          </span>
        </div>
        <div className="text-rose-400">
          {t('insider.sales')}: {money(sales ? -sales : sales)}
          <span className="block text-[10px] text-slate-500">
            {t('insider.tradesAndShares', { count: summary.salesCount, shares: summary.salesShares.toLocaleString('en-US') })}
          </span>
        </div>
        <div>{t('insider.netBalance')}: {money(summary.netValuePln)}</div>
      </div>
    )
  },
}

const RECENCY_OPTIONS = [
  { value: null, label: 'Any time' },
  { value: 3, label: '≤ 3 days' },
  { value: 5, label: '≤ 5 days' },
  { value: 10, label: '≤ 10 days' },
  { value: 20, label: '≤ 20 days' },
] as const

const VOLUME_OPTIONS = [
  { value: null, label: 'Any' },
  { value: 10_000, label: '≥ 10k' },
  { value: 50_000, label: '≥ 50k' },
  { value: 100_000, label: '≥ 100k' },
  { value: 500_000, label: '≥ 500k' },
] as const

const RANGE_52W_OPTIONS: { value: Range52w; label: string }[] = [
  { value: 'any', label: 'Anywhere' },
  { value: 'newHigh', label: 'New 52-week high' },
  { value: 'nearHigh', label: `Within ${NEAR_52W_PCT}% of high` },
  { value: 'nearLow', label: `Within ${NEAR_52W_PCT}% of low` },
  { value: 'newLow', label: 'New 52-week low' },
]

const inputClass =
  'w-full rounded-lg border border-slate-800 bg-slate-950 px-3 py-2 text-sm text-slate-200 placeholder:text-slate-500 focus:border-emerald-500/50 focus:outline-none'

const EXTRA_FILTER_GROUPS = [
  { title: 'market', fields: [
    { key: 'minPriceChangePct', min: -100, step: 0.01, info: 'priceChangeInfo' },
    { key: 'maxPriceChangePct', min: -100, step: 0.01, info: 'priceChangeInfo' },
    { key: 'maxVolume', min: 0, step: 1, info: 'volumeInfo' },
    { key: 'minCombinedScore', min: 0, max: 100, step: 1, info: 'scoreInfo' },
    { key: 'maxCombinedScore', min: 0, max: 100, step: 1, info: 'scoreInfo' },
  ] },
  { title: 'insiders', fields: [
    { key: 'minInsiderTrades', min: 1, step: 1, info: 'tradesInfo' },
    { key: 'maxInsiderTradeAge', min: 0, max: 365, step: 1, info: 'ageInfo' },
    { key: 'minInsiderValueLast30Days', min: 0, step: 0.01, info: 'value30Info' },
  ] },
] satisfies { title: string; fields: {
  key: keyof Pick<ScreenFilters, 'minPriceChangePct' | 'maxPriceChangePct' | 'maxVolume'
    | 'minCombinedScore' | 'maxCombinedScore' | 'minInsiderTrades'
    | 'maxInsiderTradeAge' | 'minInsiderValueLast30Days'>
  min: number; max?: number; step: number; info: string
}[] }[]

const hasInsiderFilter = (filters: ScreenFilters) => filters.insiderActivity !== 'all'
  || filters.minInsiderValue !== null || filters.minInsiderTrades !== null
  || filters.maxInsiderTradeAge !== null || filters.minInsiderValueLast30Days !== null

/** Labelled wrapper so every control lines up in the filter grid. */
function Field({
  label,
  info,
  children,
}: {
  label: string
  info?: string
  children: React.ReactElement<{ id?: string }>
}) {
  const id = useId()
  return (
    <div className="flex flex-col gap-1.5">
      <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
        <label htmlFor={id}>{label}</label>
        {info && <InfoTip text={info} />}
      </span>
      {cloneElement(children, { id })}
    </div>
  )
}

/** Parse a number input's value; empty/invalid → null (no filter). */
function numOrNull(raw: string): number | null {
  if (raw.trim() === '') return null
  const n = Number(raw)
  return Number.isFinite(n) && n >= 0 ? n : null
}

const URL_FIELDS = {
  institutionalTicker: textParam(),
  q: textParam(), sector: textParam('all'),
  minRating: numberParam(0, { max: 100, integer: true }), maxRating: numberParam(100, { max: 100, integer: true }),
  signal: enumParam<SignalVerdict | 'all'>('all', SIGNAL_OPTIONS),
  maxDaysSinceSignal: numberParam(null, { integer: true }),
  minPrice: numberParam(null), maxPrice: numberParam(null), minVolume: numberParam(null, { integer: true }),
  maxVolume: numberParam(null, { integer: true }),
  minPriceChangePct: numberParam(null, { min: -100 }),
  maxPriceChangePct: numberParam(null, { min: -100 }),
  minCombinedScore: numberParam(null, { max: 100, integer: true }),
  maxCombinedScore: numberParam(null, { max: 100, integer: true }),
  range52w: enumParam<Range52w>('any', ['any', 'newHigh', 'nearHigh', 'newLow', 'nearLow']),
  weeklyConfirms: booleanParam(),
  insiderActivity: enumParam<InsiderActivity>('all', INSIDER_ACTIVITIES),
  insiderEnd: textParam(),
  insiderDays: numberParam(EMPTY_FILTERS.insiderDays, { min: 1, max: 365, integer: true }),
  minInsiderValue: numberParam(null),
  minInsiderTrades: numberParam(null, { min: 1, integer: true }),
  maxInsiderTradeAge: numberParam(null, { max: 365, integer: true }),
  minInsiderValueLast30Days: numberParam(null),
  sort: sortParam<RankingSortKey>(null, [...RANKING_SORT_KEYS, ...INSIDER_SORT_KEYS]),
}

export function FiltersPage() {
  const navigate = useNavigate()
  const { t } = useTranslation()

  const url = useUrlState(URL_FIELDS)
  const filters = useMemo(() => Object.fromEntries(
    FILTER_KEYS.map((key) => [key, url.state[key]]),
  ) as unknown as ScreenFilters, [url.state])
  const setFilters = (action: React.SetStateAction<ScreenFilters>) => url.setState((previous) => ({
    ...previous, ...(typeof action === 'function' ? action(previous) : action),
  }))
  // Debounced copy — typing in the text/number inputs shouldn't fire a
  // request per keystroke.
  const [applied, setApplied] = useState<ScreenFilters>(filters)
  const { sort, onHeaderSort, onSort, onSortDirChange, onRemoveLevel, key: sortStateKey } =
    useTableSort<RankingSortKey>({ key: 'currentRating', dir: 'desc' }, initialSortDir, undefined, url.field('sort'))
  const sortingInsiders = sort.some((level) => isInsiderSort(level.key))
  const [page, setPage] = useState(1)

  const presetStore = useFilterPresets()
  const { owner, presets, loading: presetsLoading, busy: presetsBusy } = presetStore
  const [draft, setDraft] = useState<{ owner: typeof owner; name: string; attempt?: FilterPreset } | null>(null)
  const saving = draft !== null && draft.owner === owner
  const presetName = saving ? draft.name : ''
  // Preset the current filter values came from (highlight its chip).
  const [activePresetId, setActivePresetId] = useState<string | null>(null)

  useEffect(() => {
    const timer = setTimeout(() => setApplied(previous =>
      FILTER_KEYS.every(key => previous[key] === filters[key]) ? previous : filters,
    ), 300)
    return () => clearTimeout(timer)
  }, [filters])

  // The screen follows the top bar's market ("all" allowed).
  const { market, markets } = useMarketScope({ allowAll: true })
  const marketParam = market && market !== GPW_MARKET ? market : undefined
  // Price bounds are compared with each stock's own price, so the label says
  // which currency that is — or that it varies.
  // Within one market the bound is in that market's own currency. Across
  // pooled markets it cannot be: "at least 100" would mean złoty, dollars or
  // *pence* depending on the row, so the backend reads it as złoty and the
  // label says so (`_query_ranking`, backend-python/app/routers/stocks.py).
  const priceUnit =
    market === ALL_MARKETS
      ? t('markets.pricePln')
      : currencyLabel(markets?.find((m) => m.id === market)?.currency ?? 'PLN')
  // Why the pooled bound is in złoty — the label alone would read as arbitrary.
  const priceInfo = market === ALL_MARKETS ? t('markets.sortedInPln') : undefined

  // Back to page 1 whenever the effective query changes.
  useEffect(() => {
    setPage(1)
  }, [applied, sortStateKey, marketParam])

  const set = <K extends keyof ScreenFilters>(key: K, value: ScreenFilters[K]) => {
    setFilters((f) => ({ ...f, [key]: value }))
    setActivePresetId(null)
  }

  const setInsiderWindow = (window: Partial<Pick<ScreenFilters, 'insiderEnd' | 'insiderDays'>>) => {
    setFilters((f) => ({
      ...f, ...window,
      insiderActivity: f.insiderActivity === 'all' && !sortingInsiders ? 'any' : f.insiderActivity,
    }))
    setActivePresetId(null)
  }

  // Distinct sectors from the tracked-companies list, alphabetical.
  const { companies, loading: companiesLoading, error: companiesError } = useCompanies()
  const sectors = useMemo(() => {
    const set = new Set<string>()
    for (const c of companies) if (c.sector) set.add(c.sector)
    return [...set].sort((a, b) => a.localeCompare(b))
  }, [companies])

  const showInsiders = sortingInsiders || hasInsiderFilter(applied)
  const periodChoices = INSIDER_PERIODS.includes(filters.insiderDays)
    ? INSIDER_PERIODS : [...INSIDER_PERIODS, filters.insiderDays].sort((a, b) => a - b)

  const rankingParams = useMemo<RankingParams>(
    () => ({
      page,
      pageSize: PAGE_SIZE,
      sort,
      q: applied.q.trim() || undefined,
      minRating: CLASSIC_VSA_ENABLED ? applied.minRating || undefined : undefined,
      maxRating: CLASSIC_VSA_ENABLED && applied.maxRating < 100 ? applied.maxRating : undefined,
      signal: CLASSIC_VSA_ENABLED ? applied.signal : 'all',
      sector: applied.sector !== 'all' ? applied.sector : undefined,
      maxDaysSinceSignal: CLASSIC_VSA_ENABLED ? applied.maxDaysSinceSignal ?? undefined : undefined,
      minPrice: applied.minPrice ?? undefined,
      maxPrice: applied.maxPrice ?? undefined,
      minVolume: applied.minVolume ?? undefined,
      maxVolume: applied.maxVolume ?? undefined,
      minPriceChangePct: applied.minPriceChangePct ?? undefined,
      maxPriceChangePct: applied.maxPriceChangePct ?? undefined,
      minCombinedScore: applied.minCombinedScore ?? undefined,
      maxCombinedScore: applied.maxCombinedScore ?? undefined,
      ...range52wParams(applied.range52w),
      weeklyConfirms: CLASSIC_VSA_ENABLED ? applied.weeklyConfirms || undefined : undefined,
      insiderActivity: applied.insiderActivity !== 'all' ? applied.insiderActivity : undefined,
      insiderEnd: showInsiders && applied.insiderEnd || undefined,
      insiderDays: showInsiders ? applied.insiderDays : undefined,
      minInsiderValue: applied.minInsiderValue ?? undefined,
      minInsiderTrades: applied.minInsiderTrades ?? undefined,
      maxInsiderTradeAge: applied.maxInsiderTradeAge ?? undefined,
      minInsiderValueLast30Days: applied.minInsiderValueLast30Days ?? undefined,
      market: marketParam,
    }),
    [page, sort, applied, marketParam, showInsiders],
  )

  const { data, total, loading, error, refetch } = useRanking(rankingParams, {
    enabled: market !== null,
  })
  const rows = data ?? []
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const anyActive = filtersActive(filters)

  const openTicker = (ticker: string) => navigate(`/stock/${ticker.toLowerCase()}`)

  // Which columns to show — shared with the Dashboard and Watchlist, and used
  // by both the wide table and the card list below `lg`.
  const columns = useRankingColumns()
  const renderColumns = useMemo(
    () => showInsiders ? [...columns.renderColumns, ...toRenderColumns([...INSIDER_SORT_COLUMNS, INSIDER_COLUMN], t)] : columns.renderColumns,
    [columns.renderColumns, showInsiders, t],
  )
  const sortOptions = useMemo(
    () => [
      ...sortOptionsFrom(columns.renderColumns, sort, t),
      ...INSIDER_SORT_KEYS.map((key) => ({ key, label: t(`insiderFilters.${key}`) })),
    ],
    [columns.renderColumns, sort, t],
  )

  const applyPreset = (preset: FilterPreset) => {
    url.setState((previous) => ({
      ...previous, ...preset.filters,
      sort: preset.filters.insiderActivity !== 'all'
        ? [{ key: 'insiderLatestTransaction', dir: 'desc' }] : previous.sort,
    }))
    setActivePresetId(preset.id)
  }

  const deletePreset = async (id: string) => {
    if (await presetStore.remove(id)) {
      setActivePresetId((current) => current === id ? null : current)
    }
  }

  const saveCurrentPreset = async () => {
    const name = presetName.trim()
    if (!name || presetsBusy) return
    // Keep the same ID on retry if the server saved it but the reply was lost.
    const attempted = draft?.attempt
    const preset = attempted?.name === name && JSON.stringify(attempted.filters) === JSON.stringify(filters)
      ? attempted : createPreset(name, filters)
    setDraft({ owner, name, attempt: preset })
    if (await presetStore.save(preset)) {
      setActivePresetId(preset.id)
      setDraft(null)
    }
  }

  const clearFilters = () => {
    url.setState((previous) => ({
      ...previous, ...EMPTY_FILTERS,
      sort: previous.sort.some((level) => isInsiderSort(level.key))
        ? [{ key: 'currentRating', dir: 'desc' }] : previous.sort,
    }))
    setActivePresetId(null)
  }

  return (
    <div className="space-y-4 p-4 md:p-6">
      {/* Header */}
      <div>
        <h2 className="text-lg font-semibold text-slate-100">
          Filters — screen the market your way
        </h2>
        <p className="mt-1 max-w-3xl text-sm leading-relaxed text-slate-400">
          Combine sector, price, liquidity and insider activity criteria to
          screen every tracked stock. Save a combination as a preset to re-run
          it with one click.
        </p>
      </div>

      <InstitutionalReportsBrowser companies={companies} loading={companiesLoading}
        error={companiesError} ticker={url.state.institutionalTicker}
        onSelect={ticker => url.setState(previous => ({ ...previous, institutionalTicker: ticker }))} />

      {/* Saved presets */}
      <Card className="flex flex-wrap items-center gap-2 px-4 py-3">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
          {t('filterPresets.title')}
        </span>
        {presetsLoading && <span role="status" className="text-xs text-slate-400">{t('filterPresets.loading')}</span>}
        {presets.length === 0 && !presetsLoading && !presetStore.error && !saving && (
          <span className="text-xs text-slate-500">
            {t('filterPresets.empty')}
          </span>
        )}
        {presets.map((p) => (
          <span
            key={p.id}
            className={
              'inline-flex items-center overflow-hidden rounded-lg border text-xs transition-colors ' +
              (p.id === activePresetId
                ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                : 'border-slate-700 bg-slate-900 text-slate-300')
            }
          >
            <button
              type="button"
              onClick={() => applyPreset(p)}
              className="px-2.5 py-1.5 font-medium hover:bg-slate-800"
              title={t('filterPresets.apply', { name: p.name })}
            >
              {p.name}
            </button>
            <button
              type="button"
              onClick={() => deletePreset(p.id)}
              className="border-l border-slate-700/60 px-1.5 py-1.5 text-slate-500 hover:bg-rose-500/10 hover:text-rose-400"
              disabled={presetsBusy}
              aria-label={t('filterPresets.delete', { name: p.name })}
              title={t('filterPresets.delete', { name: p.name })}
            >
              <X size={12} />
            </button>
          </span>
        ))}

        <span className="ml-auto flex flex-wrap items-center gap-2">
          {presetStore.importableCount > 0 && (
            <button type="button" disabled={presetsBusy}
              onClick={() => void presetStore.importLocal()}
              className="rounded-lg border border-slate-800 px-2 py-1.5 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-50">
              {t('filterPresets.copy', { count: presetStore.importableCount })}
            </button>
          )}
          {saving ? (
            <>
              <input
                autoFocus
                value={presetName}
                aria-label={t('filterPresets.name')}
                maxLength={owner === null ? undefined : 120}
                disabled={presetsBusy}
                onChange={(e) => setDraft({ owner, name: e.target.value })}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') saveCurrentPreset()
                  if (e.key === 'Escape') setDraft(null)
                }}
                placeholder={t('filterPresets.name')}
                className="w-44 rounded-lg border border-slate-800 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 focus:border-emerald-500/50 focus:outline-none"
              />
              <button
                type="button"
                onClick={saveCurrentPreset}
                disabled={!presetName.trim() || presetsBusy}
                className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {t('filterPresets.save')}
              </button>
              <button
                type="button"
                disabled={presetsBusy}
                onClick={() => setDraft(null)}
                className="rounded-lg border border-slate-800 px-2 py-1.5 text-xs text-slate-400 hover:bg-slate-800"
              >
                {t('filterPresets.cancel')}
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => setDraft({ owner, name: '' })}
              disabled={!anyActive || presetsBusy}
              title={
                anyActive
                  ? t('filterPresets.saveCurrent')
                  : t('filterPresets.setFilter')
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <BookmarkPlus size={13} /> {t('filterPresets.savePreset')}
            </button>
          )}
        </span>
        {!presetsLoading && <p className="w-full text-xs text-slate-400">
          {t(owner === null ? 'filterPresets.guest' : 'filterPresets.account')}
        </p>}
        {presetStore.error && <div role="alert" className="w-full text-xs text-rose-400">
          {t(`filterPresets.errors.${presetStore.error}`)}
          {owner !== null && <button type="button"
            onClick={presetStore.error === 'account_changed' ? () => window.location.reload() : presetStore.reload}
            className="ml-2 underline">
            {t(presetStore.error === 'account_changed' ? 'filterPresets.refreshPage' : 'filterPresets.reload')}
          </button>}
        </div>}
      </Card>

      {/* Filter controls */}
      <Card className="px-4 py-4">
        <div className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
          <Field label="Search">
            <input
              value={filters.q}
              onChange={(e) => set('q', e.target.value)}
              placeholder="Ticker or name…"
              className={inputClass}
            />
          </Field>

          <Field label="Sector">
            <select
              value={filters.sector}
              onChange={(e) => set('sector', e.target.value)}
              className={inputClass}
            >
              <option value="all">All sectors</option>
              {sectors.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </Field>

          {CLASSIC_VSA_ENABLED && (
          <Field
            label="Signal"
            info="Verdict from the most recent VSA pattern: Spring / SOS → Strong Buy, Successful Test → Buy, No Demand → Sell, Upthrust / SOW → Strong Sell."
          >
            <select
              value={filters.signal}
              onChange={(e) => set('signal', e.target.value as SignalVerdict | 'all')}
              className={inputClass}
            >
              {SIGNAL_OPTIONS.map((s) => (
                <option key={s} value={s}>
                  {s === 'all' ? 'All signals' : s}
                </option>
              ))}
            </select>
          </Field>
          )}

          {CLASSIC_VSA_ENABLED && (
          <Field
            label="Signal age"
            info="Only stocks whose last VSA pattern fired within this many sessions. Fresh signals matter most in VSA — old ones fade."
          >
            <select
              value={filters.maxDaysSinceSignal ?? ''}
              onChange={(e) =>
                set(
                  'maxDaysSinceSignal',
                  e.target.value === '' ? null : Number(e.target.value),
                )
              }
              className={inputClass}
            >
              {RECENCY_OPTIONS.map((o) => (
                <option key={o.label} value={o.value ?? ''}>
                  {o.label}
                </option>
              ))}
            </select>
          </Field>
          )}

          <Field
            label="52-week range"
            info="Where the last close sits between the 52-week low and high. Breakouts to new highs and stocks scraping their lows are the classic screens; VSA reads a new high on heavy volume as possible distribution, not automatic strength."
          >
            <select
              value={filters.range52w}
              onChange={(e) => set('range52w', e.target.value as Range52w)}
              className={inputClass}
            >
              {RANGE_52W_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </Field>

          {CLASSIC_VSA_ENABLED && (
          <Field
            label="Weekly timeframe"
            info="Multi-timeframe confirmation. The stored daily bars are resampled into weekly candles and run through the same VSA engine; 'Confirms daily' keeps only stocks whose weekly verdict leans the same way as the daily one (both bullish, or both bearish). VSA traders treat a daily signal the weekly chart agrees with as far more reliable. Stocks with under ~30 weeks of stored history have no weekly reading and are excluded by this filter."
          >
            <select
              value={filters.weeklyConfirms ? 'confirms' : 'any'}
              onChange={(e) => set('weeklyConfirms', e.target.value === 'confirms')}
              className={inputClass}
            >
              <option value="any">Any</option>
              <option value="confirms">Confirms daily</option>
            </select>
          </Field>
          )}

          <Field
            label="Min. volume"
            info="20-session median volume (shares) — a liquidity floor so thinly traded stocks are excluded."
          >
            <select
              value={filters.minVolume ?? ''}
              onChange={(e) =>
                set('minVolume', e.target.value === '' ? null : Number(e.target.value))
              }
              className={inputClass}
            >
              {VOLUME_OPTIONS.map((o) => (
                <option key={o.label} value={o.value ?? ''}>
                  {o.label}
                </option>
              ))}
            </select>
          </Field>

          {CLASSIC_VSA_ENABLED && (
          <Field
            label="Rating from"
            info="Lower bound of the VSA rating band (0–100). Above 70 = strong accumulation."
          >
            <input
              type="number"
              min={0}
              max={100}
              value={filters.minRating || ''}
              onChange={(e) =>
                set('minRating', Math.min(100, Math.max(0, numOrNull(e.target.value) ?? 0)))
              }
              placeholder="0"
              className={inputClass}
            />
          </Field>
          )}

          {CLASSIC_VSA_ENABLED && (
          <Field
            label="Rating to"
            info="Upper bound of the VSA rating band. Below 30 = distribution (weakness) — useful for finding short candidates."
          >
            <input
              type="number"
              min={0}
              max={100}
              value={filters.maxRating < 100 ? filters.maxRating : ''}
              onChange={(e) =>
                set(
                  'maxRating',
                  Math.min(100, Math.max(0, numOrNull(e.target.value) ?? 100)),
                )
              }
              placeholder="100"
              className={inputClass}
            />
          </Field>
          )}

          <Field label={`Price from (${priceUnit})`} info={priceInfo}>
            <input
              type="number"
              min={0}
              step="0.01"
              value={filters.minPrice ?? ''}
              onChange={(e) => set('minPrice', numOrNull(e.target.value))}
              placeholder="Any"
              className={inputClass}
            />
          </Field>

          <Field label={`Price to (${priceUnit})`} info={priceInfo}>
            <input
              type="number"
              min={0}
              step="0.01"
              value={filters.maxPrice ?? ''}
              onChange={(e) => set('maxPrice', numOrNull(e.target.value))}
              placeholder="Any"
              className={inputClass}
            />
          </Field>

          <Field label={t('insiderFilters.activity')} info={t('insiderFilters.info')}>
            <select
              value={filters.insiderActivity}
              onChange={(e) => {
                const activity = e.target.value as InsiderActivity
                url.setState((previous) => ({
                  ...previous, insiderActivity: activity,
                  sort: activity !== 'all' && !isInsiderSort(previous.sort[0]?.key ?? 'currentRating')
                    ? [{ key: 'insiderLatestTransaction', dir: 'desc' }] : previous.sort,
                }))
                setActivePresetId(null)
              }}
              className={inputClass}
            >
              {INSIDER_ACTIVITIES.map((activity) => (
                <option key={activity} value={activity}>{t(`insiderFilters.options.${activity}`)}</option>
              ))}
            </select>
          </Field>

          <Field label={t('insiderFilters.sort')} info={t('insiderFilters.sortInfo')}>
            <select
              value={isInsiderSort(sort[0].key) ? sort[0].key : ''}
              onChange={(e) => url.setState((previous) => ({
                ...previous,
                sort: [{ key: (e.target.value || 'currentRating') as RankingSortKey, dir: 'desc' }],
              }))}
              className={inputClass}
            >
              <option value="">{t('insiderFilters.defaultSort')}</option>
              {INSIDER_SORT_KEYS.map((key) => (
                <option key={key} value={key}>{t(`insiderFilters.${key}`)}</option>
              ))}
            </select>
          </Field>

          {isInsiderSort(sort[0].key) && (
            <Field label={t('insiderFilters.direction')}>
              <select value={sort[0].dir} className={inputClass}
                onChange={(e) => onSortDirChange(sort[0].key, e.target.value === 'asc' ? 'asc' : 'desc')}>
                <option value="desc">{t('common.sortDesc')}</option>
                <option value="asc">{t('common.sortAsc')}</option>
              </select>
            </Field>
          )}

          <Field label={t('insiderFilters.period')} info={t('insiderFilters.periodInfo')}>
            <select
              value={filters.insiderDays}
              onChange={(e) => setInsiderWindow({ insiderDays: Number(e.target.value) })}
              className={inputClass}
            >
              {periodChoices.map((days) => (
                <option key={days} value={days}>{t('insiderFilters.days', { count: days })}</option>
              ))}
            </select>
          </Field>

          <Field label={t('insiderFilters.end')} info={t('insiderFilters.endInfo')}>
            <input type="date" className={inputClass} value={filters.insiderEnd}
              min="1900-01-01" max={warsawDate.format(new Date())}
              onChange={(e) => setInsiderWindow({ insiderEnd: e.target.value })} />
          </Field>

          <Field label={t('insiderFilters.minValue')} info={t('insiderFilters.valueInfo')}>
            <input
              type="number"
              min={0}
              step="0.01"
              value={filters.minInsiderValue ?? ''}
              onChange={(e) => set('minInsiderValue', numOrNull(e.target.value))}
              placeholder={t('insiderFilters.anyValue')}
              className={inputClass}
            />
          </Field>

          <div className="flex items-end">
            <button
              type="button"
              onClick={clearFilters}
              disabled={!anyActive}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-sm text-slate-300 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <RotateCcw size={14} /> Clear all
            </button>
          </div>
        </div>
        <p className="mt-4 text-xs leading-relaxed text-slate-500">{t('insiderFilters.coverage')}</p>
        <p className="mt-2 text-xs leading-relaxed text-slate-500">{t('insiderFilters.sortInfo')}</p>
      </Card>

      <Card className="space-y-5 px-4 py-4">
        {EXTRA_FILTER_GROUPS.map((group) => (
          <fieldset key={group.title}>
            <legend className="mb-3 text-sm font-semibold text-slate-200">
              {t(`screenerFilters.${group.title}`)}
            </legend>
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
              {group.fields.map((field) => (
                <Field key={field.key} label={t(`screenerFilters.${field.key}`)} info={t(`screenerFilters.${field.info}`)}>
                  <input
                    type="number"
                    min={field.min}
                    max={field.max}
                    step={field.step}
                    value={filters[field.key] ?? ''}
                    onChange={(e) => {
                      const raw = e.target.value
                      const value = raw.trim() === '' ? NaN : Number(raw)
                      set(field.key, Number.isFinite(value) && value >= field.min
                        && (field.max === undefined || value <= field.max)
                        && (field.step !== 1 || Number.isInteger(value)) ? value : null)
                    }}
                    placeholder={t('screenerFilters.any')}
                    className={inputClass}
                  />
                </Field>
              ))}
            </div>
          </fieldset>
        ))}
      </Card>

      {/* Results */}
      {loading ? (
        <div className="flex items-center justify-center gap-2 py-24 text-slate-400">
          <Loader2 className="animate-spin" size={18} />
          Screening stocks…
        </div>
      ) : error ? (
        <div className="py-24 text-center text-sm text-rose-400">
          Failed to load: {error}{' '}
          <button
            type="button"
            onClick={refetch}
            className="ml-2 rounded-md border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800"
          >
            Retry
          </button>
        </div>
      ) : total === 0 ? (
        <div className="py-24 text-center text-sm text-slate-400">
          No stocks match these criteria.{' '}
          <button
            type="button"
            onClick={clearFilters}
            className="text-emerald-400 hover:underline"
          >
            Clear filters
          </button>
        </div>
      ) : (
        <>
          {/* Results toolbar: column picker plus the sort menu. The menu is
              shown on every screen — the wide table also sorts by its headers
              (shift-click adds a further level), but that gesture is
              invisible, so the menu is the discoverable way in. */}
          <div className="flex flex-wrap items-center justify-end gap-2">
            <SortMenu
              options={sortOptions}
              sort={sort}
              onSort={onSort}
              onSortDirChange={onSortDirChange}
              onRemoveLevel={onRemoveLevel}
            />
            <ColumnPicker
              value={columns.stored}
              order={columns.order}
              onToggle={columns.toggle}
              onMove={columns.move}
              onReset={columns.reset}
              customized={columns.customized}
              visibleCount={columns.count}
            />
          </div>

          <SessionNote rows={rows} enabled={market === ALL_MARKETS} />
          <LiveNote rows={rows} />

          <RankingTable
            columns={renderColumns}
            rows={rows}
            onOpen={openTicker}
            pooled={market === ALL_MARKETS}
            sort={sort}
            onSort={onHeaderSort}
            minWidth={tableMinWidth(renderColumns)}
          />

          <RankingCardList
            columns={renderColumns}
            rows={rows}
            onOpen={openTicker}
            pooled={market === ALL_MARKETS}
          />

          {/* Pager */}
          <div className="flex flex-wrap items-center justify-between gap-3 pb-2">
            <span className="text-xs text-slate-500">
              Showing {(page - 1) * PAGE_SIZE + 1}–
              {Math.min(page * PAGE_SIZE, total)} of {total} matching stocks
            </span>
            {totalPages > 1 && (
              <Pagination current={page} total={totalPages} onChange={setPage} />
            )}
          </div>
        </>
      )}
    </div>
  )
}
