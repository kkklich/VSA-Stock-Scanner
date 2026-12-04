import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { usePersistentState } from './usePersistentState'

beforeEach(() => localStorage.clear())

describe('persistent UI preferences', () => {
  it('restores a saved value instead of replacing it with defaults', () => {
    localStorage.setItem('test:preferences', JSON.stringify({ limit: 50 }))
    const { result } = renderHook(() => usePersistentState('test:preferences', { limit: 25 }))
    expect(result.current[0]).toEqual({ limit: 50 })
  })

  it('persists functional updates and restores them on remount', () => {
    const first = renderHook(() => usePersistentState('test:count', 0))
    act(() => first.result.current[1](value => value + 1))
    expect(localStorage.getItem('test:count')).toBe('1')
    first.unmount()
    expect(renderHook(() => usePersistentState('test:count', 0)).result.current[0]).toBe(1)
  })

  it('recovers from corrupt JSON', () => {
    localStorage.setItem('test:preferences', '{broken')
    const { result } = renderHook(() => usePersistentState('test:preferences', ['rating']))
    expect(result.current[0]).toEqual(['rating'])
    expect(JSON.parse(localStorage.getItem('test:preferences')!)).toEqual(['rating'])
  })

  it('keeps independent settings keys separate', () => {
    const { result } = renderHook(() => [
      usePersistentState('test:scanner', 25), usePersistentState('test:portfolio', 10),
    ] as const)
    act(() => result.current[0][1](50))
    expect(result.current[1][0]).toBe(10)
    expect(localStorage.getItem('test:portfolio')).toBe('10')
  })

  it('continues in memory when storage reads and writes are blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
    const { result } = renderHook(() => usePersistentState('test:blocked', 3))
    act(() => result.current[1](4))
    expect(result.current[0]).toBe(4)
  })
})
