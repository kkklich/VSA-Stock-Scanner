import { useId, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import type { ApiCompany } from '../api/stocksApi'
import { useInstitutionalHoldings } from '../hooks/useInstitutionalHoldings'
import { displayTicker, marketOfTicker } from '../lib/markets'
import { InstitutionalHoldingsCard } from './InstitutionalHoldingsCard'
import { Card } from './ui'

const inputClass = 'w-full rounded-lg border border-slate-800 bg-slate-950 px-3 py-2 text-sm text-slate-200 focus:border-emerald-500/50 focus:outline-none'

export function InstitutionalReportsBrowser({ companies, loading, error, ticker, onSelect }: {
  companies: ApiCompany[]
  loading: boolean
  error: string | null
  ticker: string
  onSelect: (ticker: string) => void
}) {
  const { t } = useTranslation()
  const id = useId()
  const [query, setQuery] = useState('')
  const stocks = useMemo(() => companies.filter(company =>
    marketOfTicker(company.ticker) === 'us' && company.ticker.toLowerCase() !== 'btc-usd.us',
  ).sort((a, b) => a.name.localeCompare(b.name)), [companies])
  const selected = stocks.find(company => company.ticker.toLowerCase() === ticker.toLowerCase())
  // Validate shared links against served companies before requesting reports.
  const selectedTicker = selected?.ticker ?? ''
  const reports = useInstitutionalHoldings(selectedTicker)
  const search = query.trim().toLowerCase()
  const matches = stocks.filter(company =>
    company.ticker.toLowerCase().includes(search) || company.name.toLowerCase().includes(search))
  // Keep the current selection visible without counting it as a search match.
  const options = selected && !matches.includes(selected) ? [selected, ...matches] : matches

  return <section aria-labelledby={`${id}-title`} className="space-y-3">
    <Card className="space-y-3 px-4 py-4">
      <h2 id={`${id}-title`} className="text-lg font-semibold text-slate-100">
        {t('institutional.browser.title')}
      </h2>
      <p className="text-sm text-slate-400">{t('institutional.browser.description')}</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="space-y-1 text-xs text-slate-400">
          <span>{t('institutional.browser.search')}</span>
          <input type="search" value={query} onChange={event => setQuery(event.target.value)}
            className={inputClass} />
        </label>
        <label className="space-y-1 text-xs text-slate-400">
          <span>{t('institutional.browser.stock')}</span>
          <select value={selectedTicker} onChange={event => onSelect(event.target.value)}
            disabled={loading || !stocks.length} className={inputClass}>
            <option value="">{t('institutional.browser.choose')}</option>
            {options.map(company => <option key={company.ticker} value={company.ticker}>
              {displayTicker(company.ticker).toUpperCase()} · {company.name}
            </option>)}
          </select>
        </label>
      </div>
      {loading && <p role="status" className="text-sm text-slate-400">{t('institutional.browser.loading')}</p>}
      {error && <p role="alert" className="text-sm text-rose-500">{t('institutional.browser.error')}</p>}
      {!loading && !error && !stocks.length && <p className="text-sm text-slate-400">
        {t('institutional.browser.noStocks')}
      </p>}
      {!loading && stocks.length > 0 && !matches.length && <p className="text-sm text-slate-400">
        {t('institutional.browser.noMatches')}
      </p>}
      {selected && <Link to={`/stock/${encodeURIComponent(selectedTicker.toLowerCase())}`}
        className="inline-block text-sm text-sky-500 underline">
        {t('institutional.browser.openChart', { ticker: displayTicker(selectedTicker).toUpperCase() })}
      </Link>}
    </Card>
    {selected && <InstitutionalHoldingsCard key={selectedTicker} data={reports.data}
      loading={reports.loading} failed={reports.failed} onRetry={reports.retry} />}
  </section>
}
