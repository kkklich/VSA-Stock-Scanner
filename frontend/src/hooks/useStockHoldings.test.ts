import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { portfolioRequest, type StockHoldings } from '../api/portfoliosApi'
import { useStockHoldings } from './useStockHoldings'

const auth = vi.hoisted(() => ({ user: { id: 1 } as { id: number } | null, loading: false }))
vi.mock('./useAuth', () => ({ useAuth: () => auth }))
vi.mock('../api/portfoliosApi', () => ({ portfolioRequest: vi.fn() }))
const holdings: StockHoldings = { quantity: 3, wallets: [] }

beforeEach(() => {
  auth.user = { id: 1 }
  auth.loading = false
  vi.mocked(portfolioRequest).mockReset().mockResolvedValue(holdings)
})

describe('account-scoped stock holdings', () => {
  it.each(['guest', 'restoring'])('does not request private holdings while %s', async state => {
    if (state === 'guest') auth.user = null
    else auth.loading = true
    const { result } = renderHook(() => useStockHoldings('PKN'))
    await act(async () => {})
    expect(portfolioRequest).not.toHaveBeenCalled()
    expect(result.current.owner).toBeUndefined()
    expect(result.current.holdings).toBeNull()
  })

  it('uses the authenticated owner guard and URL-encodes the ticker', async () => {
    const { result } = renderHook(() => useStockHoldings('BRK/B.US'))
    await waitFor(() => expect(result.current.holdings).toEqual(holdings))
    expect(portfolioRequest).toHaveBeenCalledWith(
      'GET', '/holdings/BRK%2FB.US', undefined, expect.any(AbortSignal), 1,
    )
  })

  it('hides the previous account data immediately when the account changes', async () => {
    const { result, rerender } = renderHook(() => useStockHoldings('PKN'))
    await waitFor(() => expect(result.current.holdings).toEqual(holdings))
    let finish!: (value: StockHoldings) => void
    vi.mocked(portfolioRequest).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    auth.user = { id: 2 }
    rerender()
    expect(result.current.owner).toBe(2)
    expect(result.current.holdings).toBeNull()
    await act(async () => finish({ quantity: 7, wallets: [] }))
    expect(result.current.holdings).toEqual({ quantity: 7, wallets: [] })
    expect(vi.mocked(portfolioRequest).mock.calls[1][4]).toBe(2)
  })

  it('aborts an old ticker read and ignores its late response', async () => {
    let finish!: (value: StockHoldings) => void
    vi.mocked(portfolioRequest).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { result, rerender } = renderHook(({ ticker }) => useStockHoldings(ticker), {
      initialProps: { ticker: 'PKN' },
    })
    const oldSignal = vi.mocked(portfolioRequest).mock.calls[0][3]!
    rerender({ ticker: 'KGH' })
    await waitFor(() => expect(result.current.holdings).toEqual(holdings))
    expect(oldSignal.aborted).toBe(true)
    await act(async () => finish({ quantity: 999, wallets: [] }))
    expect(result.current.holdings).toEqual(holdings)
  })

  it('cannot restore private data from a pending response after sign-out', async () => {
    let finish!: (value: StockHoldings) => void
    vi.mocked(portfolioRequest).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { result, rerender } = renderHook(() => useStockHoldings('PKN'))
    const signal = vi.mocked(portfolioRequest).mock.calls[0][3]!
    auth.user = null
    rerender()
    await act(async () => finish(holdings))
    expect(signal.aborted).toBe(true)
    expect(result.current.owner).toBeUndefined()
    expect(result.current.holdings).toBeNull()
  })

  it('exposes a failed read and retries it for the same owner', async () => {
    vi.mocked(portfolioRequest).mockRejectedValueOnce(new Error('Offline'))
    const { result } = renderHook(() => useStockHoldings('PKN'))
    await waitFor(() => expect(result.current.holdings).toBe('error'))
    act(() => result.current.retry())
    await waitFor(() => expect(result.current.holdings).toEqual(holdings))
    expect(portfolioRequest).toHaveBeenCalledTimes(2)
  })

  it('aborts the outstanding request when navigating away', () => {
    vi.mocked(portfolioRequest).mockImplementation(() => new Promise(() => {}))
    const { unmount } = renderHook(() => useStockHoldings('PKN'))
    const signal = vi.mocked(portfolioRequest).mock.calls[0][3]!
    unmount()
    expect(signal.aborted).toBe(true)
  })
})
