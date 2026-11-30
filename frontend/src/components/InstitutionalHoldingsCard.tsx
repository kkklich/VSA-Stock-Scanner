import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Loader2 } from 'lucide-react'
import type { InstitutionalHolding, InstitutionalResponse } from '../api/institutionalApi'
import { CollapsibleCard, SortHeader } from './ui'
import { useTableSort } from '../hooks/useTableSort'
import { sortTableRows } from '../lib/sorting'
import { fmtMoney, safeHttpUrl } from '../lib/format'

const columns = {
  manager: (row: InstitutionalHolding) => row.manager,
  reportDate: (row: InstitutionalHolding) => row.reportDate,
  publicationDate: (row: InstitutionalHolding) => row.acceptedAt,
  shares: (row: InstitutionalHolding) => row.status === 'not_reported' ? null : row.shares,
  change: (row: InstitutionalHolding) => row.changePercent,
  value: (row: InstitutionalHolding) => row.status === 'not_reported' ? null : row.value,
}
type Column = keyof typeof columns

export function InstitutionalHoldingsCard({ data, loading, failed, onRetry }: {
  data: InstitutionalResponse | null
  loading: boolean
  failed: boolean
  onRetry: () => void
}) {
  const { t, i18n } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const [manager, setManager] = useState('')
  const sort = useTableSort<Column>({ key: 'publicationDate', dir: 'desc' },
    col => col === 'manager' ? 'asc' : 'desc')
  const rows = sortTableRows((data?.holdings ?? []).filter(row => !manager || row.cik === manager),
    sort.sort, columns, i18n.language)
  const visible = expanded ? rows : rows.slice(0, 10)
  const number = (value: number) => value.toLocaleString(i18n.language)
  const signed = (value: number) => `${value > 0 ? '+' : ''}${number(value)}`
  const warnings = data?.managers.flatMap(item => item.warnings.map(code => ({ ...item, code }))) ?? []

  return <CollapsibleCard title={t('institutional.title')} heading="h2">
    <div className="space-y-3 px-4 pb-4">
      <p className="text-xs text-slate-400">{t('institutional.note')}</p>
      {loading && <p role="status" className="flex items-center gap-2 text-sm text-slate-400">
        <Loader2 size={14} className="animate-spin" />{t('institutional.loading')}
      </p>}
      {failed && <p role="alert" className="text-sm text-rose-500">
        {t('institutional.error')} <button type="button" className="underline" onClick={onRetry}>
          {t('institutional.retry')}
        </button>
      </p>}
      {data && !data.enabled && <p className="text-sm text-slate-400">{t('institutional.disabled')}</p>}
      {data?.enabled && <>
        <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
          <label>{t('institutional.managerFilter')} <select value={manager}
            onChange={event => { setManager(event.target.value); setExpanded(false) }}
            className="rounded border border-slate-700 bg-slate-900 p-1 text-slate-200">
            <option value="">{t('institutional.allManagers')}</option>
            {data.managers.map(item => <option key={item.cik} value={item.cik}>{item.name}</option>)}
          </select></label>
          <span>{t('institutional.coverage', { count: data.managers.length })}</span>
        </div>
        <ul className="space-y-1 text-xs text-slate-500">
          {data.managers.map(item => <li key={item.cik}>
            {item.name} · {t('institutional.updated')}: {item.updatedAt
              ? new Date(item.updatedAt).toLocaleString(i18n.language) : '—'}
          </li>)}
        </ul>
        {warnings.length > 0 && <ul className="text-xs text-amber-500">
          {warnings.map(item => <li key={`${item.cik}:${item.code}`}>
            {item.name}: {t(`institutional.warnings.${item.code}`)}
          </li>)}
        </ul>}
        {!rows.length && !loading && <p className="text-sm text-slate-400">{t('institutional.empty')}</p>}
        {rows.length > 0 && <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead><tr>{(Object.keys(columns) as Column[]).map(col => <SortHeader key={col}
              label={t(`institutional.columns.${col}`)} col={col} sort={sort.sort}
              onSort={sort.onHeaderSort} align={['shares', 'change', 'value'].includes(col) ? 'right' : 'left'}
            />)}<th className="px-3 py-2">{t('institutional.columns.source')}</th></tr></thead>
            <tbody>{visible.map(row => {
              const source = safeHttpUrl(row.sourceUrl)
              return <tr key={`${row.cik}:${row.accession}:${row.cusip}`} className="border-t border-slate-800">
                <td className="px-3 py-2">{row.manager}{row.amendment && <span className="block text-slate-500">
                  {t('institutional.amendment')}
                </span>}{row.confidential && <span className="block text-amber-500">
                  {t('institutional.confidential')}
                </span>}</td>
                <td className="whitespace-nowrap px-3 py-2">{row.reportDate}</td>
                <td className="whitespace-nowrap px-3 py-2" title={new Date(row.acceptedAt).toLocaleString(i18n.language)}>
                  {row.publicationDate}
                </td>
                <td className="px-3 py-2 text-right">{row.shares === null ? '—' : number(row.shares)}</td>
                <td className="px-3 py-2 text-right">
                  {row.changePercent === null ? '—' : `${signed(row.changePercent)}%`}
                  <span className="block whitespace-nowrap text-slate-500">{t(`institutional.status.${row.status}`)}
                    {row.changeShares !== null && ` · ${signed(row.changeShares)}`}
                  </span>
                </td>
                <td className="whitespace-nowrap px-3 py-2 text-right">{row.value === null
                  ? '—' : fmtMoney(row.value, 'USD')}</td>
                <td className="px-3 py-2">{source && <a href={source} target="_blank" rel="noopener noreferrer"
                  className="text-sky-500 underline">SEC ↗</a>}</td>
              </tr>
            })}</tbody>
          </table>
        </div>}
        {rows.length > 10 && <button type="button" className="text-xs text-sky-500 underline"
          onClick={() => setExpanded(value => !value)}>
          {t(expanded ? 'institutional.showLess' : 'institutional.showAll', { count: rows.length })}
        </button>}
      </>}
    </div>
  </CollapsibleCard>
}
