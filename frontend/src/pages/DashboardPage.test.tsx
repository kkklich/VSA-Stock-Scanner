// Component test for the ranking table on the Dashboard. The data hook is
// mocked so the test drives the table's rendering + interactions directly,
// without any network. Covers: rows render, loading/error/empty states, the
// footer count, and that a column header re-sorts via the data hook's params.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import userEvent from '@testing-library/user-event'
import { useLocation } from 'react-router-dom'
import { renderWithProviders, screen } from '../test/utils'
import type { ApiRankingItem } from '../api/stocksApi'
import type { UseInfiniteRankingResult } from '../hooks/useRanking'
import { FAVORITES_KEY } from '../lib/favorites'

const { useInfiniteRankingMock } = vi.hoisted(() => ({
  useInfiniteRankingMock: vi.fn(),
}))

vi.mock('../hooks/useRanking', () => ({
  useInfiniteRanking: useInfiniteRankingMock,
}))

vi.mock('../hooks/useMethods', () => ({
  useMethods: () => ({
    methods: [
      {
        id: 'vsa',
        name: 'VSA Rating',
        description: 'Volume Spread Analysis',
        source: 'Tom Williams',
        sourceUrl: null,
        direction: 'Bullish',
      },
      ...[
        ['minervini', 'Minervini Trend Template'],
        ['breakout', 'Volume Breakout'],
        ['vsa4', 'VSA V4'],
        ['weinstein', 'Weinstein Stage 2'],
        ['pocket_pivot', 'Pocket Pivot'],
      ].map(([id, name]) => ({
        id, name, description: name, source: 'Source', sourceUrl: null, direction: 'Bullish',
      })),
    ],
    loading: false,
    error: null,
  }),
}))

// The Refresh button pulls fresh data over the network — stub it out.
vi.mock('../components/RefreshButton', () => ({
  RefreshButton: () => <button type="button">Refresh</button>,
}))

// Import after the mocks are registered.
import { DashboardPage } from './DashboardPage'

function makeRow(over: Partial<ApiRankingItem> = {}): ApiRankingItem {
  return {
    ticker: 'KGH',
    name: 'KGHM Polska Miedz',
    lastPrice: 123.45,
    priceChangePct: 1.2,
    currentRating: 72,
    ratingChange: 3,
    lastSignal: 'Buy',
    daysSinceSignal: 2,
    sparkline: [1, 2, 3, 4, 5],
    volume: 100000,
    sector: 'Mining',
    aiConfidence: 60,
    distFrom52wHighPct: -5,
    distFrom52wLowPct: 20,
    isNew52wHigh: false,
    isNew52wLow: false,
    methodResults: {
      vsa: {
        methodId: 'vsa',
        score: 72,
        daysSince: 2,
        fired: true,
        detail: 'Buy',
        available: true,
      },
    },
    combinedScore: 72,
    weeklyRating: null,
    weeklySignal: null,
    weeklyAgreement: null,
    ...over,
  }
}

const ROWS: ApiRankingItem[] = [
  makeRow({ ticker: 'KGH', name: 'KGHM Polska Miedz', combinedScore: 72 }),
  makeRow({ ticker: 'PKN', name: 'PKN Orlen', combinedScore: 55 }),
]

function result(over: Partial<UseInfiniteRankingResult> = {}): UseInfiniteRankingResult {
  return {
    items: ROWS,
    total: ROWS.length,
    loading: false,
    loadingMore: false,
    hasMore: false,
    error: null,
    loadMore: vi.fn(),
    refetch: vi.fn(),
    ...over,
  }
}

beforeEach(() => {
  // The page reads favorites and column choices from localStorage at mount.
  localStorage.clear()
  useInfiniteRankingMock.mockReturnValue(result())
})

describe('DashboardPage ranking table', () => {
  it('hides and restores each trading column in both layouts without changing ranking parameters', async () => {
    const user = userEvent.setup()
    renderWithProviders(<DashboardPage />)
    const rankingParams = useInfiniteRankingMock.mock.calls.at(-1)?.[0]
    await user.click(screen.getByRole('button', { name: /Columns/i }))

    for (const name of ['Minervini Trend Template', 'Volume Breakout', 'VSA V4', 'Weinstein Stage 2', 'Pocket Pivot']) {
      const checkbox = screen.getByRole('checkbox', { name })
      expect(checkbox).toBeChecked()
      // One header, two mobile cards, and the picker label.
      expect(screen.getAllByText(name)).toHaveLength(4)
      await user.click(checkbox)
      expect(checkbox).not.toBeChecked()
      expect(screen.getAllByText(name)).toHaveLength(1)
      expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toEqual(rankingParams)
      await user.click(checkbox)
      expect(screen.getAllByText(name)).toHaveLength(4)
    }
  })

  it('remembers hidden method columns after remount and restores them with Columns reset', async () => {
    const user = userEvent.setup()
    const view = renderWithProviders(<DashboardPage />)
    await user.click(screen.getByRole('button', { name: /Columns/i }))
    for (const name of ['Minervini Trend Template', 'Volume Breakout', 'VSA V4', 'Weinstein Stage 2', 'Pocket Pivot']) {
      await user.click(screen.getByRole('checkbox', { name }))
    }
    view.unmount()
    renderWithProviders(<DashboardPage />)
    for (const name of ['Minervini Trend Template', 'Volume Breakout', 'VSA V4', 'Weinstein Stage 2', 'Pocket Pivot']) {
      expect(screen.queryByText(name)).not.toBeInTheDocument()
    }
    expect(screen.getAllByText('Combined').length).toBeGreaterThan(0)
    // The badge includes every visible data column (the rank is separate).
    const columnCount = screen.getAllByRole('columnheader').length - 1
    expect(screen.getByRole('button', { name: /Columns/i })).toHaveTextContent(`Columns${columnCount}`)
    await user.click(screen.getByRole('button', { name: /Columns/i }))
    await user.click(screen.getByRole('button', { name: 'Reset' }))
    for (const name of ['Minervini Trend Template', 'Volume Breakout', 'VSA V4', 'Weinstein Stage 2', 'Pocket Pivot']) {
      expect(screen.getByRole('checkbox', { name })).toBeChecked()
      expect(screen.getAllByText(name)).toHaveLength(4)
    }
    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0].methods).toBeUndefined()
  })

  it('restores search, favorites and multiple sort levels from a shared URL', () => {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify({ PKN: true }))
    renderWithProviders(<DashboardPage />, {
      initialEntries: ['/?q=Orlen&favorites=1&minRating=70&signal=Buy&sortBy=sector,priceChangePct&sortDir=asc,desc'],
    })
    expect(screen.getByRole('textbox')).toHaveValue('Orlen')
    expect(screen.getByRole('button', { name: /Favorites/i })).toHaveAttribute('aria-pressed', 'true')
    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      q: 'Orlen', tickers: ['PKN'], minRating: 70, signal: 'Buy',
      sort: [{ key: 'sector', dir: 'asc' }, { key: 'priceChangePct', dir: 'desc' }],
    })
  })

  it('writes favorites and header sorting into the URL', async () => {
    function Location() { return <output aria-label="Current URL">{useLocation().search}</output> }
    const user = userEvent.setup()
    renderWithProviders(<><DashboardPage /><Location /></>)
    await user.click(screen.getByRole('button', { name: /Favorites/i }))
    let params = new URLSearchParams(screen.getByLabelText('Current URL').textContent!)
    expect(params.get('favorites')).toBe('1')
    await user.click(screen.getByRole('button', { name: 'Sort by Company' }))
    params = new URLSearchParams(screen.getByLabelText('Current URL').textContent!)
    expect(params.get('favorites')).toBe('1')
    expect(params.get('sortBy')).toBe('ticker')
    expect(params.get('sortDir')).toBe('asc')
    await user.click(screen.getByRole('button', { name: /Favorites/i }))
    expect(new URLSearchParams(screen.getByLabelText('Current URL').textContent!).has('favorites')).toBe(false)
  })

  it('renders the heading and one row per stock', () => {
    renderWithProviders(<DashboardPage />)
    expect(
      screen.getByRole('heading', { name: /Best stocks today/i }),
    ).toBeInTheDocument()
    // Each company name appears in both the desktop table and the mobile card.
    expect(screen.getAllByText('KGHM Polska Miedz').length).toBeGreaterThan(0)
    expect(screen.getAllByText('PKN Orlen').length).toBeGreaterThan(0)
    expect(screen.getByText(/Showing 2 of 2 stocks/i)).toBeInTheDocument()
  })

  it('shows the loading state while the first page loads', () => {
    useInfiniteRankingMock.mockReturnValue(result({ items: null, loading: true }))
    renderWithProviders(<DashboardPage />)
    expect(screen.getByText(/Loading rankings/i)).toBeInTheDocument()
  })

  it('shows a backend error with a retry action', () => {
    useInfiniteRankingMock.mockReturnValue(
      result({ items: null, error: 'boom' }),
    )
    renderWithProviders(<DashboardPage />)
    expect(screen.getByText(/Backend error/i)).toBeInTheDocument()
    expect(screen.getByText('boom')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  })

  it('shows the empty state when nothing matches', () => {
    useInfiniteRankingMock.mockReturnValue(result({ items: [], total: 0 }))
    renderWithProviders(<DashboardPage />)
    expect(
      screen.getByText(/No stocks match your search or filters/i),
    ).toBeInTheDocument()
  })

  it('flags weekly agreement next to the daily signal', () => {
    useInfiniteRankingMock.mockReturnValue(
      result({
        items: [
          makeRow({
            ticker: 'KGH',
            weeklyAgreement: 'confirms',
            weeklyRating: 78,
            weeklySignal: 'Buy',
          }),
          makeRow({
            ticker: 'PKN',
            weeklyAgreement: 'conflicts',
            weeklyRating: 22,
            weeklySignal: 'Sell',
          }),
        ],
        total: 2,
      }),
    )
    renderWithProviders(<DashboardPage />)
    // Rendered in both the desktop table and the mobile card list.
    expect(screen.getAllByText(/1W ✓/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/1W ✗/).length).toBeGreaterThan(0)
  })

  it('shows no weekly chip when the weekly read is neutral or unavailable', () => {
    useInfiniteRankingMock.mockReturnValue(
      result({
        items: [
          makeRow({ ticker: 'KGH', weeklyAgreement: 'neutral', weeklyRating: 50 }),
          makeRow({ ticker: 'PKN' }), // no weekly reading at all
        ],
        total: 2,
      }),
    )
    renderWithProviders(<DashboardPage />)
    expect(screen.queryByText(/1W ✓/)).not.toBeInTheDocument()
    expect(screen.queryByText(/1W ✗/)).not.toBeInTheDocument()
  })

  it('re-sorts through the data hook when a column header is clicked', async () => {
    const user = userEvent.setup()
    renderWithProviders(<DashboardPage />)

    // Default sort is the latest session's price change, descending.
    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [{ key: 'priceChangePct', dir: 'desc' }],
    })

    await user.click(screen.getByRole('button', { name: 'Sort by Company' }))

    // The last render requested a ticker-sorted page (ascending for a label col).
    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [{ key: 'ticker', dir: 'asc' }],
    })
  })

  it('shift-clicking a header keeps the default first, and clicking it again flips only its direction', async () => {
    const user = userEvent.setup()
    renderWithProviders(<DashboardPage />)

    await user.keyboard('{Shift>}')
    await user.click(screen.getByRole('button', { name: 'Sort by Company' }))
    await user.keyboard('{/Shift}')

    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [
        { key: 'priceChangePct', dir: 'desc' },
        { key: 'ticker', dir: 'asc' },
      ],
    })

    // The header now says which level it is.
    expect(
      screen.getByRole('button', { name: 'Sort by Company (level 2)' }),
    ).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Sort by Company (level 2)' }))
    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [
        { key: 'priceChangePct', dir: 'desc' },
        { key: 'ticker', dir: 'desc' },
      ],
    })
  })

  // Below `lg` the table is swapped for a card list with no column headers,
  // so the toolbar's Sort menu is the only way to re-order there.
  it('re-sorts from the mobile Sort menu', async () => {
    const user = userEvent.setup()
    renderWithProviders(<DashboardPage />)

    // The trigger names the column currently sorted on. Tapping a column that
    // is not sorted on adds it as a "then by" level (the touch equivalent of
    // shift-click), so the opening sort stays primary.
    await user.click(screen.getByRole('button', { name: /^Change/ }))
    await user.click(screen.getByRole('menuitem', { name: /Price/ }))

    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [
        { key: 'priceChangePct', dir: 'desc' },
        { key: 'lastPrice', dir: 'desc' },
      ],
    })

    // Flipping that level's direction re-requests it ascending.
    await user.click(screen.getByRole('button', { name: /^Change/ }))
    await user.click(screen.getByRole('button', { name: 'Price ascending' }))

    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [
        { key: 'priceChangePct', dir: 'desc' },
        { key: 'lastPrice', dir: 'asc' },
      ],
    })

    // Setting a direction keeps the panel open (you may want to flip it back),
    // so the remove button is already on screen.
    await user.click(
      screen.getByRole('button', { name: 'Remove Price from the sort' }),
    )

    expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
      sort: [{ key: 'priceChangePct', dir: 'desc' }],
    })
  })

  // The stars live in localStorage, so "favorites only" cannot be a client-side
  // filter — the backend gets the starred tickers as an allow-list.
  describe('favorites filter', () => {
    it('sends the starred tickers when the toggle is on', async () => {
      localStorage.setItem(FAVORITES_KEY, JSON.stringify({ PKN: true, KGH: false }))
      const user = userEvent.setup()
      renderWithProviders(<DashboardPage />)

      // Off by default: the whole ranking, no allow-list.
      expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0].tickers).toBeUndefined()

      await user.click(screen.getByRole('button', { name: /Favorites/i }))
      expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
        tickers: ['PKN'],
      })

      // Toggling back off drops the allow-list again.
      await user.click(screen.getByRole('button', { name: /Favorites/i }))
      expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0].tickers).toBeUndefined()
    })

    it('explains an empty favorites list instead of blaming the filters', async () => {
      useInfiniteRankingMock.mockReturnValue(result({ items: [], total: 0 }))
      const user = userEvent.setup()
      renderWithProviders(<DashboardPage />)

      await user.click(screen.getByRole('button', { name: /Favorites/i }))
      expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0]).toMatchObject({
        tickers: [],
      })
      expect(
        screen.getByText(/You have not starred any company yet/i),
      ).toBeInTheDocument()

      // And offers a way back to the full list.
      await user.click(screen.getByRole('button', { name: /Show all companies/i }))
      expect(useInfiniteRankingMock.mock.calls.at(-1)?.[0].tickers).toBeUndefined()
    })
  })
})

// Keep the archived view covered for deliberate reactivation.
vi.mock("../lib/methodStatus", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/methodStatus")>(),
  CLASSIC_VSA_ENABLED: true,
}))
