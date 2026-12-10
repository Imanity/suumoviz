import { parseAreas, type Areas } from '../geo'
import type { Values } from '../data'

export interface Filters {
  prefecture: string
  category: string
  city: string
  area_min: string
  area_max: string
  age_min: string
  age_max: string
  layout: string
}

export const DEFAULT_FILTERS: Filters = {
  prefecture: 'all',
  category: 'used_condo',
  city: '',
  area_min: '',
  area_max: '',
  age_min: '',
  age_max: '',
  layout: '',
}

export function query(filters: Filters, extras: Record<string, string> = {}): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries({ ...filters, ...extras })) {
    if (value !== '') params.set(key, value)
  }
  return params.toString()
}

export type MarketKey = 'buy' | 'rent'

export interface Coverage {
  records: number
  observed_date: string | null
  cycle_ready: boolean
  completed_days: number
  history_start: string | null
  last_run: { status: string; completed: number; planned: number } | null
}

export interface Region extends Coverage {
  key: string
  code: string
  name: string
  bounds: [number, number, number, number]
  markets: Record<MarketKey, Coverage>
}

export interface Market {
  dates: string[]
  latest_date: string | null
  cycle_days: number
  stock_days: number
}

export interface Meta {
  latest_date: string
  dates: string[]
  markets: Record<MarketKey, Market>
  prefectures: Region[]
  min_sample: number
  categories: { key: string; label: string; market: MarketKey }[]
  layouts: string[]
}

export interface Options {
  cities: { code: string; name: string; latitude: number; longitude: number }[]
}

export interface Changes {
  new: number
  price_down: number
  price_up: number
  relisted: number
  delisted: number
}

export interface Explore {
  date: string | null
  level: string
  rows: (Values & { code: string; name: string })[]
  summary: Values
  selected: Values | null
  changes: Partial<Changes>
  change_start: string | null
  note?: string
}

export interface History {
  points: (Values & { date: string })[]
  note?: string
}

export async function request<T>(path: string, signal?: AbortSignal): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    const response = await fetch(path, { signal })
    const data = await response.json()
    if (response.status === 503 && attempt < 3 && !signal?.aborted) {
      await new Promise<void>((resolve) => setTimeout(resolve, 500 * (attempt + 1)))
      signal?.throwIfAborted()
      continue
    }
    if (!response.ok)
      throw new Error(
        response.status === 503
          ? '查询繁忙，请稍后重试或缩小范围'
          : data.error || `读取失败（${response.status}）`,
      )
    return data as T
  }
}

export async function loadRegionalAreas(): Promise<Areas> {
  const parts = await Promise.all(
    ['tokyo', 'kanagawa', 'saitama', 'chiba'].map(async (pref) => {
      const response = await fetch(`/geo/${pref}.json`)
      if (!response.ok) throw new Error(`读取地区边界失败（${response.status}）`)
      return parseAreas(await response.json())
    }),
  )
  return {
    features: {
      city: { type: 'FeatureCollection', features: parts.flatMap((p) => p.features.city.features) },
      town: { type: 'FeatureCollection', features: parts.flatMap((p) => p.features.town.features) },
      chome: {
        type: 'FeatureCollection',
        features: parts.flatMap((p) => p.features.chome.features),
      },
    },
    info: new Map(parts.flatMap((p) => [...p.info])),
  }
}
