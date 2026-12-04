import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchRefreshStatus, triggerRefresh, type ApiRefreshStatus } from '../api/stocksApi'
import { noteRefreshStatus } from './useDataVersion'
import { useRefresh } from './useRefresh'

vi.mock('../api/stocksApi', () => ({ fetchRefreshStatus: vi.fn(), triggerRefresh: vi.fn() }))
vi.mock('./useDataVersion', () => ({ noteRefreshStatus: vi.fn() }))

const idle: ApiRefreshStatus = {
  state: 'idle', lastStartedAt: null, lastRefreshAt: null, lastError: null,
  stocksRanked: null, dbEnabled: true,
}
const running: ApiRefreshStatus = { ...idle, state: 'running' }

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  vi.mocked(fetchRefreshStatus).mockResolvedValue(idle)
  vi.mocked(triggerRefresh).mockResolvedValue(running)
})
afterEach(() => vi.useRealTimers())

describe('market refresh lifecycle', () => {
  it('reads status without starting a refresh or polling an idle backend', async () => {
    const { result } = renderHook(() => useRefresh())
    await act(async () => {})
    expect(result.current.status).toEqual(idle)
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(fetchRefreshStatus).toHaveBeenCalledOnce()
    expect(triggerRefresh).not.toHaveBeenCalled()
  })

  it('adopts an existing refresh and calls the latest completion callback exactly once', async () => {
    vi.mocked(fetchRefreshStatus).mockResolvedValueOnce(running).mockResolvedValue(idle)
    const first = vi.fn()
    const latest = vi.fn()
    const { result, rerender } = renderHook(({ onDone }) => useRefresh(onDone), { initialProps: { onDone: first } })
    await act(async () => {})
    expect(result.current.refreshing).toBe(true)
    rerender({ onDone: latest })
    await act(() => vi.advanceTimersByTimeAsync(2_500))
    expect(result.current.refreshing).toBe(false)
    expect(latest).toHaveBeenCalledOnce()
    expect(first).not.toHaveBeenCalled()
    expect(noteRefreshStatus).toHaveBeenLastCalledWith(idle, { bump: false })
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(fetchRefreshStatus).toHaveBeenCalledTimes(2)
  })

  it('ignores another refresh click while a run is active', async () => {
    const { result } = renderHook(() => useRefresh())
    await act(async () => {})
    await act(async () => result.current.refresh())
    act(() => result.current.refresh())
    expect(triggerRefresh).toHaveBeenCalledOnce()
    expect(result.current.refreshing).toBe(true)
  })

  it('can retry a failed trigger and clears the old error', async () => {
    vi.mocked(triggerRefresh).mockRejectedValueOnce(new Error('Unavailable'))
    const { result } = renderHook(() => useRefresh())
    await act(async () => {})
    await act(async () => result.current.refresh())
    expect(result.current.error).toBe('Unavailable')
    expect(result.current.refreshing).toBe(false)
    await act(async () => result.current.refresh())
    expect(result.current.error).toBeNull()
    expect(result.current.refreshing).toBe(true)
  })

  it('reports the completed job error while still reloading the page data', async () => {
    const onDone = vi.fn()
    vi.mocked(fetchRefreshStatus).mockResolvedValueOnce(running)
      .mockResolvedValue({ ...idle, lastError: 'Provider unavailable' })
    const { result } = renderHook(() => useRefresh(onDone))
    await act(async () => {})
    await act(() => vi.advanceTimersByTimeAsync(2_500))
    expect(result.current.error).toBe('Provider unavailable')
    expect(result.current.refreshing).toBe(false)
    expect(onDone).toHaveBeenCalledOnce()
  })

  it('stops polling after a status failure without reporting false completion', async () => {
    vi.mocked(fetchRefreshStatus).mockResolvedValueOnce(running).mockRejectedValue(new Error('Offline'))
    const onDone = vi.fn()
    const { result } = renderHook(() => useRefresh(onDone))
    await act(async () => {})
    await act(() => vi.advanceTimersByTimeAsync(2_500))
    expect(result.current.error).toBe('Offline')
    expect(result.current.refreshing).toBe(false)
    expect(onDone).not.toHaveBeenCalled()
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(fetchRefreshStatus).toHaveBeenCalledTimes(2)
  })

  it('cancels the poll timer when navigating away', async () => {
    vi.mocked(fetchRefreshStatus).mockResolvedValue(running)
    const onDone = vi.fn()
    const { unmount } = renderHook(() => useRefresh(onDone))
    await act(async () => {})
    unmount()
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(fetchRefreshStatus).toHaveBeenCalledOnce()
    expect(onDone).not.toHaveBeenCalled()
  })
})
