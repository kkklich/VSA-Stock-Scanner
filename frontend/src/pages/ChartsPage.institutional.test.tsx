import { beforeEach, expect, it, vi } from 'vitest'
import { Route, Routes } from 'react-router-dom'
import { fireEvent, renderWithProviders, screen } from '../test/utils'
import type { MethodOverlay } from '../components/StockChart'
import type { ApiStockSignals } from '../api/stocksApi'
import type { InstitutionalResponse } from '../api/institutionalApi'

const { detail, institutions } = vi.hoisted(() => ({ detail: vi.fn(), institutions: vi.fn() }))
vi.mock('../hooks/useStockDetail', () => ({ useStockDetail: detail }))
vi.mock('../hooks/useInstitutionalHoldings', () => ({ useInstitutionalHoldings: institutions }))
vi.mock('../hooks/useStockHoldings', () => ({ useStockHoldings: () => ({ owner: undefined, holdings: null }) }))
vi.mock('../hooks/useMethods', () => ({ useMethods: () => ({ methods: [] }) }))
vi.mock('../hooks/useFundamentals', () => ({ useFundamentals: () => ({ data: null, loading: false }) }))
vi.mock('../hooks/useTickerVolume', () => ({ useTickerVolume: () => ({ data: null, loading: false }) }))
vi.mock('../hooks/useInsiderTransactions', () => ({ useInsiderTransactions: () => ({ data: null, loading: false }) }))
vi.mock('../components/StockChart', () => ({ StockChart: ({ overlays }: { overlays: MethodOverlay[] }) =>
  <div data-testid="13f-markers">{overlays.find(layer => layer.methodId === 'institutional13f')?.signals.length ?? 0}</div>,
}))
vi.mock('../components/AnalyticsSummaryCard', () => ({ AnalyticsSummaryCard: () => null }))
vi.mock('../components/AiAnalysisCard', () => ({ AiAnalysisCard: () => null }))
vi.mock('../components/TrustScoreCard', () => ({ TrustScoreCard: () => null }))
vi.mock('../components/TradeSimulationCard', () => ({ TradeSimulationCard: () => null }))
vi.mock('../components/JournalPanel', () => ({ JournalPanel: () => null }))

import { ChartsPage } from './ChartsPage'

const stock: ApiStockSignals = {
  ticker: 'AAPL.US', name: 'Apple', sector: 'Technology', lastPrice: 200,
  priceChangePct: 0, currentRating: 50, ratingChange: 0,
  history: ['2026-05-15', '2026-05-18'].map(time => ({
    time, open: 200, high: 210, low: 190, close: 200, volume: 1000,
  })), vsaSignals: [], methodSignals: [], interval: '1d', intraday: false,
  historyStart: '2026-05-15', weeklyRating: null, weeklySignal: null, weeklyAgreement: null,
}
const disclosures: InstitutionalResponse = {
  ticker: 'aapl.us', enabled: true, supported: true, refreshing: false,
  managers: [{ cik: '0001067983', name: 'Berkshire', updatedAt: null, warnings: [] }],
  holdings: [{ manager: 'Berkshire', cik: '0001067983', accession: '0001193125-26-000001',
    cusip: '037833100', reportDate: '2026-03-31', publicationDate: '2026-05-15',
    acceptedAt: '2026-05-15T20:05:00Z', sourceUrl: 'https://www.sec.gov/Archives/test-index.html',
    shares: 120, value: 24000, previousShares: 100, changeShares: 20, changePercent: 20,
    status: 'increased', amendment: false, confidential: false,
  }],
}

beforeEach(() => {
  localStorage.clear()
  detail.mockReturnValue({ data: stock, loading: false, error: null, noDataForInterval: false })
  institutions.mockReturnValue({ data: disclosures, loading: false, supported: true, failed: false, retry: vi.fn() })
})

it('toggles the disclosure layer while keeping the filing table available', () => {
  renderWithProviders(<Routes><Route path="/stock/:ticker" element={<ChartsPage />} /></Routes>,
    { initialEntries: ['/stock/aapl.us'] })
  expect(screen.getByTestId('13f-markers')).toHaveTextContent('1')
  const toggle = screen.getByRole('button', { name: /13F disclosures/ })
  fireEvent.click(toggle)
  expect(screen.getByTestId('13f-markers')).toHaveTextContent('0')
  expect(screen.getByRole('link', { name: 'SEC ↗' })).toBeVisible()
  fireEvent.click(toggle)
  expect(screen.getByTestId('13f-markers')).toHaveTextContent('1')
})
