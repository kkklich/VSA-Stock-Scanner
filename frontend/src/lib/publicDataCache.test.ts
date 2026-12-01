import { afterEach, expect, it, vi } from 'vitest'
import { clearPublicDataCache, readPublicData } from './publicDataCache'

afterEach(() => { clearPublicDataCache(); vi.useRealTimers() })

it('shares simultaneous reads and reuses their result until expiry', async () => {
  vi.useFakeTimers()
  const load = vi.fn().mockResolvedValue([{ ticker: 'kgh' }])
  const [first, second] = await Promise.all([
    readPublicData('companies', load), readPublicData('companies', load),
  ])
  expect(first).toBe(second)
  await readPublicData('companies', load)
  expect(load).toHaveBeenCalledTimes(1)
  vi.advanceTimersByTime(5 * 60_000)
  await readPublicData('companies', load)
  expect(load).toHaveBeenCalledTimes(2)
})

it('retries failed reads and isolates tickers', async () => {
  const load = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue('fresh')
  await expect(readPublicData('kgh', load)).rejects.toThrow('offline')
  expect(await readPublicData('kgh', load)).toBe('fresh')
  await readPublicData('pko', load)
  expect(load).toHaveBeenCalledTimes(3)
})

it('does not republish a stale in-flight result after invalidation', async () => {
  let finish!: (value: string) => void
  const old = readPublicData('kgh', () => new Promise<string>(resolve => { finish = resolve }))
  await Promise.resolve()
  clearPublicDataCache()
  const fresh = vi.fn().mockResolvedValue('new')
  expect(await readPublicData('kgh', fresh)).toBe('new')
  finish('old')
  expect(await old).toBe('old')
  expect(await readPublicData('kgh', fresh)).toBe('new')
  expect(fresh).toHaveBeenCalledTimes(1)
})

it('bounds retained responses while retaining recently used data', async () => {
  const load = vi.fn().mockResolvedValue('value')
  for (let i = 0; i < 128; i++) await readPublicData(String(i), load)
  await readPublicData('0', load)
  await readPublicData('extra', load)
  await readPublicData('0', load)
  expect(load).toHaveBeenCalledTimes(129)
  await readPublicData('1', load)
  expect(load).toHaveBeenCalledTimes(130)
})
