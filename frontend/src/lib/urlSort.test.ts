import { describe, expect, it } from 'vitest'
import { sortParam } from './urlSort'

const allowed = ['sector', 'rating', 'price', 'ticker'] as const
const field = sortParam({ key: 'rating', dir: 'desc' }, allowed)

describe('sort URL state', () => {
  it('retains valid priorities while dropping unknown keys, duplicate keys and invalid directions', () => {
    const params = new URLSearchParams({
      sortBy: 'unknown,sector,sector,price,rating,ticker', sortDir: 'asc,asc,desc,sideways,desc,asc',
    })
    expect(field.read(params, 'sort')).toEqual([
      { key: 'sector', dir: 'asc' }, { key: 'rating', dir: 'desc' }, { key: 'ticker', dir: 'asc' },
    ])
  })

  it('caps URL input at the same three priorities accepted by the API', () => {
    expect(field.read(new URLSearchParams({ sortBy: allowed.join(','), sortDir: 'asc,desc,asc,desc' }), 'sort'))
      .toEqual([{ key: 'sector', dir: 'asc' }, { key: 'rating', dir: 'desc' }, { key: 'price', dir: 'asc' }])
  })

  it.each(['', 'sortBy=price', 'sortBy=unknown&sortDir=asc', 'sortBy=price&sortDir=DESC'])('falls back when there is no complete valid sort: %s', query => {
      expect(field.read(new URLSearchParams(query), 'sort')).toEqual([{ key: 'rating', dir: 'desc' }])
  })

  it('supports pages with no default ordering', () => {
    expect(sortParam(null, allowed).read(new URLSearchParams(), 'sort')).toEqual([])
  })

  it('round-trips multiple priorities and preserves unrelated filters', () => {
    const params = new URLSearchParams('q=PKN&page=2')
    const levels = [{ key: 'sector', dir: 'asc' }, { key: 'rating', dir: 'desc' }] as const
    field.write(params, 'sort', [...levels])
    expect(field.read(params, 'sort')).toEqual(levels)
    expect(params.get('q')).toBe('PKN')
    expect(params.get('page')).toBe('2')
    field.write(params, 'sort', [])
    expect(params.toString()).toBe('q=PKN&page=2')
  })
})
