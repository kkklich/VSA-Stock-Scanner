import { describe, expect, it } from 'vitest'
import type { StockTrade } from '../api/portfoliosApi'
import type { Candle } from '../types'
import { stockTradeMarkers } from './stockTradeMarkers'

function trade(overrides: Partial<StockTrade> = {}): StockTrade {
  return {
    id: 'one', date: '2026-11-30', side: 'buy', quantity: '2', price: '50',
    fees: '0', currency: 'PLN', executedAt: null, remainingQuantity: 2,
    costBasis: 100, realizedCostBasis: null, realizedPnl: null, ...overrides,
  }
}
const candle = (time: string): Candle => ({ time, open: 50, high: 52, low: 49, close: 51, volume: 100 })
const label = (trades: StockTrade[]) => trades.map(({ id }) => id).join(',')

describe('chart trade markers', () => {
  it('groups same-side executions while preserving separate buy and sell markers', () => {
    expect(stockTradeMarkers([
      trade(), trade({ id: 'two' }), trade({ id: 'sale', side: 'sell' }),
    ], [candle('2026-11-30')], '1d', undefined, label)).toEqual([
      { date: '2026-11-30', side: 'buy', label: 'one,two' },
      { date: '2026-11-30', side: 'sell', label: 'sale' },
    ])
  })

  it('does not shift trades outside the chart onto the nearest visible daily candle', () => {
    expect(stockTradeMarkers([trade()], [candle('2026-12-01')], '1d', undefined, label)).toEqual([])
  })

  it('allows a daily trade on the still-forming candle', () => {
    expect(stockTradeMarkers([trade()], [], '1d', '2026-11-30', label)).toEqual([
      { date: '2026-11-30', side: 'buy', label: 'one' },
    ])
  })

  it('maps trades into the same ISO week across the year boundary', () => {
    expect(stockTradeMarkers([trade({ date: '2025-12-31' })], [candle('2026-01-02')], '1w', undefined, label))
      .toEqual([{ date: '2026-01-02', side: 'buy', label: 'one' }])
  })

  it('never draws a weekly marker beyond the last date represented by the candle', () => {
    expect(stockTradeMarkers([trade({ date: '2026-12-04' })], [candle('2026-12-02')], '1w', undefined, label))
      .toEqual([])
  })

  it.each(['30m', '1h', '4h'] as const)('does not guess intraday execution time for %s', interval => {
    expect(stockTradeMarkers([trade()], [candle('2026-11-30T09:00:00Z')], interval, undefined, label))
      .toEqual([])
  })

  it('assigns exact bar starts to the new bar and respects timestamp offsets', () => {
    const bars = [candle('2026-11-30T09:00:00Z'), candle('2026-11-30T09:30:00Z')]
    const trades = [
      trade({ executedAt: '2026-11-30T10:29:59+01:00' }),
      trade({ id: 'two', executedAt: '2026-11-30T10:30:00+01:00' }),
    ]
    expect(stockTradeMarkers(trades, bars, '30m', undefined, label)).toEqual([
      { date: bars[0].time, side: 'buy', label: 'one' },
      { date: bars[1].time, side: 'buy', label: 'two' },
    ])
  })

  it.each(['2026-11-30T08:59:59Z', '2026-11-30T09:30:00Z', 'invalid'])('omits executions without a matching intraday bar: %s', executedAt => {
      expect(stockTradeMarkers([trade({ executedAt })], [candle('2026-11-30T09:00:00Z')], '30m', undefined, label))
        .toEqual([])
  })

  it('does not place executions in an overnight gap', () => {
    const bars = [candle('2026-11-30T16:00:00Z'), candle('2026-12-01T09:00:00Z')]
    expect(stockTradeMarkers([trade({ executedAt: '2026-11-30T22:00:00Z' })], bars, '1h', undefined, label))
      .toEqual([])
  })
})
