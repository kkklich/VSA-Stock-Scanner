import { useCallback, useEffect, useState } from 'react'
import { fetchInstitutionalHoldings, type InstitutionalResponse } from '../api/institutionalApi'
import { marketOfTicker } from '../lib/markets'

export function useInstitutionalHoldings(ticker: string) {
  const [data, setData] = useState<InstitutionalResponse | null>(null)
  const [failed, setFailed] = useState(false)
  const [loading, setLoading] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const retry = useCallback(() => setAttempt(n => n + 1), [])
  const supported = marketOfTicker(ticker) === 'us' && ticker.toLowerCase() !== 'btc-usd.us'

  useEffect(() => {
    setData(null)
    setFailed(false)
    setLoading(supported)
    if (!supported) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    async function load() {
      try {
        const result = await fetchInstitutionalHoldings(ticker, controller.signal)
        if (controller.signal.aborted) return
        setData(result)
        setLoading(result.refreshing)
        setFailed(false)
        if (result.refreshing) timer = setTimeout(() => { void load() }, 3_000)
      } catch {
        if (!controller.signal.aborted) {
          setFailed(true)
          setLoading(false)
        }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [ticker, supported, attempt])

  return {
    data: supported && data?.ticker.toLowerCase() === ticker.toLowerCase() ? data : null,
    loading: supported && loading, failed: supported && failed, retry, supported,
  }
}
