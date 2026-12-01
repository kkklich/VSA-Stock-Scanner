import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiFetch } from './client'
import { fetchCompanies, fetchFundamentals, type ApiRefreshStatus } from './stocksApi'
import { clearPublicDataCache } from '../lib/publicDataCache'
import { noteRefreshStatus, resetDataVersionForTests } from '../hooks/useDataVersion'

vi.mock('./client', () => ({ apiFetch: vi.fn(), apiFetchWithHeaders: vi.fn() }))

beforeEach(() => vi.mocked(apiFetch).mockReset().mockResolvedValue([]))
afterEach(() => { clearPublicDataCache(); resetDataVersionForTests() })

it('shares catalogue reads across consumers and keeps markets separate', async () => {
  await Promise.all([fetchCompanies(), fetchCompanies()])
  await fetchCompanies()
  expect(apiFetch).toHaveBeenCalledTimes(1)
  await fetchCompanies('us')
  expect(apiFetch).toHaveBeenCalledTimes(2)
  expect(apiFetch).toHaveBeenLastCalledWith('/api/stocks?market=us')
})

it('reuses fundamentals for the same ticker without mixing companies', async () => {
  await Promise.all([fetchFundamentals('KGH'), fetchFundamentals('kgh')])
  expect(apiFetch).toHaveBeenCalledTimes(1)
  await fetchFundamentals('pko')
  expect(apiFetch).toHaveBeenCalledTimes(2)
})

it('invalidates public responses on market changes, including manual refreshes', async () => {
  const status = (at: string) => ({ lastRefreshAt: at, livePricesAt: null } as ApiRefreshStatus)
  noteRefreshStatus(status('2026-12-01T10:00:00Z'))
  await Promise.all([fetchCompanies(), fetchFundamentals('kgh')])
  noteRefreshStatus(status('2026-12-01T11:00:00Z'), { bump: false })
  await Promise.all([fetchCompanies(), fetchFundamentals('kgh')])
  expect(apiFetch).toHaveBeenCalledTimes(4)
  noteRefreshStatus(status('2026-12-01T11:00:00Z'))
  await fetchFundamentals('kgh')
  expect(apiFetch).toHaveBeenCalledTimes(4)
})
