import { apiFetch } from './client'

export interface InstitutionalHolding {
  manager: string
  cik: string
  accession: string
  reportDate: string
  publicationDate: string
  acceptedAt: string
  sourceUrl: string
  cusip: string
  shares: number | null
  value: number | null
  previousShares: number | null
  changeShares: number | null
  changePercent: number | null
  status: 'reported' | 'newly_reported' | 'not_reported' | 'unchanged' | 'increased' | 'reduced'
  amendment: boolean
  confidential: boolean
}

export interface InstitutionalResponse {
  ticker: string
  supported: boolean
  enabled: boolean
  refreshing: boolean
  managers: { cik: string; name: string; updatedAt: string | null; warnings: string[] }[]
  holdings: InstitutionalHolding[]
}

export function fetchInstitutionalHoldings(ticker: string, signal?: AbortSignal) {
  return apiFetch<InstitutionalResponse>(
    `/api/stocks/${encodeURIComponent(ticker)}/institutional-holdings`, { signal },
  )
}
