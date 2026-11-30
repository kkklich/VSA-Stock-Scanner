import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchMethods, type ApiTradingMethod } from '../api/stocksApi'

vi.mock('../api/stocksApi', () => ({ fetchMethods: vi.fn() }))

const catalogue = ['vsa', 'vsa3', 'glinicki', 'vsa4', 'minervini'].map(
  id => ({ id, name: id }),
) as ApiTradingMethod[]
let useMethods: typeof import('./useMethods').useMethods

beforeEach(async () => {
  vi.resetModules()
  vi.mocked(fetchMethods).mockReset().mockResolvedValue(catalogue)
  useMethods = (await import('./useMethods')).useMethods
})

afterEach(() => vi.restoreAllMocks())

it('filters archived entries even when an older server advertises them', async () => {
  const { result } = renderHook(useMethods)
  await waitFor(() => expect(result.current.loading).toBe(false))
  expect(result.current.methods.map((m) => m.id)).toEqual(['vsa4', 'minervini'])
})

it('shares an in-flight catalogue between cards and reuses it on the next page', async () => {
  let finish!: (rows: ApiTradingMethod[]) => void
  vi.mocked(fetchMethods).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const first = renderHook(useMethods)
  const second = renderHook(useMethods)
  expect(fetchMethods).toHaveBeenCalledTimes(1)
  await act(async () => finish(catalogue))
  expect(first.result.current.loading).toBe(false)
  expect(second.result.current.methods).toEqual(first.result.current.methods)
  first.unmount()
  second.unmount()

  const nextPage = renderHook(useMethods)
  expect(nextPage.result.current.loading).toBe(false)
  expect(nextPage.result.current.methods.map(m => m.id)).toEqual(['vsa4', 'minervini'])
  expect(fetchMethods).toHaveBeenCalledTimes(1)
})

it('retries on the next mount after a catalogue request fails', async () => {
  vi.mocked(fetchMethods).mockRejectedValueOnce(new Error('offline'))
  const failed = renderHook(useMethods)
  await waitFor(() => expect(failed.result.current.error).toBe('offline'))
  failed.unmount()
  const retry = renderHook(useMethods)
  await waitFor(() => expect(retry.result.current.loading).toBe(false))
  expect(retry.result.current.error).toBeNull()
  expect(retry.result.current.methods).toHaveLength(2)
  expect(fetchMethods).toHaveBeenCalledTimes(2)
})

it('refreshes an expired catalogue on the next page visit', async () => {
  const clock = vi.spyOn(Date, 'now').mockReturnValue(1_000)
  const first = renderHook(useMethods)
  await waitFor(() => expect(first.result.current.loading).toBe(false))
  first.unmount()
  clock.mockReturnValue(301_001)
  const nextPage = renderHook(useMethods)
  await waitFor(() => expect(nextPage.result.current.loading).toBe(false))
  expect(fetchMethods).toHaveBeenCalledTimes(2)
})
