import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchInsiderTransactions, type ApiInsiderTransactionsResponse } from '../api/stocksApi'
import { useInsiderTransactions } from './useInsiderTransactions'

vi.mock('../api/stocksApi', () => ({ fetchInsiderTransactions: vi.fn() }))
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))

const response = (ticker: string): ApiInsiderTransactionsResponse => ({
  ticker, name: ticker, market: 'gpw', currency: 'PLN',
  summary: {
    totalPurchasesCount: 0, totalSalesCount: 0, totalPurchasesShares: 0,
    totalSalesShares: 0, totalPurchasesValue: 0, totalSalesValue: 0,
    netShares: 0, netValue: 0, currency: 'PLN',
  },
  transactions: [], chartMarkers: [], byInsider: [], warnings: [],
})

beforeEach(() => vi.mocked(fetchInsiderTransactions).mockReset())
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('useInsiderTransactions', () => {
  it('shows saved data while refreshing and picks up new data without forcing another job', async () => {
    vi.useFakeTimers()
    const saved = { ...response('CBF'), refreshing: true, warnings: ['Saved data'] }
    const fresh = { ...response('CBF'), refreshing: false, warnings: ['Updated data'] }
    vi.mocked(fetchInsiderTransactions)
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce(fresh)
    const { result } = renderHook(() => useInsiderTransactions('cbf'))
    await act(async () => {})
    expect(result.current.data).toEqual(saved)
    expect(result.current.loading).toBe(true)
    expect(fetchInsiderTransactions).toHaveBeenCalledTimes(1)

    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
    expect(result.current.data).toEqual(fresh)
    expect(result.current.loading).toBe(false)
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('cbf', { includeAll: false })
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(fetchInsiderTransactions).toHaveBeenCalledTimes(2)
  })

  it('forces only the first manual refresh request and preserves saved data while polling', async () => {
    vi.useFakeTimers()
    const saved = response('CBF')
    vi.mocked(fetchInsiderTransactions)
      .mockResolvedValueOnce(saved)
      .mockResolvedValueOnce({ ...saved, refreshing: true })
      .mockResolvedValueOnce({ ...saved, refreshing: false })
    const { result } = renderHook(() => useInsiderTransactions('cbf'))
    await act(async () => {})
    await act(async () => result.current.refresh())
    expect(result.current.data?.ticker).toBe('CBF')
    expect(result.current.loading).toBe(true)
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('cbf', {
      includeAll: false, refresh: true,
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('cbf', { includeAll: false })
    expect(result.current.loading).toBe(false)
  })

  it('stops polling the previous ticker and clears pending polls on unmount', async () => {
    vi.useFakeTimers()
    vi.mocked(fetchInsiderTransactions)
      .mockResolvedValueOnce({ ...response('CBF'), refreshing: true })
      .mockResolvedValue({ ...response('PKO'), refreshing: true })
    const { result, rerender, unmount } = renderHook(
      ({ ticker }) => useInsiderTransactions(ticker), { initialProps: { ticker: 'cbf' } },
    )
    await act(async () => {})
    rerender({ ticker: 'pko' })
    await act(async () => {})
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
    expect(result.current.data?.ticker).toBe('PKO')
    expect(fetchInsiderTransactions).toHaveBeenCalledTimes(3)
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('pko', { includeAll: false })
    unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(fetchInsiderTransactions).toHaveBeenCalledTimes(3)
  })

  it('keeps saved data and stops polling if a follow-up request fails', async () => {
    vi.useFakeTimers()
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    const saved = { ...response('CBF'), refreshing: true }
    vi.mocked(fetchInsiderTransactions)
      .mockResolvedValueOnce(saved)
      .mockRejectedValueOnce(new Error('offline'))
    const { result } = renderHook(() => useInsiderTransactions('cbf'))
    await act(async () => {})
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
    expect(result.current.data).toEqual(saved)
    expect(result.current.loading).toBe(false)
    expect(result.current.error).toBe('insider.loadError')
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(fetchInsiderTransactions).toHaveBeenCalledTimes(2)
  })

  it('refreshes ESPI explicitly without forcing later filter requests', async () => {
    vi.mocked(fetchInsiderTransactions).mockResolvedValue(response('CBF'))
    const { result, rerender } = renderHook(
      ({ all }) => useInsiderTransactions('cbf', all), { initialProps: { all: false } },
    )
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('cbf', { includeAll: false })

    act(() => result.current.refresh())
    await waitFor(() => expect(fetchInsiderTransactions).toHaveBeenCalledTimes(2))
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('cbf', {
      includeAll: false, refresh: true,
    })
    await waitFor(() => expect(result.current.loading).toBe(false))

    rerender({ all: true })
    await waitFor(() => expect(fetchInsiderTransactions).toHaveBeenCalledTimes(3))
    expect(fetchInsiderTransactions).toHaveBeenLastCalledWith('cbf', { includeAll: true })
  })

  it('shows a fetch error and keeps existing records when a refresh fails', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.mocked(fetchInsiderTransactions)
      .mockResolvedValueOnce(response('CBF'))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(response('CBF'))
    const { result } = renderHook(() => useInsiderTransactions('cbf'))
    await waitFor(() => expect(result.current.data?.ticker).toBe('CBF'))

    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.error).toBe('insider.loadError'))
    expect(result.current.data?.ticker).toBe('CBF')
    expect(result.current.loading).toBe(false)

    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.error).toBeNull()
  })

  it('ignores the previous ticker response after switching to another company', async () => {
    let finishOld!: (data: ApiInsiderTransactionsResponse) => void
    vi.mocked(fetchInsiderTransactions)
      .mockImplementationOnce(() => new Promise((resolve) => { finishOld = resolve }))
      .mockResolvedValueOnce(response('PKO'))
    const { result, rerender } = renderHook(
      ({ ticker }) => useInsiderTransactions(ticker), { initialProps: { ticker: 'cbf' } },
    )
    rerender({ ticker: 'pko' })
    await waitFor(() => expect(result.current.data?.ticker).toBe('PKO'))
    await act(async () => finishOld(response('CBF')))
    expect(result.current.data?.ticker).toBe('PKO')
  })

  it('clears a pending load when the ticker is removed', async () => {
    vi.mocked(fetchInsiderTransactions).mockImplementation(() => new Promise(() => {}))
    const { result, rerender } = renderHook(
      ({ ticker }: { ticker: string | null }) => useInsiderTransactions(ticker),
      { initialProps: { ticker: 'cbf' as string | null } },
    )
    expect(result.current.loading).toBe(true)
    rerender({ ticker: null })
    expect(result.current.loading).toBe(false)
    expect(result.current.data).toBeNull()
    act(() => result.current.refresh())
    expect(fetchInsiderTransactions).toHaveBeenCalledTimes(1)
  })
})
