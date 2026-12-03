import { beforeEach, describe, expect, it, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { useLocation } from 'react-router-dom'
import { act, renderWithProviders, screen, waitFor } from '../test/utils'
import { EMPTY_FILTERS, FILTER_PRESETS_KEY, loadPresets, type FilterPreset } from '../lib/filterPresets'
import { AuthContext, type AuthContextValue } from '../hooks/useAuth'
import * as presetApi from '../api/filterPresetsApi'
import { fetchInstitutionalHoldings } from '../api/institutionalApi'
import type { InstitutionalResponse } from '../api/institutionalApi'
import { FiltersPage } from './FiltersPage'

const { useRankingMock, useCompaniesMock } = vi.hoisted(() => ({
  useRankingMock: vi.fn(), useCompaniesMock: vi.fn(),
}))
vi.mock('../hooks/useRanking', () => ({ useRanking: useRankingMock }))
vi.mock('../hooks/useCompanies', () => ({ useCompanies: useCompaniesMock }))
vi.mock('../api/institutionalApi')
vi.mock('../hooks/useMarkets', () => ({
  useMarketScope: () => ({ market: 'gpw', markets: [{ id: 'gpw', currency: 'PLN' }] }),
}))
vi.mock('../hooks/useRankingColumns', () => ({
  useRankingColumns: () => ({ renderColumns: [], stored: {}, order: [], count: 0 }),
  sortOptionsFrom: () => [],
}))
vi.mock('../components/ColumnPicker', () => ({ ColumnPicker: () => null }))
vi.mock('../api/filterPresetsApi')

beforeEach(() => {
  localStorage.clear()
  useCompaniesMock.mockReturnValue({ companies: [], loading: false, error: null })
  vi.mocked(fetchInstitutionalHoldings).mockReset()
  useRankingMock.mockReturnValue({
    data: [], total: 0, loading: false, error: null, refetch: vi.fn(),
  })
})

describe('13F reports on the filters page', () => {
  const companies = [
    { ticker: 'aapl.us', name: 'Apple', sector: 'Technology' },
    { ticker: 'msft.us', name: 'Microsoft', sector: 'Technology' },
    { ticker: 'btc-usd.us', name: 'Bitcoin', sector: null },
    { ticker: 'kgh', name: 'KGHM', sector: 'Mining' },
  ]
  const report: InstitutionalResponse = {
    ticker: 'aapl.us', enabled: true, supported: true, refreshing: false,
    managers: [{ cik: '1067983', name: 'Berkshire', updatedAt: null, warnings: [] }],
    holdings: [{
      cik: '1067983', manager: 'Berkshire', accession: 'test', cusip: '037833100',
      reportDate: '2026-09-30', publicationDate: '2026-11-16', acceptedAt: '2026-11-16T12:00:00Z',
      sourceUrl: 'https://www.sec.gov/Archives/test-index.html', shares: 120, value: 24000,
      previousShares: 100, changeShares: 20, changePercent: 20, status: 'increased',
      amendment: false, confidential: false,
    }],
  }
  function LocationProbe() {
    return <output data-testid="url">{useLocation().search}</output>
  }

  beforeEach(() => {
    useCompaniesMock.mockReturnValue({ companies, loading: false, error: null })
    vi.mocked(fetchInstitutionalHoldings).mockResolvedValue(report)
  })

  it('searches and opens reports on /filters, preserving screener criteria in the shared URL', async () => {
    const user = userEvent.setup()
    renderWithProviders(<><FiltersPage /><LocationProbe /></>, { initialEntries: ['/filters?q=KGH&minPrice=20'] })
    expect(screen.getByRole('heading', { name: '13F reports' })).toBeVisible()
    expect(fetchInstitutionalHoldings).not.toHaveBeenCalled()
    const picker = screen.getByRole('combobox', { name: 'Stock for 13F reports' })
    expect(picker).not.toHaveTextContent('Bitcoin')
    expect(picker).not.toHaveTextContent('KGHM')
    await user.type(screen.getByRole('searchbox', { name: 'Search US stocks by ticker or name' }), 'Apple')
    expect(picker).not.toHaveTextContent('Microsoft')
    await user.selectOptions(picker, 'aapl.us')
    expect(await screen.findByText('2026-09-30')).toBeVisible()
    expect(screen.getByText('+20%')).toBeVisible()
    expect(screen.getByRole('link', { name: /SEC/ })).toHaveAttribute('href', report.holdings[0].sourceUrl)
    expect(screen.getByRole('combobox', { name: 'Manager' })).toBeVisible()
    const params = new URLSearchParams(screen.getByTestId('url').textContent ?? '')
    expect(params.get('institutionalTicker')).toBe('aapl.us')
    expect(params.get('q')).toBe('KGH')
    expect(params.get('minPrice')).toBe('20')
    expect(screen.getByRole('link', { name: 'Open AAPL chart and 13F disclosures' }))
      .toHaveAttribute('href', '/stock/aapl.us')
    await user.clear(screen.getByRole('searchbox', { name: 'Search US stocks by ticker or name' }))
    vi.mocked(fetchInstitutionalHoldings).mockResolvedValue({ ...report, ticker: 'msft.us', holdings: [] })
    await user.selectOptions(picker, 'msft.us')
    await waitFor(() => expect(screen.queryByText('2026-09-30')).not.toBeInTheDocument())
    expect(await screen.findByText(/No matching disclosures/)).toBeVisible()
  })

  it('restores a stock from a shared link and can retry a failed report request', async () => {
    vi.mocked(fetchInstitutionalHoldings).mockRejectedValueOnce(new Error('Unavailable'))
    const user = userEvent.setup()
    renderWithProviders(<FiltersPage />, { initialEntries: ['/filters?institutionalTicker=AAPL.US'] })
    expect(await screen.findByText('Could not load institutional holdings.')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('2026-09-30')).toBeVisible()
    expect(fetchInstitutionalHoldings).toHaveBeenLastCalledWith('aapl.us', expect.any(AbortSignal))
  })

  it('keeps the screener page when selecting, changing or clearing the 13F stock', async () => {
    const user = userEvent.setup()
    useRankingMock.mockReturnValue({ data: [], total: 60, loading: false, error: null, refetch: vi.fn() })
    vi.mocked(fetchInstitutionalHoldings).mockImplementation(async ticker => ({ ...report, ticker }))
    renderWithProviders(<FiltersPage />)
    await user.click(screen.getByRole('button', { name: 'Page 2' }))
    const picker = screen.getByRole('combobox', { name: 'Stock for 13F reports' })
    for (const ticker of ['aapl.us', 'msft.us', '']) {
      await user.selectOptions(picker, ticker)
      // Wait past the screener debounce to catch delayed pagination resets.
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 350)) })
      expect(screen.getByRole('button', { name: 'Page 2' })).toHaveAttribute('aria-current', 'page')
      expect(useRankingMock).toHaveBeenLastCalledWith(expect.objectContaining({ page: 2 }), expect.anything())
    }
    // Genuine screener changes must still reset pagination.
    await user.type(screen.getByRole('spinbutton', { name: 'Price from (PLN)' }), '20')
    await waitFor(() => expect(useRankingMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ page: 1, minPrice: 20 }), expect.anything(),
    ))
  })

  it('shows no search matches while retaining the selected stock and its reports', async () => {
    const user = userEvent.setup()
    renderWithProviders(<FiltersPage />, { initialEntries: ['/filters?institutionalTicker=aapl.us'] })
    await screen.findByText('2026-09-30')
    const search = screen.getByRole('searchbox', { name: 'Search US stocks by ticker or name' })
    await user.type(search, 'zzzz-missing-stock')
    expect(screen.getByText('No US stocks match your search.')).toBeVisible()
    expect(screen.getByRole('combobox', { name: 'Stock for 13F reports' })).toHaveValue('aapl.us')
    expect(screen.getByText('2026-09-30')).toBeVisible()
    await user.clear(search)
    await user.type(search, 'Microsoft')
    expect(screen.queryByText('No US stocks match your search.')).not.toBeInTheDocument()
    expect(screen.getByRole('option', { name: /MSFT/ })).toBeInTheDocument()
  })

  it.each(['kgh', 'btc-usd.us', 'unknown.us'])('does not request reports for an unsupported or unserved ticker: %s', ticker => {
    renderWithProviders(<FiltersPage />, { initialEntries: [`/filters?institutionalTicker=${ticker}`] })
    expect(fetchInstitutionalHoldings).not.toHaveBeenCalled()
    expect(screen.getByRole('combobox', { name: 'Stock for 13F reports' })).toHaveValue('')
  })
})

describe('account presets', () => {
  const session: AuthContextValue = {
    user: { id: 42, email: 'test@example.com', displayName: 'Test', role: 'user',
      emailVerified: false, createdAt: '2026-01-01', lastLoginAt: null },
    config: null, loading: false, signIn: vi.fn(), signUp: vi.fn(),
    signOut: vi.fn(), changePassword: vi.fn(),
  }
  const page = <AuthContext.Provider value={session}><FiltersPage /></AuthContext.Provider>

  it('saves once after a lost reply, then applies and deletes the preset in a fresh session', async () => {
    const user = userEvent.setup()
    let stored: FilterPreset[] = []
    vi.mocked(presetApi.getFilterPresets).mockImplementation(async () => [...stored])
    const add = vi.mocked(presetApi.addFilterPresets)
    add.mockImplementationOnce(async ([preset]) => {
      stored = [preset]
      throw new Error('Lost reply')
    }).mockImplementationOnce(async ([preset]) => {
      expect(preset).toEqual(stored[0])
      return [...stored]
    })
    vi.mocked(presetApi.deleteFilterPreset).mockImplementation(async (id) => {
      stored = stored.filter(preset => preset.id !== id)
      return [...stored]
    })

    const firstDevice = renderWithProviders(page, { initialEntries: ['/filters?q=KGH&minPrice=20'] })
    const openForm = screen.getByRole('button', { name: 'Save preset' })
    await waitFor(() => expect(openForm).toBeEnabled())
    await user.click(openForm)
    await user.type(screen.getByPlaceholderText('Preset name…'), 'My metals')
    await user.click(screen.getByRole('button', { name: 'Save', exact: true }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t sync presets')
    await user.click(screen.getByRole('button', { name: 'Save', exact: true }))
    await screen.findByRole('button', { name: 'My metals', exact: true })
    expect(loadPresets()).toEqual([])
    firstDevice.unmount()

    renderWithProviders(page)
    await user.click(await screen.findByRole('button', { name: 'My metals', exact: true }))
    await waitFor(() => expect(useRankingMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: 'KGH', minPrice: 20 }), expect.anything(),
    ))
    await user.click(screen.getByRole('button', { name: /Delete preset.*My metals/ }))
    expect(screen.queryByRole('button', { name: 'My metals', exact: true })).toBeNull()
    expect(stored).toEqual([])
  })
})

describe('insider filters', () => {
  it.each(['insiderLatestTransaction', 'insiderTotalValue', 'insiderValueLast30Days'])(
    'selects %s as the primary order and restores it from a link', async (key) => {
      const user = userEvent.setup()
      const view = renderWithProviders(<FiltersPage />)
      await user.selectOptions(screen.getByRole('combobox', { name: /^Sort insider activity/ }), key)
      expect(useRankingMock).toHaveBeenLastCalledWith(expect.objectContaining({
        sort: [{ key, dir: 'desc' }], insiderDays: 100,
      }), expect.anything())
      await user.selectOptions(screen.getByRole('combobox', { name: /^Insider sort direction/ }), 'asc')
      expect(useRankingMock).toHaveBeenLastCalledWith(expect.objectContaining({
        sort: [{ key, dir: 'asc' }],
      }), expect.anything())
      view.unmount()
      renderWithProviders(<FiltersPage />, {
        initialEntries: [`/filters?sortBy=${key}&sortDir=asc&insiderDays=365`],
      })
      expect(useRankingMock).toHaveBeenLastCalledWith(expect.objectContaining({
        sort: [{ key, dir: 'asc' }], insiderDays: 365,
      }), expect.anything())
    },
  )

  it('restores screener criteria and sorting from the URL on the first request', () => {
    renderWithProviders(<FiltersPage />, {
      initialEntries: ['/filters?q=KGH&minPrice=20&maxPrice=250&minVolume=1000&range52w=newHigh&insiderActivity=buy&insiderDays=180&insiderEnd=2025-06-01&minInsiderValue=250000&sortBy=lastPrice&sortDir=asc'],
    })
    expect(useRankingMock).toHaveBeenLastCalledWith(expect.objectContaining({
      q: 'KGH', minPrice: 20, maxPrice: 250, minVolume: 1000, new52wHigh: true,
      insiderActivity: 'buy', insiderDays: 180, insiderEnd: '2025-06-01', minInsiderValue: 250000,
      sort: [{ key: 'lastPrice', dir: 'asc' }],
    }), expect.anything())
  })

  it('sends activity, period and amount, persists a preset and clears all', async () => {
    const user = userEvent.setup()
    renderWithProviders(<FiltersPage />)
    await user.selectOptions(screen.getByRole('combobox', { name: /^Insider activity/ }), 'netSell')
    await user.selectOptions(screen.getByRole('combobox', { name: /^Insider transaction period/ }), '180')
    await user.type(screen.getByRole('spinbutton', { name: 'Min. insider value (PLN)' }), '250000')
    await waitFor(() => expect(useRankingMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        insiderActivity: 'netSell', insiderDays: 180, minInsiderValue: 250000,
        sort: [{ key: 'insiderLatestTransaction', dir: 'desc' }],
      }),
      expect.anything(),
    ))
    await user.click(screen.getByRole('button', { name: /Save preset/ }))
    await user.type(screen.getByPlaceholderText('Preset name…'), 'Insider sales')
    await user.click(screen.getByRole('button', { name: 'Save', exact: true }))
    expect(loadPresets()[0].filters).toMatchObject({
      insiderActivity: 'netSell', insiderDays: 180, minInsiderValue: 250000,
    })

    await user.click(screen.getByRole('button', { name: /Clear all/ }))
    await waitFor(() => expect(useRankingMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ insiderActivity: undefined, insiderDays: undefined, minInsiderValue: undefined }),
      expect.anything(),
    ))
    await user.click(screen.getByRole('button', { name: 'Insider sales', exact: true }))
    await waitFor(() => expect(useRankingMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ insiderActivity: 'netSell', insiderDays: 180, minInsiderValue: 250000 }),
      expect.anything(),
    ))
  })

  it('loads older presets with safe insider defaults', () => {
    localStorage.setItem(FILTER_PRESETS_KEY, JSON.stringify([{
      id: 'old', name: 'Mining', filters: { sector: 'Mining' },
    }]))
    expect(loadPresets()[0].filters).toEqual({ ...EMPTY_FILTERS, sector: 'Mining' })
  })

  it('shows the matching amounts and unknown values on desktop and mobile', async () => {
    localStorage.setItem(FILTER_PRESETS_KEY, JSON.stringify([{
      id: 'buy', name: 'Insider buys', filters: { ...EMPTY_FILTERS, insiderActivity: 'buy' },
    }]))
    useRankingMock.mockReturnValue({
      data: [{
        ticker: 'kgh', name: 'KGHM', insiderActivity: {
          purchasesCount: 2, salesCount: 1, purchasesShares: 5000, salesShares: 500,
          purchasesValuePln: 250000, salesValuePln: 500, netValuePln: 249500,
          latestTransactionDate: '2026-11-04', totalValuePln: 250000, valueLast30DaysPln: null,
        },
      }],
      total: 1, loading: false, error: null, refetch: vi.fn(),
    })
    const user = userEvent.setup()
    renderWithProviders(<FiltersPage />)
    await user.click(screen.getByRole('button', { name: 'Insider buys', exact: true }))
    await waitFor(() => expect(screen.getAllByText(/250,000\.00 PLN/)).toHaveLength(4))
    expect(screen.getAllByText('2026-11-04')).toHaveLength(2)
    expect(screen.getAllByText(/-500\.00 PLN/)).toHaveLength(2)
    expect(screen.getAllByText(/2 trades · 5,000 shares/)).toHaveLength(2)
    expect(screen.getAllByText(/Unknown value/).length).toBeGreaterThanOrEqual(2)
  })
})
