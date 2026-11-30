import { describe, expect, it } from 'vitest'
import { institutionalMarkers } from './institutionalMarkers'
import type { InstitutionalHolding } from '../api/institutionalApi'
import type { Candle } from '../types'

export function holding(extra: Partial<InstitutionalHolding> = {}): InstitutionalHolding {
  return {
    manager: 'Berkshire Hathaway', cik: '0001067983', accession: '0001193125-26-000001',
    reportDate: '2026-03-31', publicationDate: '2026-05-15', acceptedAt: '2026-05-15T20:05:00Z',
    sourceUrl: 'https://www.sec.gov/Archives/test-index.html', cusip: '037833100',
    shares: 120, value: 24000, previousShares: 100, changeShares: 20, changePercent: 20,
    status: 'increased', amendment: false, confidential: false, ...extra,
  }
}

const candles = (...dates: string[]): Candle[] => dates.map(time => ({
  time, open: 100, high: 110, low: 90, close: 105, volume: 1000,
}))

describe('13F disclosure markers', () => {
  it('moves an after-close Friday filing to Monday, never quarter-end or Friday', () => {
    const markers = institutionalMarkers([holding()], candles('2026-03-31', '2026-05-15', '2026-05-18'), false)
    expect(markers).toEqual([{ date: '2026-05-18', type: 'Watch', label: '13F · Berkshire Hathaway' }])
  })

  it('uses the publication session for before-close filings, including winter offset', () => {
    const markers = institutionalMarkers([holding({ acceptedAt: '2026-11-16T20:30:00Z' })],
      candles('2026-11-16', '2026-11-17'), false)
    expect(markers[0].date).toBe('2026-11-16') // 15:30 New York
  })

  it('groups same-bar disclosures and maps weekly bars to the disclosure week or later', () => {
    const markers = institutionalMarkers([holding(), holding({ manager: 'Pershing Square' })],
      candles('2026-05-15', '2026-05-22'), false)
    expect(markers).toEqual([{ date: '2026-05-22', type: 'Watch', label: '13F ×2' }])
  })

  it('includes first-week disclosures even when the weekly candle is dated Friday', () => {
    expect(institutionalMarkers([holding({ acceptedAt: '2026-05-11T19:00:00Z' })],
      candles('2026-05-15', '2026-05-22'), false, true)[0].date).toBe('2026-05-15')
  })

  it('includes unchanged holdings as disclosures without making a directional signal', () => {
    expect(institutionalMarkers([holding({ status: 'unchanged' })],
      candles('2026-05-18'), false)[0].type).toBe('Watch')
  })

  it('does not pin old or future disclosures to the visible range or use intraday bars', () => {
    expect(institutionalMarkers([holding()], candles('2026-05-19'), false)).toEqual([])
    expect(institutionalMarkers([holding()], candles('2026-05-15'), false)).toEqual([])
    expect(institutionalMarkers([holding()], candles('2026-05-18'), true)).toEqual([])
  })
})
