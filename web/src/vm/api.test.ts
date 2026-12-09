import { afterEach, describe, expect, it, vi } from 'vitest'
import { DEFAULT_FILTERS, query, request } from './api'

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('VM filters', () => {
  it('encodes station names and combines dimensions without separate crawl queries', () => {
    const encoded = query(
      {
        ...DEFAULT_FILTERS,
        prefecture: 'kanagawa',
        price_min: '3000',
        area_max: '80',
        layout: '2LDK',
        station: '横浜 & 新横浜',
      },
      { date: '2026-12-09', level: 'town' },
    )
    const params = new URLSearchParams(encoded)
    expect(params.get('station')).toBe('横浜 & 新横浜')
    expect(params.get('prefecture')).toBe('kanagawa')
    expect(params.get('price_min')).toBe('3000')
    expect(params.get('level')).toBe('town')
    expect(params.has('walk_max')).toBe(false)
  })

  it('retries temporary server load and returns the successful response', async () => {
    vi.useFakeTimers()
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response('{"error":"busy"}', { status: 503 }))
      .mockResolvedValueOnce(new Response('{"count":12}', { status: 200 }))
    const pending = request<{ count: number }>('/api/explore')
    await vi.advanceTimersByTimeAsync(501)
    await expect(pending).resolves.toEqual({ count: 12 })
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('does not retry invalid filter input', async () => {
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response('{"error":"invalid filter"}', { status: 400 }))
    await expect(request('/api/explore')).rejects.toThrow('invalid filter')
    expect(fetch).toHaveBeenCalledTimes(1)
  })
})
