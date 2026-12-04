import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchRanking, type ApiRankingItem } from '../api/stocksApi'
import { settingsQueryValue } from '../lib/vsaSettings'
import { useInfiniteRanking, useRanking } from './useRanking'

const version = vi.hoisted(() => ({ value: 0 }))
vi.mock('./useDataVersion', () => ({ useDataVersion: () => version.value }))
vi.mock('../api/stocksApi', () => ({ fetchRanking: vi.fn() }))
vi.mock('../lib/vsaSettings', () => ({ settingsQueryValue: vi.fn() }))

function item(ticker: string): ApiRankingItem {
  return {
    ticker, name: ticker, lastPrice: 100, priceChangePct: 1, currentRating: 70,
    ratingChange: 2, lastSignal: 'Buy', daysSinceSignal: 1, sparkline: [99, 100], volume: 1000,
    sector: null, aiConfidence: 0, distFrom52wHighPct: null, distFrom52wLowPct: null,
    isNew52wHigh: false, isNew52wLow: false, methodResults: {}, combinedScore: null,
    weeklyRating: null, weeklySignal: null, weeklyAgreement: null,
  }
}
const page = (...tickers: string[]) => ({ items: tickers.map(item), total: tickers.length })

beforeEach(() => {
  version.value = 0
  vi.mocked(fetchRanking).mockReset().mockResolvedValue(page('PKN'))
  vi.mocked(settingsQueryValue).mockReset().mockReturnValue(undefined)
})

describe('ranking requests', () => {
  it('waits for market resolution before issuing the first request', async () => {
    const { result, rerender } = renderHook(({ enabled }) => useRanking({ market: 'gpw' }, { enabled }), {
      initialProps: { enabled: false },
    })
    expect(fetchRanking).not.toHaveBeenCalled()
    rerender({ enabled: true })
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.data).toEqual(page('PKN').items)
  })

  it('does not reload when a render recreates the same query object', async () => {
    const { result, rerender } = renderHook(({ q }) => useRanking({ q }), { initialProps: { q: 'PKN' } })
    await waitFor(() => expect(result.current.loading).toBe(false))
    rerender({ q: 'PKN' })
    expect(fetchRanking).toHaveBeenCalledOnce()
  })

  it('never lets a late search response replace the newer query', async () => {
    let finish!: (value: Awaited<ReturnType<typeof fetchRanking>>) => void
    vi.mocked(fetchRanking).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    vi.mocked(fetchRanking).mockResolvedValue(page('KGH'))
    const { result, rerender } = renderHook(({ q }) => useRanking({ q }), { initialProps: { q: 'PKN' } })
    rerender({ q: 'KGH' })
    await waitFor(() => expect(result.current.data?.[0].ticker).toBe('KGH'))
    await act(async () => finish(page('PKN')))
    expect(result.current.data?.[0].ticker).toBe('KGH')
    expect(result.current.total).toBe(1)
  })

  it('keeps visible results through a failed automatic background reload', async () => {
    const { result, rerender } = renderHook(() => useRanking({ market: 'gpw' }))
    await waitFor(() => expect(result.current.loading).toBe(false))
    let fail!: (reason: Error) => void
    vi.mocked(fetchRanking).mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject }))
    version.value++
    rerender()
    expect(result.current.loading).toBe(false)
    expect(result.current.data?.[0].ticker).toBe('PKN')
    await act(async () => fail(new Error('Offline')))
    expect(result.current.error).toBeNull()
    expect(result.current.data?.[0].ticker).toBe('PKN')
  })

  it('lets an explicit retry recover from a failed first load', async () => {
    vi.mocked(fetchRanking).mockRejectedValueOnce(new Error('Unavailable'))
    const { result } = renderHook(() => useRanking())
    await waitFor(() => expect(result.current.error).toBe('Unavailable'))
    act(() => result.current.refetch())
    await waitFor(() => expect(result.current.data?.[0].ticker).toBe('PKN'))
    expect(result.current.error).toBeNull()
    expect(result.current.loading).toBe(false)
  })

  it('includes the saved scanner settings in a filtered ranking request', async () => {
    vi.mocked(settingsQueryValue).mockReturnValue('{"sos":{"volMult":3}}')
    const { result } = renderHook(() => useRanking({ sector: 'Energy', page: 2 }))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(fetchRanking).toHaveBeenCalledWith({ sector: 'Energy', page: 2, settings: '{"sos":{"volMult":3}}' })
  })
})

describe('infinite ranking', () => {
  it('appends one page despite repeated observer notifications during a load', async () => {
    vi.mocked(fetchRanking).mockResolvedValueOnce({ ...page('PKN', 'KGH'), total: 4 })
    let finish!: (value: Awaited<ReturnType<typeof fetchRanking>>) => void
    vi.mocked(fetchRanking).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { result } = renderHook(() => useInfiniteRanking({ pageSize: 2 }))
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => { result.current.loadMore(); result.current.loadMore() })
    expect(fetchRanking).toHaveBeenCalledTimes(2)
    expect(result.current.loadingMore).toBe(true)
    expect(fetchRanking).toHaveBeenLastCalledWith(expect.objectContaining({ page: 2 }))
    await act(async () => finish({ ...page('CDR', 'DNP'), total: 4 }))
    expect(result.current.items?.map(row => row.ticker)).toEqual(['PKN', 'KGH', 'CDR', 'DNP'])
    expect(result.current.hasMore).toBe(false)
  })

  it('resets to page one after a filter change and discards the old pending page', async () => {
    vi.mocked(fetchRanking).mockResolvedValueOnce({ ...page('PKN'), total: 2 })
    let finish!: (value: Awaited<ReturnType<typeof fetchRanking>>) => void
    vi.mocked(fetchRanking).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    vi.mocked(fetchRanking).mockResolvedValue(page('AAPL.US'))
    const { result, rerender } = renderHook(({ market }) => useInfiniteRanking({ market, pageSize: 1 }), {
      initialProps: { market: 'gpw' },
    })
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => result.current.loadMore())
    rerender({ market: 'us' })
    await waitFor(() => expect(result.current.items?.[0].ticker).toBe('AAPL.US'))
    expect(fetchRanking).toHaveBeenLastCalledWith(expect.objectContaining({ market: 'us', page: 1 }))
    await act(async () => finish({ ...page('KGH'), total: 2 }))
    expect(result.current.items?.map(row => row.ticker)).toEqual(['AAPL.US'])
  })

  it('refreshes all visible pages together without losing pagination position', async () => {
    vi.mocked(fetchRanking).mockResolvedValueOnce({ ...page('PKN', 'KGH'), total: 6 })
      .mockResolvedValueOnce({ ...page('CDR', 'DNP'), total: 6 })
      .mockResolvedValueOnce({ ...page('PKN', 'KGH', 'CDR', 'DNP'), total: 6 })
      .mockResolvedValue({ ...page('ALE', 'XTB'), total: 6 })
    const { result, rerender } = renderHook(() => useInfiniteRanking({ pageSize: 2 }))
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => result.current.loadMore())
    await waitFor(() => expect(result.current.items).toHaveLength(4))
    version.value++
    rerender()
    await waitFor(() => expect(fetchRanking).toHaveBeenCalledTimes(3))
    expect(fetchRanking).toHaveBeenLastCalledWith(expect.objectContaining({ page: 1, pageSize: 4 }))
    act(() => result.current.loadMore())
    await waitFor(() => expect(result.current.items).toHaveLength(6))
    expect(fetchRanking).toHaveBeenLastCalledWith(expect.objectContaining({ page: 3, pageSize: 2 }))
  })

  it('returns to the first page when the user explicitly refreshes', async () => {
    vi.mocked(fetchRanking).mockResolvedValueOnce({ ...page('PKN'), total: 2 })
      .mockResolvedValueOnce({ ...page('KGH'), total: 2 })
      .mockResolvedValue(page('CDR'))
    const { result } = renderHook(() => useInfiniteRanking({ pageSize: 1 }))
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => result.current.loadMore())
    await waitFor(() => expect(result.current.items).toHaveLength(2))
    act(() => result.current.refetch())
    await waitFor(() => expect(result.current.items?.[0].ticker).toBe('CDR'))
    expect(result.current.items).toHaveLength(1)
    expect(fetchRanking).toHaveBeenLastCalledWith(expect.objectContaining({ page: 1 }))
  })
})
