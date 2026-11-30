// Fetch the trading-method catalogue (GET /api/stocks/methods) once, for the
// dashboard's method selector. Share reads between cards and page visits;
// the catalogue is public and changes only when the server is updated.

import { useEffect, useState } from 'react'
import { fetchMethods, type ApiTradingMethod } from '../api/stocksApi'
import { isMethodActive } from '../lib/methodStatus'

export interface UseMethodsResult {
  methods: ApiTradingMethod[]
  loading: boolean
  error: string | null
}

const CACHE_MS = 5 * 60_000
let catalogue: { methods: ApiTradingMethod[]; expiresAt: number } | null = null
let pending: Promise<ApiTradingMethod[]> | null = null

function cachedMethods(): ApiTradingMethod[] | null {
  return catalogue && Date.now() < catalogue.expiresAt ? catalogue.methods : null
}

function loadMethods(): Promise<ApiTradingMethod[]> {
  const cached = cachedMethods()
  if (cached) return Promise.resolve(cached)
  if (!pending) {
    pending = fetchMethods()
      .then(rows => {
        // Also protect against an older server/catalogue during deployment.
        const methods = rows.filter(method => isMethodActive(method.id))
        catalogue = { methods, expiresAt: Date.now() + CACHE_MS }
        return methods
      })
      .finally(() => { pending = null })
  }
  return pending
}

export function useMethods(): UseMethodsResult {
  const [methods, setMethods] = useState<ApiTradingMethod[]>(() => cachedMethods() ?? [])
  const [loading, setLoading] = useState(() => cachedMethods() === null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    loadMethods()
      .then((m) => {
        if (!cancelled) {
          setMethods(m)
          setLoading(false)
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Unknown error')
          setLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [])

  return { methods, loading, error }
}
