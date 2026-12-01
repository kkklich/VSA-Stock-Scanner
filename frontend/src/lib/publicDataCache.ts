// Only public market data belongs here. Account/portfolio responses must never
// enter this cache. Pending reads are shared as well as successful results.
const MAX_ENTRIES = 128
const TTL_MS = 5 * 60_000
const entries = new Map<string, { expiresAt: number; value: Promise<unknown> }>()

export function readPublicData<T>(key: string, load: () => Promise<T>): Promise<T> {
  const cached = entries.get(key)
  if (cached && Date.now() < cached.expiresAt) {
    entries.delete(key)
    entries.set(key, cached)
    return cached.value as Promise<T>
  }
  const entry = { expiresAt: Infinity, value: Promise.resolve().then(load) }
  entries.delete(key)
  entries.set(key, entry)
  while (entries.size > MAX_ENTRIES) entries.delete(entries.keys().next().value!)
  entry.value.then(
    () => { entry.expiresAt = Date.now() + TTL_MS },
    () => { if (entries.get(key) === entry) entries.delete(key) },
  )
  return entry.value
}

export function clearPublicDataCache(): void {
  // Old requests may finish for their existing callers, but cannot repopulate
  // this map or replace a newer read after a market refresh.
  entries.clear()
}
