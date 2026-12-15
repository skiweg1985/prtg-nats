import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/api/client'

export interface Counter { account: string; session: string; to_hub: number; from_hub: number }
export interface Rate { tx: number; rx: number }
interface Sample { at: number; rows: Counter[] }
const interval = 3_000

export function messageRates(previous: Sample | undefined, current: Sample) {
  const rates = new Map<string, Rate>()
  if (!previous) return rates
  const seconds = (current.at - previous.at) / 1000
  if (seconds <= 0 || seconds > 9) return rates
  const before = new Map(previous.rows.map((r) => [r.session, r]))
  for (const row of current.rows) {
    const old = before.get(row.session)
    if (!old || old.account !== row.account || row.to_hub < old.to_hub || row.from_hub < old.from_hub) continue
    const rate = rates.get(row.account) ?? { tx: 0, rx: 0 }
    rate.tx += (row.to_hub - old.to_hub) / seconds
    rate.rx += (row.from_hub - old.from_hub) / seconds
    rates.set(row.account, rate)
  }
  return rates
}

export function useMessageRates(enabled: boolean) {
  const [previous] = useState<{ sample?: Sample }>(() => ({}))
  const query = useQuery({
    queryKey: ['probe-traffic'], enabled, refetchInterval: interval, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => {
      const rows = await api.get<Counter[]>('/probes/traffic')
      const sample = { at: performance.now(), rows }
      const rates = messageRates(previous.sample, sample)
      if (!signal.aborted) previous.sample = sample
      return rates
    },
  })
  return enabled && !query.isError ? query.data : undefined
}
