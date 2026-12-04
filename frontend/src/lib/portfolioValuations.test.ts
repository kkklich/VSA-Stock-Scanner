import { describe, expect, it } from 'vitest'
import type { Portfolio, Position } from '../api/portfoliosApi'
import { groupWalletValuations } from './portfolioValuations'

function position(overrides: Partial<Position> = {}): Position {
  return {
    ticker: 'PKN', currency: 'PLN', quantity: 2, cost: 100, averagePrice: 50,
    currentPrice: 60, marketValue: 120, unrealizedPnl: 20, unrealizedPnlPct: 20,
    realizedPnl: 5, quoteDate: '2026-12-01', quoteAsOf: null,
    quoteSource: 'close', quoteAgeDays: 0, ...overrides,
  }
}

function wallet(positions: Position[], id = 'wallet'): Portfolio {
  return {
    id, positions, name: id, broker: 'XTB', version: 1, brokerAccountId: null,
    createdAt: '2026-12-01', costMethod: 'fifo', transactions: [], totals: [],
  }
}

describe('combined wallet valuations', () => {
  it('returns no invented totals for empty wallets', () => {
    expect(groupWalletValuations([wallet([])])).toEqual({ positions: [], totals: [] })
    expect(groupWalletValuations([])).toEqual({ positions: [], totals: [] })
  })

  it('combines quantities and recalculates weighted cost and profit without mutating wallets', () => {
    const wallets = [wallet([position()]), wallet([position({
      quantity: 3, cost: 180, marketValue: 180, realizedPnl: -2,
    })], 'ike')]
    const before = structuredClone(wallets)
    const result = groupWalletValuations(wallets)
    expect(result.positions).toEqual([expect.objectContaining({
      quantity: 5, cost: 280, marketValue: 300, averagePrice: 56,
      unrealizedPnl: 20, unrealizedPnlPct: 20 / 280 * 100, realizedPnl: 3,
    })])
    expect(result.totals).toEqual([expect.objectContaining({
      currency: 'PLN', cost: 280, marketValue: 300, missingQuotes: 0, realizedPnl: 3,
    })])
    expect(wallets).toEqual(before)
  })

  it('keeps positions and totals in different currencies separate', () => {
    const result = groupWalletValuations([wallet([
      position(), position({ currency: 'USD', cost: 10, marketValue: 12 }),
    ])])
    expect(result.positions).toHaveLength(2)
    expect(result.totals.map(({ currency, marketValue }) => [currency, marketValue]))
      .toEqual([['PLN', 120], ['USD', 12]])
  })

  it('excludes missing quotes and their cost from partial currency returns', () => {
    const result = groupWalletValuations([wallet([
      position(), position({ ticker: 'KGH', cost: 500, marketValue: null }),
    ])])
    expect(result.totals[0]).toMatchObject({
      marketValue: 120, cost: 100, unrealizedPnl: 20, unrealizedPnlPct: 20,
      missingQuotes: 1, realizedPnl: 10,
    })
    expect(result.positions[1]).toMatchObject({ unrealizedPnl: null, unrealizedPnlPct: null })
  })

  it('reports an entirely unquoted currency as unknown rather than zero', () => {
    const result = groupWalletValuations([wallet([position({ marketValue: null })])])
    expect(result.totals[0]).toMatchObject({
      cost: 0, marketValue: null, unrealizedPnl: null, unrealizedPnlPct: null, missingQuotes: 1,
    })
  })

  it('counts an unquoted ticker once when it is held in two wallets', () => {
    const result = groupWalletValuations([
      wallet([position({ marketValue: null })]), wallet([position({ marketValue: null })], 'ike'),
    ])
    expect(result.positions).toHaveLength(1)
    expect(result.positions[0].quantity).toBe(4)
    expect(result.totals[0].missingQuotes).toBe(1)
  })

  it('retains realized profit on closed positions without inventing a percentage', () => {
    const result = groupWalletValuations([wallet([position({
      quantity: 0, cost: 0, marketValue: 0, realizedPnl: 25,
    })])])
    expect(result.positions[0]).toMatchObject({ averagePrice: null, unrealizedPnlPct: null })
    expect(result.totals[0]).toMatchObject({
      cost: 0, marketValue: 0, realizedPnl: 25, unrealizedPnl: 0, unrealizedPnlPct: null,
    })
  })
})
