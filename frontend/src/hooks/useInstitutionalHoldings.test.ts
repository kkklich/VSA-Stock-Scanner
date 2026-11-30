import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchInstitutionalHoldings, type InstitutionalResponse } from '../api/institutionalApi'
import { useInstitutionalHoldings } from './useInstitutionalHoldings'

vi.mock('../api/institutionalApi', () => ({ fetchInstitutionalHoldings: vi.fn() }))
const response = (ticker = 'aapl.us', refreshing = false): InstitutionalResponse => ({
  ticker, refreshing, enabled: true, supported: true, holdings: [], managers: [],
})

beforeEach(() => vi.mocked(fetchInstitutionalHoldings).mockReset())
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

it('polls only while background fetching is active and stops when finished', async () => {
  vi.useFakeTimers()
  vi.mocked(fetchInstitutionalHoldings).mockResolvedValueOnce(response('aapl.us', true))
    .mockResolvedValue(response())
  const { result, unmount } = renderHook(() => useInstitutionalHoldings('aapl.us'))
  await act(async () => {})
  expect(result.current.loading).toBe(true)
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(result.current.loading).toBe(false)
  await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
  expect(fetchInstitutionalHoldings).toHaveBeenCalledTimes(2)
  unmount()
})

it('cancels old ticker requests and does not display a late response for another stock', async () => {
  let resolve!: (value: InstitutionalResponse) => void
  vi.mocked(fetchInstitutionalHoldings).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    .mockResolvedValue(response('msft.us'))
  const { result, rerender, unmount } = renderHook(({ ticker }) => useInstitutionalHoldings(ticker),
    { initialProps: { ticker: 'aapl.us' } })
  const signal = vi.mocked(fetchInstitutionalHoldings).mock.calls[0][1]!
  rerender({ ticker: 'msft.us' })
  await act(async () => {})
  expect(signal.aborted).toBe(true)
  await act(async () => { resolve(response()) })
  expect(result.current.data?.ticker).toBe('msft.us')
  unmount()
})

it.each(['kgh', 'btc-usd.us', 'sap.de'])('does not fetch unsupported instrument %s', async ticker => {
  const { result } = renderHook(() => useInstitutionalHoldings(ticker))
  await act(async () => {})
  expect(fetchInstitutionalHoldings).not.toHaveBeenCalled()
  expect(result.current.supported).toBe(false)
})

it('exposes a retry after a failed read', async () => {
  vi.mocked(fetchInstitutionalHoldings).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(response())
  const { result } = renderHook(() => useInstitutionalHoldings('aapl.us'))
  await act(async () => {})
  expect(result.current.failed).toBe(true)
  await act(async () => result.current.retry())
  expect(result.current.failed).toBe(false)
  expect(result.current.data?.ticker).toBe('aapl.us')
})
