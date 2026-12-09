import { parseAreas, type Areas } from '../geo'
import type { Values } from '../data'

export interface Filters {
  prefecture: string
  category: string
  city: string
  price_min: string
  price_max: string
  area_min: string
  area_max: string
  land_min: string
  land_max: string
  age_min: string
  age_max: string
  walk_max: string
  layout: string
  line: string
  station: string
  change: string
}

export const DEFAULT_FILTERS: Filters = {
  prefecture: 'all',
  category: 'used_condo',
  city: '',
  price_min: '',
  price_max: '',
  area_min: '',
  area_max: '',
  land_min: '',
  land_max: '',
  age_min: '',
  age_max: '',
  walk_max: '',
  layout: '',
  line: '',
  station: '',
  change: '',
}

export function query(filters: Filters, extras: Record<string, string> = {}): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries({ ...filters, ...extras })) {
    if (value !== '') params.set(key, value)
  }
  return params.toString()
}

export interface Region {
  key: string
  code: string
  name: string
  bounds: [number, number, number, number]
  records: number
  observed_date: string | null
  cycle_ready: boolean
  completed_days: number
  last_run: { status: string; completed: number; planned: number } | null
}

export interface Meta {
  latest_date: string
  dates: string[]
  prefectures: Region[]
  min_sample: number
  tokyo_synced_at: string | null
}

export interface Options {
  cities: { code: string; name: string; latitude: number; longitude: number }[]
  stations: string[]
  lines: string[]
}

export interface Explore {
  date: string
  level: string
  rows: (Values & { code: string; name: string })[]
  summary: Values
  selected: Values | null
  changes: Record<string, number>
  change_start: string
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
