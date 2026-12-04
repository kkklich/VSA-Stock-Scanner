import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode, type RefObject } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ApiError } from '../api/client'
import { portfolioRequest, type Instrument, type Portfolio, type PortfolioHistoryRange, type Portfolios, type Transaction } from '../api/portfoliosApi'
import { useAuth } from '../hooks/useAuth'
import { currencyLabel } from '../lib/format'
import { groupWalletValuations } from '../lib/portfolioValuations'
import { PortfolioOverview } from '../components/PortfolioOverview'
import { PortfolioStockHeatmap, PortfolioWalletHeatmap, type WalletHeatmapRange } from '../components/PortfolioWalletHeatmap'
import { PortfolioPositions, PortfolioTotals, PortfolioTransactionHistory } from '../components/PortfolioTables'
import { XtbWalletImport } from '../components/XtbWalletImport'

const input = 'w-full rounded-md border border-slate-700 bg-slate-950 p-2 text-sm'
const button = 'rounded-md border border-slate-700 px-3 py-2 text-sm hover:bg-slate-800 disabled:opacity-40'
const ACCOUNT_ID_MAX_LENGTH = 32
const ALL_WALLETS = 'all-wallets'
const INSTRUMENT_CACHE_MS = 5 * 60_000
type Save = (method: string, path: string, payload?: unknown) => Promise<boolean>
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Warsaw' }).format(new Date())

function walletLabel(wallet: Portfolio) {
  return [wallet.name, wallet.broker, wallet.brokerAccountId, wallet.brokerAccountCurrency].filter(Boolean).join(' · ')
}

function PortfolioForm({ portfolio, save, busy, close, nameInput }: {
  portfolio?: Portfolio; save: Save; busy: boolean; close?: () => void; nameInput?: RefObject<HTMLInputElement>
}) {
  const { t } = useTranslation()
  const [name, setName] = useState(portfolio?.name ?? '')
  const [broker, setBroker] = useState(portfolio?.broker ?? '')
  const [accountId, setAccountId] = useState(portfolio?.brokerAccountId ?? '')
  const [costMethod, setCostMethod] = useState(portfolio?.costMethod ?? 'fifo')
  const [editVersion] = useState(portfolio?.version)
  const changedElsewhere = !!portfolio && portfolio.version !== editVersion
  const id = useRef<string | null>(null)
  const isXtb = broker.trim().toUpperCase() === 'XTB'
  const brokerAccountId = (isXtb && accountId.trim()) || null
  const invalidAccountId = brokerAccountId !== null &&
    (brokerAccountId.length > ACCOUNT_ID_MAX_LENGTH || !/^[0-9]+$/.test(brokerAccountId))
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (invalidAccountId) return
    id.current ??= crypto.randomUUID()
    if (await save(portfolio ? 'PATCH' : 'POST', portfolio ? `/${portfolio.id}` : '', {
      ...(portfolio ? { version: editVersion } : { id: id.current }), name: name.trim(), broker: broker.trim(), costMethod,
      ...(brokerAccountId !== null || portfolio?.brokerAccountId ? { brokerAccountId } : {}),
    })) { setName(''); setBroker(''); setAccountId(''); id.current = null; close?.() }
  }
  return <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
    <label className="min-w-40 flex-1 text-sm">{t('portfolio.name')}<input ref={nameInput} autoFocus={!portfolio} className={input} required maxLength={80} value={name} disabled={busy} onChange={e => { setName(e.target.value); id.current = null }} /></label>
    <label className="min-w-40 flex-1 text-sm">{t('portfolio.broker')}<input className={input} required maxLength={80} value={broker} disabled={busy} onChange={e => { setBroker(e.target.value); id.current = null }} /></label>
    {isXtb && <label className="min-w-40 flex-1 text-sm">
      {t('portfolio.brokerAccountId')}
      <input className={input} inputMode="numeric" value={accountId} disabled={busy}
        aria-invalid={invalidAccountId} onChange={e => { setAccountId(e.target.value); id.current = null }} />
    </label>}
    <label className="min-w-40 flex-1 text-sm">{t('portfolio.costMethod')}<select className={input} disabled={busy} value={costMethod} onChange={e => { setCostMethod(e.target.value as Portfolio['costMethod']); id.current = null }}><option value="fifo">{t('portfolio.fifo')}</option><option value="moving_average">{t('portfolio.moving_average')}</option></select></label>
    <button className={button + ' text-emerald-400'} disabled={busy || changedElsewhere || invalidAccountId || !name.trim() || !broker.trim()}>{t(portfolio ? 'portfolio.save' : 'portfolio.createEmpty')}</button>
    {close && <button type="button" className={button} disabled={busy} onClick={close}>{t('portfolio.cancel')}</button>}
    {invalidAccountId && <p role="alert" className="w-full text-sm text-amber-400">{t('portfolio.errors.xtb_account_id_invalid')}</p>}
    {changedElsewhere && <p role="alert" className="w-full text-sm text-amber-400">{t('portfolio.editChanged')}</p>}
  </form>
}

function TradeForm({ portfolio, instruments, busy, save }: { portfolio: Portfolio; instruments: Instrument[]; busy: boolean; save: Save }) {
  const { t } = useTranslation()
  const [trade, setTrade] = useState({ ticker: '', date: today(), side: 'buy', quantity: '', price: '', fees: '0' })
  const id = useRef<string | null>(null)
  const instrument = instruments.find(i => i.ticker.toLowerCase() === trade.ticker.trim().toLowerCase())
  function edit(key: keyof typeof trade, value: string) { id.current = null; setTrade(prev => ({ ...prev, [key]: value })) }
  return <form className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" onSubmit={async event => {
    event.preventDefault()
    if (!instrument) return
    id.current ??= crypto.randomUUID()
    if (await save('POST', `/${portfolio.id}/transactions`, {
      ...trade, ticker: instrument.ticker, currency: instrument.currency, id: id.current, version: portfolio.version,
    })) { id.current = null; setTrade(prev => ({ ...prev, quantity: '', price: '', fees: '0' })) }
  }}>
    <label className="text-sm">{t('portfolio.side')}<select className={input} value={trade.side} disabled={busy} onChange={e => edit('side', e.target.value)}><option value="buy">{t('portfolio.buy')}</option><option value="sell">{t('portfolio.sell')}</option></select></label>
    <label className="text-sm">{t('portfolio.date')}<input className={input} type="date" required max={today()} value={trade.date} disabled={busy} onChange={e => edit('date', e.target.value)} /></label>
    <label className="text-sm">{t('portfolio.instrument')}<input className={input} list="portfolio-instruments" placeholder="KGH, AAPL.US…" required maxLength={20} value={trade.ticker} disabled={busy} onChange={e => edit('ticker', e.target.value)} /></label>
    <datalist id="portfolio-instruments">{instruments.map(i => <option key={i.ticker} value={i.ticker}>{i.name} · {i.market.toUpperCase()}</option>)}</datalist>
    <label className="text-sm">{t('portfolio.currency')}<input className={input} readOnly value={instrument ? currencyLabel(instrument.currency) : '—'} /></label>
    {(['quantity', 'price', 'fees'] as const).map(key => <label key={key} className="text-sm">{t(`portfolio.${key}`)}<input className={input} type="number" required min={key === 'fees' ? '0' : '0.00000001'} max="1000000000000" step="0.00000001" value={trade[key]} disabled={busy} onChange={e => edit(key, e.target.value)} /></label>)}
    <button className={button + ' self-end text-emerald-400'} disabled={busy || !instrument}>{t('portfolio.addTransaction')}</button>
    <p className="text-xs text-slate-400 sm:col-span-2 lg:col-span-4">{instrument ? `${instrument.name} · ${instrument.market.toUpperCase()} · ` : ''}{t('portfolio.tradeHint')}</p>
  </form>
}

function PortfolioDetail({ portfolio, instruments, save, busy, heatmap }: {
  portfolio: Portfolio; instruments: Instrument[]; save: Save; busy: boolean; heatmap?: ReactNode
}) {
  const { t } = useTranslation()
  const [editing, setEditing] = useState(false)
  async function remove(trade: Transaction) {
    if (window.confirm(t('portfolio.confirmTransaction'))) await save('DELETE', `/${portfolio.id}/transactions/${trade.id}?version=${portfolio.version}`)
  }
  return <div className="space-y-5">
    <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
      {editing ? <PortfolioForm portfolio={portfolio} save={save} busy={busy} close={() => setEditing(false)} /> : <div className="flex flex-wrap items-center gap-3">
        <div className="mr-auto">
          <h2 className="text-lg font-semibold">{portfolio.name}</h2>
          <p className="text-sm text-slate-400">{portfolio.broker} · {t(`portfolio.${portfolio.costMethod}`)}</p>
          {portfolio.brokerAccountId && <p className="text-sm text-slate-400">{t('portfolio.brokerAccountIdValue', { id: portfolio.brokerAccountId })}</p>}
          {portfolio.brokerAccountCurrency && <p className="text-sm text-slate-400">{t('portfolio.brokerAccountCurrencyValue', { currency: portfolio.brokerAccountCurrency })}</p>}
        </div>
        <button className={button} disabled={busy} onClick={() => setEditing(true)}>{t('portfolio.edit')}</button>
        <button className={button + ' text-rose-400'} disabled={busy} onClick={async () => { if (window.confirm(t('portfolio.confirmPortfolio', { name: portfolio.name }))) await save('DELETE', `/${portfolio.id}?version=${portfolio.version}`) }}>{t('portfolio.delete')}</button>
      </div>}
    </section>
    {heatmap}
    <PortfolioTotals totals={portfolio.totals} />
    <section className="rounded-xl border border-slate-800 p-4"><h3 className="mb-3 font-semibold">{t('portfolio.addTransaction')}</h3><TradeForm portfolio={portfolio} instruments={instruments} busy={busy} save={save} /></section>
    <PortfolioPositions positions={portfolio.positions} instruments={instruments} transactions={portfolio.transactions} />
    <PortfolioTransactionHistory transactions={portfolio.transactions} busy={busy} onRemove={remove} />
  </div>
}

interface ValuationRanges {
  historyRange: PortfolioHistoryRange
  walletRange: WalletHeatmapRange
}

function AllWalletsDetail({ wallets, instruments }: { wallets: Portfolio[]; instruments: Instrument[] }) {
  const { positions, totals, transactions } = useMemo(() => ({
    ...groupWalletValuations(wallets),
    transactions: wallets.flatMap(wallet => {
      const sourceWallet = { id: wallet.id, label: walletLabel(wallet) }
      return wallet.transactions.map(trade => ({ ...trade, sourceWallet }))
    }),
  }), [wallets])

  return <div className="space-y-5">
    <PortfolioTotals totals={totals} />
    <PortfolioPositions positions={positions} instruments={instruments} transactions={transactions} />
    <PortfolioTransactionHistory transactions={transactions} />
  </div>
}

function AccountPortfolios({ owner }: { owner: number }) {
  const { t, i18n } = useTranslation()
  const [snapshot, setSnapshot] = useState<{ data: Portfolios; ranges: ValuationRanges } | null>(null)
  const data = snapshot?.data
  const [ranges, setRanges] = useState<ValuationRanges>({ historyRange: '1w', walletRange: '1w' })
  const { historyRange, walletRange } = ranges
  const requestedRanges = useRef(ranges)
  const [instruments, setInstruments] = useState<Instrument[]>([])
  const [selected, setSelected] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [importBusy, setImportBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [stale, setStale] = useState(false)
  const [creating, setCreating] = useState(false)
  const createNameInput = useRef<HTMLInputElement>(null)
  const [saved, setSaved] = useState(false)
  const alive = useRef(true)
  const mutation = useRef(false)
  const importing = useRef(false)
  const importBusyChanged = useCallback((value: boolean) => { importing.current = value; setImportBusy(value) }, [])
  const request = useRef<AbortController | null>(null)
  const instrumentCache = useRef<{ items: Instrument[]; loadedAt: number } | null>(null)
  const write = useRef<AbortController | null>(null)
  const code = (e: unknown) => e instanceof ApiError && e.code ? e.code : 'failed'
  const clearAccountView = useCallback(() => {
    instrumentCache.current = null
    importing.current = false
    setImportBusy(false)
    setSnapshot(null)
    setInstruments([])
    setSelected('')
    setCreating(false)
    setSaved(false)
    setStale(true)
  }, [])
  const reload = useCallback(async (refreshInstruments = false) => {
    request.current?.abort()
    const abort = new AbortController()
    request.current = abort
    const range = requestedRanges.current
    const query = new URLSearchParams()
    if (range.historyRange !== '1w') query.set('historyRange', range.historyRange)
    if (range.walletRange !== '1d' && range.walletRange !== '1w') query.set('walletRange', range.walletRange)
    const path = query.size ? `?${query}` : ''
    setLoading(true)
    try {
      const cached = instrumentCache.current
      const reuseInstruments = !refreshInstruments && cached && Date.now() - cached.loadedAt < INSTRUMENT_CACHE_MS
      const [next, options] = await Promise.all([
        portfolioRequest<Portfolios>('GET', path, undefined, abort.signal, owner),
        reuseInstruments ? cached.items
          : portfolioRequest<Instrument[]>('GET', '/instruments', undefined, abort.signal, owner),
      ])
      if (abort.signal.aborted || !alive.current) return
      if (!reuseInstruments) instrumentCache.current = { items: options, loadedAt: Date.now() }
      setSnapshot({ data: next, ranges: range }); setInstruments(options); setStale(false)
      setError(current => current === 'account_changed' ? null : current)
      setSelected(current => current === ALL_WALLETS || next.items.some(p => p.id === current)
        ? current : next.items[0]?.id ?? '')
    } catch (failure) {
      if (!abort.signal.aborted && alive.current) {
        const failureCode = code(failure)
        if (failureCode === 'account_changed') clearAccountView()
        else setStale(true)
        setError(failureCode)
      }
    } finally {
      if (request.current === abort) request.current = null
      if (!abort.signal.aborted && alive.current) setLoading(false)
    }
  }, [owner, clearAccountView])
  function changeHistoryRange(range: PortfolioHistoryRange) {
    if (range === historyRange && (loading || snapshot?.ranges.historyRange === range)) return
    requestedRanges.current = { ...requestedRanges.current, historyRange: range }
    setRanges(requestedRanges.current)
    setError(null)
    void reload()
  }
  function changeWalletRange(range: WalletHeatmapRange) {
    const needsHistory = range !== '1d' && range !== '1w'
    const isLoaded = snapshot?.ranges.walletRange === range
    if (range === walletRange && (loading || isLoaded || !needsHistory)) return
    requestedRanges.current = { ...requestedRanges.current, walletRange: range }
    setRanges(requestedRanges.current)
    if (needsHistory && (!isLoaded || loading)) {
      setError(null)
      void reload()
    }
  }
  useEffect(() => {
    alive.current = true
    void reload()
    const refresh = () => { if (document.visibilityState === 'visible' && !mutation.current && !importing.current && !request.current) void reload() }
    const timer = window.setInterval(refresh, 60000)
    window.addEventListener('focus', refresh)
    return () => { alive.current = false; request.current?.abort(); write.current?.abort(); window.clearInterval(timer); window.removeEventListener('focus', refresh) }
  }, [reload])
  const save: Save = async (method, path, payload) => {
    if (mutation.current || importing.current || stale || loading) return false
    mutation.current = true; setBusy(true); setError(null); setSaved(false)
    const abort = new AbortController()
    write.current = abort
    try {
      await portfolioRequest(method, path, payload, abort.signal, owner)
      if (!alive.current || abort.signal.aborted) return false
      if (method === 'POST' && path === '') setSelected((payload as { id: string }).id)
      setSaved(true)
      await reload()
      return true
    } catch (failure) {
      if (alive.current && !abort.signal.aborted) {
        const failureCode = code(failure)
        if (failureCode === 'account_changed') clearAccountView()
        setError(failureCode)
        // Reload versions after a conflict; never silently replay a sale against newer holdings.
        if (failureCode === 'conflict') await reload()
      }
      return false
    } finally { mutation.current = false; if (alive.current) setBusy(false) }
  }
  const active = data?.items.find(p => p.id === selected)
  const activeHoldings = data?.summary?.wallets?.find(wallet => wallet.walletId === selected)?.holdings
  const disabled = busy || importBusy || stale || loading
  const showCreateForm = !!data && (creating || !data.items.length)
  const walletRangePending = walletRange !== '1d' && walletRange !== '1w' && snapshot?.ranges.walletRange !== walletRange
  const periodStatus: 'loading' | 'error' | undefined = walletRangePending ? (loading ? 'loading' : 'error') : undefined
  const heatmapControls = {
    currency: data?.summary?.currency ?? 'PLN', disabled: busy || importBusy, period: walletRange,
    periodStatus, onPeriodChange: changeWalletRange,
  }
  function selectWallet(id: string) {
    setSelected(id)
    setError(null)
    setSaved(false)
  }
  return <div className="space-y-5">
    <div className="flex flex-wrap items-center gap-3"><h1 className="mr-auto text-xl font-semibold">{t('portfolio.title')}</h1><button className={button} disabled={busy || importBusy || loading} onClick={() => { setError(null); void reload(true) }}>{t('portfolio.refresh')}</button><button className={button} disabled={disabled} aria-expanded={showCreateForm} aria-controls="new-portfolio" onClick={() => { setCreating(true); createNameInput.current?.focus() }}>{t('portfolio.create')}</button></div>
    {error && <p role="alert" className="rounded-md border border-rose-500/30 p-3 text-sm text-rose-400">{t(`portfolio.errors.${error}`, { defaultValue: t('portfolio.errors.failed') })}</p>}
    {saved && <p role="status" className="text-sm text-emerald-400">{t('portfolio.saved')}</p>}
    {loading && <p role="status" className="text-sm text-slate-400">{t('portfolio.loading')}</p>}
    {data && <>
      {showCreateForm && <section id="new-portfolio" aria-labelledby="new-portfolio-title" className="rounded-xl border border-slate-800 p-4">
        <h2 id="new-portfolio-title" className="mb-2 font-semibold">{t('portfolio.create')}</h2>
        <p className="mb-3 text-sm text-slate-400">{t('portfolio.createHint')}</p>
        <PortfolioForm nameInput={createNameInput} save={async (...args) => { const ok = await save(...args); if (ok) setCreating(false); return ok }} busy={disabled}
          close={data.items.length ? () => setCreating(false) : undefined} />
      </section>}
      {data.summary && <PortfolioOverview summary={data.summary} walletCount={data.items.length}
        hasMultipleXtbWallets={data.items.filter(wallet => wallet.broker.trim().toUpperCase() === 'XTB').length > 1}
        staleSince={stale ? data.valuedAt : undefined} historyRange={historyRange}
        historyStatus={snapshot?.ranges.historyRange === historyRange ? undefined : loading ? 'loading' : 'error'}
        historyControlsDisabled={busy || importBusy} onHistoryRangeChange={changeHistoryRange} />}
      {!!data.items.length && data.summary?.wallets && <PortfolioWalletHeatmap wallets={data.items}
        valuations={data.summary.wallets} selected={selected} onSelect={selectWallet} {...heatmapControls} />}
      <XtbWalletImport owner={owner} portfolios={data.items} disabled={busy || stale || loading} onImported={reload} onBusyChange={importBusyChanged} />
      {!!data.items.length && <label className="block max-w-md text-sm">{t('portfolio.choose')}
        <select className={input} value={selected} disabled={busy || importBusy} onChange={e => selectWallet(e.target.value)}>
          <option value={ALL_WALLETS}>{t('portfolio.overview.title')}</option>
          {data.items.map(wallet => <option key={wallet.id} value={wallet.id}>{walletLabel(wallet)}</option>)}
        </select>
      </label>}
      {selected === ALL_WALLETS && data.items.length > 0 && <AllWalletsDetail wallets={data.items} instruments={instruments} />}
      {active && <>
        <p className="text-sm text-slate-400">{t('portfolio.valuationHint')}</p>
        <PortfolioDetail key={active.id} portfolio={active} instruments={instruments} save={save} busy={disabled}
          heatmap={activeHoldings && <PortfolioStockHeatmap walletName={active.name} holdings={activeHoldings}
            instruments={instruments} {...heatmapControls} />} />
      </>}
      <p className="text-xs text-slate-500">{t('portfolio.valuedAt')}: {new Date(data.valuedAt).toLocaleString(i18n.language)}</p>
    </>}
    <details className="rounded-lg border border-slate-800 p-3 text-sm text-slate-400"><summary className="cursor-pointer text-slate-200">{t('portfolio.assumptions')}</summary><ul className="mt-3 list-disc space-y-2 pl-5">{['costHint', 'priceHint', 'returnHint', 'scopeHint'].map(key => <li key={key}>{t(`portfolio.${key}`)}</li>)}</ul><p className="mt-3">{t('portfolio.sources')}: <a className="text-emerald-400 hover:underline" href="https://www.ibkrguides.com/ibkrdesktop/account-portfolio.htm" target="_blank" rel="noreferrer">Interactive Brokers</a> · <a className="text-emerald-400 hover:underline" href="https://help.portfolio-performance.info/en/concepts/cost-methodology/" target="_blank" rel="noreferrer">Portfolio Performance</a></p></details>
  </div>
}

export function PortfolioPage() {
  const { user, loading } = useAuth()
  const { t } = useTranslation()
  return <div className="p-4 sm:p-6">{loading ? <p role="status">{t('portfolio.loading')}</p> : user ? <AccountPortfolios key={user.id} owner={user.id} /> : <section className="rounded-xl border border-slate-800 p-5"><h1 className="mb-2 text-xl font-semibold">{t('portfolio.title')}</h1><p className="mb-4 text-sm text-slate-400">{t('portfolio.signInHint')}</p><Link className={button} to="/login" state={{ from: '/portfolio' }}>{t('portfolio.signIn')}</Link></section>}</div>
}
