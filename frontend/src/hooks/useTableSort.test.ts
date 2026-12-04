import { useState } from 'react'
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { SortLevel } from '../lib/sorting'
import { useTableSort } from './useTableSort'

type Key = 'rating' | 'sector' | 'ticker' | 'price'
const initialDir = (key: Key) => key === 'sector' || key === 'ticker' ? 'asc' : 'desc'
const initial = { key: 'rating', dir: 'desc' } as const

describe('shared table sorting hook', () => {
  it('starts with the default and replaces it on the first new header click', () => {
    const { result } = renderHook(() => useTableSort<Key>(initial, initialDir))
    expect(result.current.key).toBe('rating:desc')
    act(() => result.current.onHeaderSort('sector', false))
    expect(result.current.sort).toEqual([{ key: 'sector', dir: 'asc' }])
  })

  it('adds later columns as tie-breakers without losing priority', () => {
    const { result } = renderHook(() => useTableSort<Key>(initial, initialDir))
    act(() => result.current.onHeaderSort('sector', false))
    act(() => result.current.onHeaderSort('rating', false))
    act(() => result.current.onHeaderSort('sector', false))
    expect(result.current.sort).toEqual([{ key: 'sector', dir: 'desc' }, { key: 'rating', dir: 'desc' }])
  })

  it('shift-click adds to the initial ordering and cycles a secondary column out', () => {
    const { result } = renderHook(() => useTableSort<Key>(initial, initialDir))
    act(() => result.current.onHeaderSort('sector', true))
    expect(result.current.sort).toHaveLength(2)
    act(() => result.current.onHeaderSort('sector', true))
    expect(result.current.sort[1]).toEqual({ key: 'sector', dir: 'desc' })
    act(() => result.current.onHeaderSort('sector', true))
    expect(result.current.sort).toEqual([initial])
  })

  it('keeps the first two priorities when adding a fourth column', () => {
    const { result } = renderHook(() => useTableSort<Key>(initial, initialDir))
    for (const column of ['sector', 'ticker', 'price'] as const) {
      act(() => result.current.onHeaderSort(column, true))
    }
    expect(result.current.sort).toEqual([initial, { key: 'sector', dir: 'asc' }, { key: 'price', dir: 'desc' }])
  })

  it('supports menu replacement, explicit direction and removal while notifying pagination', () => {
    const onChange = vi.fn()
    const { result } = renderHook(() => useTableSort<Key>(initial, initialDir, onChange))
    act(() => result.current.onSort('sector'))
    act(() => result.current.onSort('ticker', true))
    act(() => result.current.onSortDirChange('ticker', 'desc'))
    act(() => result.current.onRemoveLevel('sector'))
    act(() => result.current.onRemoveLevel('ticker'))
    expect(result.current.sort).toEqual([{ key: 'ticker', dir: 'desc' }])
    expect(onChange).toHaveBeenCalledTimes(5)
  })

  it('updates controlled URL state as well as local table state', () => {
    const { result } = renderHook(() => {
      const state = useState<SortLevel<Key>[]>([{ key: 'ticker', dir: 'asc' }])
      return { state: state[0], table: useTableSort<Key>(initial, initialDir, undefined, state) }
    })
    act(() => result.current.table.onHeaderSort('price', false))
    expect(result.current.state).toEqual([{ key: 'ticker', dir: 'asc' }, { key: 'price', dir: 'desc' }])
    expect(result.current.table.key).toBe('ticker:asc,price:desc')
  })
})
