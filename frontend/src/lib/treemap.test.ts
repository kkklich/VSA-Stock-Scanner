import { describe, expect, it } from 'vitest'
import { CHART_THEME } from './chartTheme'
import { heatmapColor, squarify, type Rect } from './treemap'

describe('portfolio and market heatmap layout', () => {
  it.each([
    { x: 0, y: 0, w: 400, h: 200 },
    { x: 17, y: 23, w: 100, h: 500 },
    { x: 0, y: 0, w: 320, h: 320 },
  ])('preserves values, covers the container and never overlaps tiles in %j', rect => {
    const values = [50, 25, 15, 7, 3]
    const tiles = squarify(values, rect)
    expect(tiles).toHaveLength(values.length)
    tiles.forEach((tile, index) => {
      expect(tile.w * tile.h).toBeCloseTo(rect.w * rect.h * values[index] / 100, 6)
      expect(tile.x).toBeGreaterThanOrEqual(rect.x - 1e-8)
      expect(tile.y).toBeGreaterThanOrEqual(rect.y - 1e-8)
      expect(tile.x + tile.w).toBeLessThanOrEqual(rect.x + rect.w + 1e-8)
      expect(tile.y + tile.h).toBeLessThanOrEqual(rect.y + rect.h + 1e-8)
      for (const other of tiles.slice(index + 1)) {
        const overlapX = Math.max(0, Math.min(tile.x + tile.w, other.x + other.w) - Math.max(tile.x, other.x))
        const overlapY = Math.max(0, Math.min(tile.y + tile.h, other.y + other.h) - Math.max(tile.y, other.y))
        expect(overlapX * overlapY).toBeLessThan(1e-8)
      }
    })
  })

  it('assigns the full rectangle to a single holding', () => {
    const rect = { x: 10, y: 20, w: 600, h: 300 }
    expect(squarify([100], rect)).toEqual([rect])
  })

  it.each<[number[], Rect]>([
    [[], { x: 0, y: 0, w: 100, h: 100 }],
    [[0, 0], { x: 0, y: 0, w: 100, h: 100 }],
    [[2, 1], { x: 0, y: 0, w: 0, h: 100 }],
    [[2, 1], { x: 0, y: 0, w: 100, h: 0 }],
  ])('handles empty portfolios and containers without invalid coordinates', (values, rect) => {
    const tiles = squarify(values, rect)
    expect(tiles).toHaveLength(values.length)
    for (const tile of tiles) expect(tile).toEqual({ x: rect.x, y: rect.y, w: 0, h: 0 })
  })

  it.each(['light', 'dark'] as const)('clamps extreme gains and losses for the %s theme', theme => {
    const palette = CHART_THEME[theme]
    const rgb = (color: number[]) => `rgb(${color.join(', ')})`
    expect(heatmapColor(-10, palette)).toBe(rgb(palette.heatmapNegative))
    expect(heatmapColor(0, palette)).toBe(rgb(palette.heatmapNeutral))
    expect(heatmapColor(10, palette)).toBe(rgb(palette.heatmapPositive))
  })
})
