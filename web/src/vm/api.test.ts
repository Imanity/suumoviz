import { afterEach, describe, expect, it, vi } from 'vitest'
import { DEFAULT_FILTERS, query, request } from './api'

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('VM filters', () => {
  it('combines category, layout, floor area and age without separate crawl queries', () => {
    const encoded = query(
      {
        ...DEFAULT_FILTERS,
        prefecture: 'kanagawa',
        category: 'rent',
        area_max: '80',
        age_max: '10',
        layout: '2LDK',
      },
      { date: '2026-12-09', level: 'town', selected: '14101000101' },
    )
    const params = new URLSearchParams(encoded)
    expect(params.get('category')).toBe('rent')
    expect(params.get('prefecture')).toBe('kanagawa')
    expect(params.get('area_max')).toBe('80')
    expect(params.get('layout')).toBe('2LDK')
    expect(params.get('level')).toBe('town')
    expect(params.has('area_min')).toBe(false)
    expect(params.has('city')).toBe(false)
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
