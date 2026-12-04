import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  createPreset, EMPTY_FILTERS, FILTER_PRESETS_KEY, filtersActive, loadPresets, savePresets,
} from './filterPresets'

beforeEach(() => localStorage.clear())

describe('browser saved filters', () => {
  it.each(['{broken', 'null', '{}', '123'])('recovers from invalid stored data: %s', raw => {
    localStorage.setItem(FILTER_PRESETS_KEY, raw)
    expect(loadPresets()).toEqual([])
  })

  it('skips malformed entries without discarding valid older presets', () => {
    localStorage.setItem(FILTER_PRESETS_KEY, JSON.stringify([
      null, { id: 123, name: 'Invalid' }, { id: 'missing-name' },
      { id: 'legacy', name: 'Energy', filters: { sector: 'Energy' } },
    ]))
    expect(loadPresets()).toEqual([{
      id: 'legacy', name: 'Energy', createdAt: '1970-01-01T00:00:00.000Z',
      filters: { ...EMPTY_FILTERS, sector: 'Energy' },
    }])
  })

  it('recovers a stable legacy creation time so repeated account imports agree', () => {
    localStorage.setItem(FILTER_PRESETS_KEY, JSON.stringify([
      { id: '1700000000000-abc', name: 'Legacy', filters: {} },
    ]))
    const first = loadPresets()
    expect(first[0].createdAt).toBe('2023-11-14T22:13:20.000Z')
    expect(loadPresets()).toEqual(first)
  })

  it('copies filters when capturing a preset instead of tracking later form edits', () => {
    const filters = { ...EMPTY_FILTERS, minRating: 60 }
    const saved = createPreset('  My screen  ', filters)
    filters.minRating = 10
    expect(saved.name).toBe('My screen')
    expect(saved.filters.minRating).toBe(60)
    expect(saved.filters).not.toBe(filters)
    expect(Number.isFinite(Date.parse(saved.createdAt))).toBe(true)
  })

  it('reports a quota failure and preserves the last saved filters', () => {
    const original = createPreset('Original', EMPTY_FILTERS)
    expect(savePresets([original])).toBe(true)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
    expect(savePresets([createPreset('New', EMPTY_FILTERS)])).toBe(false)
    expect(loadPresets()).toEqual([original])
  })

  it('does not mutate default filters or another loaded preset', () => {
    savePresets([createPreset('First', EMPTY_FILTERS), createPreset('Second', EMPTY_FILTERS)])
    const loaded = loadPresets()
    loaded[0].filters.insiderDays = 1
    expect(loaded[1].filters.insiderDays).toBe(100)
    expect(EMPTY_FILTERS.insiderDays).toBe(100)
    expect(loadPresets()[0].filters.insiderDays).toBe(100)
  })

  it.each(['minPrice', 'maxPrice', 'minVolume', 'maxDaysSinceSignal'] as const)('treats a zero-valued %s limit as an active filter', field => {
    expect(filtersActive({ ...EMPTY_FILTERS, [field]: 0 })).toBe(true)
  })

  it('ignores a whitespace-only search when deciding whether filters are active', () => {
    expect(filtersActive({ ...EMPTY_FILTERS, q: '   ' })).toBe(false)
  })
})
