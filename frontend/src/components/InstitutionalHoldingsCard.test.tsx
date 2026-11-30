import { expect, it, vi } from 'vitest'
import { fireEvent, renderWithProviders, screen } from '../test/utils'
import type { InstitutionalResponse, InstitutionalHolding } from '../api/institutionalApi'
import { InstitutionalHoldingsCard } from './InstitutionalHoldingsCard'

const row: InstitutionalHolding = {
  manager: 'Berkshire', cik: '0001067983', accession: '0001193125-26-000001',
  cusip: '037833100', reportDate: '2026-03-31', publicationDate: '2026-05-15',
  acceptedAt: '2026-05-15T20:05:00Z', sourceUrl: 'https://www.sec.gov/Archives/test-index.html',
  shares: 120, value: 24000, previousShares: 100, changeShares: 20, changePercent: 20,
  status: 'increased', amendment: false, confidential: false,
}
const data: InstitutionalResponse = {
  ticker: 'aapl.us', enabled: true, supported: true, refreshing: false,
  managers: [{ cik: row.cik, name: row.manager, updatedAt: null, warnings: ['unmapped'] }],
  holdings: [row],
}

it('shows quarter and publication dates, changes and a primary-source link', () => {
  renderWithProviders(<InstitutionalHoldingsCard data={data} loading={false} failed={false} onRetry={vi.fn()} />)
  expect(screen.getByText('2026-03-31')).toBeInTheDocument()
  expect(screen.getByText('2026-05-15')).toBeInTheDocument()
  expect(screen.getByText('+20%')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'SEC ↗' })).toHaveAttribute('href', row.sourceUrl)
  expect(screen.getByText(/coverage is incomplete/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Institutional holdings · 13F' }))
  expect(screen.getByText('2026-03-31')).not.toBeVisible()
})

it('shows unknown shares for a no-longer-reported position and retains saved rows on read errors', () => {
  const retry = vi.fn()
  renderWithProviders(<InstitutionalHoldingsCard data={{ ...data, holdings: [{ ...row,
    shares: null, value: null, status: 'not_reported', changePercent: null, changeShares: null,
  }] }} loading={false} failed onRetry={retry} />)
  expect(screen.getByText('No longer reported')).toBeInTheDocument()
  expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(3)
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(retry).toHaveBeenCalledOnce()
  expect(screen.getByRole('link', { name: 'SEC ↗' })).toBeInTheDocument()
})
