import type { InstitutionalHolding } from '../api/institutionalApi'
import type { Candle } from '../types'
import type { MethodOverlay } from '../components/StockChart'

const nyParts = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', hourCycle: 'h23',
})

/** Use the first available bar on/after disclosure, advancing after-close filings. */
export function institutionalMarkers(
  holdings: InstitutionalHolding[], candles: Candle[], intraday: boolean, weekly = false,
): MethodOverlay['signals'] {
  if (intraday || !candles.length) return []
  let firstDate = candles[0].time.slice(0, 10)
  if (weekly) {
    const first = new Date(firstDate)
    firstDate = new Date(first.getTime() - ((first.getUTCDay() + 6) % 7) * 86_400_000)
      .toISOString().slice(0, 10)
  }
  const byBar = new Map<string, InstitutionalHolding[]>()
  for (const holding of holdings) {
    const timestamp = new Date(holding.acceptedAt)
    if (!Number.isFinite(timestamp.getTime())) continue
    const parts = Object.fromEntries(nyParts.formatToParts(timestamp).map(p => [p.type, p.value]))
    let date = `${parts.year}-${parts.month}-${parts.day}`
    if (Number(parts.hour) >= 16) {
      date = new Date(Date.parse(date) + 86_400_000).toISOString().slice(0, 10)
    }
    const weekday = new Date(date).getUTCDay()
    if (weekday === 0 || weekday === 6) {
      date = new Date(Date.parse(date) + (weekday === 6 ? 2 : 1) * 86_400_000)
        .toISOString().slice(0, 10)
    }
    // Do not move disclosures from before the loaded window onto its first bar.
    if (date < firstDate) continue
    const bar = candles.find(candle => candle.time.slice(0, 10) >= date)
    if (!bar) continue
    const group = byBar.get(bar.time) ?? []
    group.push(holding)
    byBar.set(bar.time, group)
  }
  return [...byBar].sort(([a], [b]) => a.localeCompare(b)).map(([date, items]) => ({
    date, type: 'Watch' as const,
    // Neutral disclosure markers: quarterly changes are not buy/sell signals.
    label: items.length > 1 ? `13F ×${items.length}` : `13F · ${items[0].manager}`,
  }))
}
