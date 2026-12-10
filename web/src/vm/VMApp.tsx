import { useEffect, useMemo, useState } from 'react'
import { MapView, RAMP, type FocusRequest, type MapViewState } from '../components/MapView'
import { TrendChart } from '../components/TrendChart'
import { Icon } from '../components/Icon'
import {
  METRICS,
  RENT_METRICS,
  LEVEL_LABELS,
  colorStops,
  levelForZoom,
  metricValue,
  type DayTable,
  type Level,
  type LevelMode,
  type ScaleMode,
} from '../data'
import { displayName, type Areas } from '../geo'
import { formatCount, formatMetric } from '../format'
import {
  DEFAULT_FILTERS,
  loadRegionalAreas,
  query,
  request,
  type Explore,
  type Filters,
  type History,
  type MarketKey,
  type Meta,
  type Options,
} from './api'

const ALL_BOUNDS: [number, number, number, number] = [138.8, 35.05, 140.6, 36.25]
const CATEGORY_NAMES: Record<string, string> = {
  used_condo: '中古公寓',
  new_condo: '新建公寓',
  new_house: '新建独栋',
  used_house: '中古独栋',
  rent: '租房',
}
const LAYOUT_NAMES: Record<string, string> = { '5plus': '5 室及以上' }
const CHANGE_LABELS: Record<MarketKey, [string, string][]> = {
  buy: [
    ['new', '新收录'],
    ['price_down', '降价'],
    ['price_up', '涨价'],
    ['relisted', '重新上架'],
    ['delisted', '下架观察'],
  ],
  rent: [
    ['new', '新收录'],
    ['price_down', '降租'],
    ['price_up', '涨租'],
    ['relisted', '重新上架'],
    ['delisted', '下架观察'],
  ],
}

function useQuery<T>(path: string | null, refresh: number) {
  const [result, setResult] = useState<{ data: T | null; error: string; loading: boolean }>({
    data: null,
    error: '',
    loading: true,
  })
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    setResult((old) => ({ ...old, error: '', loading: true }))
    request<T>(path, controller.signal).then(
      (data) => setResult({ data, error: '', loading: false }),
      (error: Error) => {
        if (error.name !== 'AbortError')
          setResult({ data: null, error: error.message, loading: false })
      },
    )
    return () => controller.abort()
  }, [path, refresh])
  return result
}

export function VMApp() {
  const [boot, setBoot] = useState<{ meta: Meta; areas: Areas } | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    Promise.all([request<Meta>('/api/meta'), loadRegionalAreas()]).then(
      ([meta, areas]) => {
        if (active) setBoot({ meta, areas })
      },
      (e: Error) => {
        if (active) setError(e.message)
      },
    )
    return () => {
      active = false
    }
  }, [attempt])
  if (!boot)
    return (
      <main className="boot-state">
        <span className="brand-mark">
          <Icon name="home" size={25} />
        </span>
        <h1>SuumoViz</h1>
        <p>{error || '正在载入首都圈房价地图…'}</p>
        {error ? (
          <button
            className="primary-button"
            onClick={() => {
              setError('')
              setAttempt((v) => v + 1)
            }}
          >
            重新加载
          </button>
        ) : (
          <span className="loader" />
        )}
      </main>
    )
  return <Explorer initial={boot.meta} areas={boot.areas} />
}

function Explorer({ initial, areas }: { initial: Meta; areas: Areas }) {
  const [meta, setMeta] = useState(initial)
  const [draft, setDraft] = useState<Filters>({ ...DEFAULT_FILTERS })
  const [filters, setFilters] = useState<Filters>({ ...DEFAULT_FILTERS })
  const [day, setDay] = useState('') // '' = the latest snapshot of the selected market
  const [metricKey, setMetric] = useState('unit_mean')
  const [levelMode, setLevelMode] = useState<LevelMode>('auto')
  const [view, setView] = useState<MapViewState>({ zoom: 8, bounds: ALL_BOUNDS })
  const [selected, setSelected] = useState<string | null>(null)
  const [focus, setFocus] = useState<FocusRequest>({ bbox: ALL_BOUNDS, id: 1 })
  const [scale, setScale] = useState<ScaleMode>('linear')
  const [mobile, setMobile] = useState('map')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const t = setTimeout(() => setFilters(draft), 450)
    return () => clearTimeout(t)
  }, [draft])
  const level: Level = levelMode === 'auto' ? levelForZoom(view.zoom) : levelMode
  const visibleFeatures = useMemo<Areas['features']>(() => {
    const features = {} as Areas['features']
    for (const lv of ['city', 'town', 'chome'] as Level[]) {
      const [w, south, east, north] = view.bounds
      features[lv] = {
        type: 'FeatureCollection',
        features:
          lv !== level
            ? []
            : areas.features[lv].features.filter((feature) => {
                if (lv === 'city') return true
                const box = areas.info.get(feature.properties.id)?.bbox
                return !!box && box[0] <= east && box[2] >= w && box[1] <= north && box[3] >= south
              }),
      }
    }
    return features
  }, [areas, level, view.bounds])
  const marketOf = (category: string): MarketKey =>
    meta.categories.find((c) => c.key === category)?.market ?? 'buy'
  const market = marketOf(filters.category)
  const draftMarket = marketOf(draft.category)
  const cycle = meta.markets[draftMarket].cycle_days
  const metrics = draftMarket === 'rent' ? RENT_METRICS : METRICS
  const metric = metrics.find((m) => m.key === metricKey) ?? metrics[0]
  const dates = meta.markets[market].dates
  const url = query(filters, {
    ...(day ? { date: day } : {}),
    level,
    ...(selected ? { selected } : {}),
  })
  const current = useQuery<Explore>(`/api/explore?${url}`, refresh)
  const shownDay = current.data?.date ?? day ?? dates.at(-1) ?? ''
  const history = useQuery<History>(
    `/api/history?${query(filters, selected ? { selected } : {})}`,
    refresh,
  )
  const options = useQuery<Options>(
    `/api/options?${new URLSearchParams({ prefecture: filters.prefecture })}`,
    refresh,
  )
  const table = useMemo<DayTable>(
    () => new Map((current.data?.rows ?? []).map((r) => [r.code, r])),
    [current.data],
  )
  const stops = useMemo(
    () =>
      colorStops(
        [...table.values()].flatMap((r) => {
          const v = metricValue(r, metric.key)
          return v === null ? [] : [v]
        }),
        RAMP.length,
        scale,
      ),
    [table, metric.key, scale],
  )
  const ranked = useMemo(
    () =>
      [...(current.data?.rows ?? [])]
        .sort((a, b) => (metricValue(b, metric.key) ?? -1) - (metricValue(a, metric.key) ?? -1))
        .slice(0, 12),
    [current.data, metric.key],
  )
  const summary = selected ? current.data?.selected : current.data?.summary
  const selectedName = selected
    ? displayName(selected, areas.info)
    : draft.city
      ? (areas.info.get(draft.city)?.name ?? '所选城市')
      : (meta.prefectures.find((p) => p.key === draft.prefecture)?.name ?? '首都圈 · 1都3县')
  const points = history.data?.points ?? []
  const update = (key: keyof Filters, value: string) => {
    setDraft((old) => ({ ...old, [key]: value, ...(key === 'prefecture' ? { city: '' } : {}) }))
    if (['prefecture', 'category', 'city'].includes(key)) setSelected(null)
    // Snapshot dates of the for-sale and rental markets differ.
    if (key === 'category' && marketOf(value) !== draftMarket) setDay('')
    if (key === 'prefecture') {
      const bbox = meta.prefectures.find((p) => p.key === value)?.bounds ?? ALL_BOUNDS
      setFocus((old) => ({ bbox, id: old.id + 1 }))
    }
    if (key === 'city' && value && areas.info.has(value))
      setFocus((old) => ({ bbox: areas.info.get(value)!.bbox, id: old.id + 1 }))
  }
  const range = (label: string, prefix: 'area' | 'age', unit: string) => (
    <fieldset className="vm-range">
      <legend>
        {label} <span>{unit}</span>
      </legend>
      <div>
        <input
          aria-label={`${label}最小值`}
          type="number"
          min="0"
          placeholder="最低"
          value={draft[`${prefix}_min`]}
          onChange={(e) => update(`${prefix}_min`, e.target.value)}
        />
        <span>至</span>
        <input
          aria-label={`${label}最大值`}
          type="number"
          min="0"
          placeholder="最高"
          value={draft[`${prefix}_max`]}
          onChange={(e) => update(`${prefix}_max`, e.target.value)}
        />
      </div>
    </fieldset>
  )
  const reset = () => {
    setDraft({ ...DEFAULT_FILTERS })
    setDay('')
    setSelected(null)
    setFocus((f) => ({ bbox: ALL_BOUNDS, id: f.id + 1 }))
  }
  const refreshData = async () => {
    try {
      const next = await request<Meta>('/api/meta')
      setMeta(next)
      setRefresh((v) => v + 1)
    } catch {
      setRefresh((v) => v + 1)
    }
  }
  return (
    <div className="app vm-app">
      <header className="topbar">
        <div className="brand-lockup">
          <span className="brand-mark">
            <Icon name="home" size={24} />
          </span>
          <div>
            <h1 className="brand">
              Suumo<span>Viz</span>
            </h1>
            <span className="brand-caption">首都圈 · 房价与租金地图</span>
          </div>
        </div>
        <span className="vm-region-tag">东京 / 神奈川 / 埼玉 / 千叶</span>
        <span className="spacer" />
        <span className="vm-updated">
          数据截至 {meta.markets[draftMarket].latest_date ?? meta.latest_date}
        </span>
        <button className="vm-refresh" onClick={refreshData} aria-label="刷新数据">
          刷新
        </button>
      </header>
      <nav className="vm-mobile-nav" aria-label="页面面板">
        {[
          ['filters', '条件筛选'],
          ['map', '房价地图'],
          ['details', '区域分析'],
        ].map(([key, label]) => (
          <button
            key={key}
            className={mobile === key ? 'selected' : ''}
            onClick={() => setMobile(key)}
          >
            {label}
          </button>
        ))}
      </nav>
      <div className={`vm-body vm-show-${mobile}`}>
        <aside className="vm-filters" aria-label="条件筛选">
          <div className="vm-section-title">
            <h2>条件筛选</h2>
            <button className="text-button" onClick={reset}>
              重置条件
            </button>
          </div>
          <label className="vm-field">
            地区
            <select value={draft.prefecture} onChange={(e) => update('prefecture', e.target.value)}>
              <option value="all">全部 · 1都3县</option>
              {meta.prefectures.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <label className="vm-field">
            房屋类别
            <select value={draft.category} onChange={(e) => update('category', e.target.value)}>
              {Object.entries(CATEGORY_NAMES).map(([key, label]) => (
                <option value={key} key={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="vm-field">
            区市町村
            <select value={draft.city} onChange={(e) => update('city', e.target.value)}>
              <option value="">全部区市町村</option>
              {options.data?.cities.map((c) => (
                <option value={c.code} key={c.code}>
                  {c.name}
                </option>
              ))}
            </select>
          </label>
          <label className="vm-field">
            户型
            <select value={draft.layout} onChange={(e) => update('layout', e.target.value)}>
              <option value="">不限户型</option>
              {meta.layouts.map((l) => (
                <option key={l} value={l}>
                  {LAYOUT_NAMES[l] ?? l}
                </option>
              ))}
            </select>
          </label>
          {range(draftMarket === 'rent' ? '专有面积' : '建筑 / 专有面积', 'area', 'm²')}
          {range('房龄', 'age', '年')}
          <p className="vm-note">
            面积按挂牌下限筛选，户型含多个选项的房源匹配其中任一项。启用某个条件后，缺少相应字段的房源不计入。
          </p>
          <p className="vm-note">
            {draftMarket === 'rent'
              ? '租金为月租金加管理费、共益费。租房列表每 14 天轮转采集一遍。'
              : '价格为挂牌价下限。买房列表每 7 天轮转采集一遍。'}
            只采集列表页。
          </p>
        </aside>
        <main className="vm-map-column">
          <div className="vm-map-toolbar">
            <label>
              观察日期
              <select value={shownDay} onChange={(e) => setDay(e.target.value)}>
                {dates.length ? (
                  dates.map((d) => <option key={d}>{d}</option>)
                ) : (
                  <option value="">尚无数据</option>
                )}
              </select>
            </label>
            <label>
              显示指标
              <select value={metricKey} onChange={(e) => setMetric(e.target.value)}>
                {metrics.map((m) => (
                  <option value={m.key} key={m.key}>
                    {m.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              区域层级
              <select value={levelMode} onChange={(e) => setLevelMode(e.target.value as LevelMode)}>
                <option value="auto">随缩放切换</option>
                {Object.entries(LEVEL_LABELS).map(([k, name]) => (
                  <option value={k} key={k}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="vm-map-stage">
            <MapView
              visibleFeatures={visibleFeatures}
              legendNote="色阶按当前日期和筛选结果计算"
              areas={areas}
              level={level}
              table={table}
              metric={metric}
              stops={stops}
              scale={scale}
              onScale={setScale}
              minSample={meta.min_sample}
              selected={selected}
              focus={focus}
              onSelect={setSelected}
              onView={setView}
            />
            {current.loading ? (
              <div className="vm-map-status" role="status">
                正在计算筛选结果…
              </div>
            ) : (
              current.data?.note && (
                <div className="vm-map-status" role="status">
                  {current.data.note}
                </div>
              )
            )}
            {current.error && (
              <div className="vm-map-error" role="alert">
                {current.error}
                <button onClick={() => setRefresh((v) => v + 1)}>重试</button>
              </div>
            )}
          </div>
          <div className="vm-coverage">
            <span>
              {draftMarket === 'rent' ? '租房' : '买房'} {cycle} 天轮转 · 每周快照 · 非实时行情
            </span>
            <div>
              {meta.prefectures.map((p) => {
                const c = p.markets[draftMarket]
                return (
                  <span key={p.key} title={`最近观测：${c.observed_date ?? '尚未采集'}`}>
                    {p.name}{' '}
                    <b>
                      {c.cycle_ready
                        ? '已覆盖一轮'
                        : `${Math.min(c.completed_days, cycle)}/${cycle} 天`}
                    </b>
                  </span>
                )
              })}
            </div>
            {meta.prefectures.some((p) => !p.markets[draftMarket].cycle_ready) && (
              <p>部分地区正在完成首轮采集，当前展示已采集样本；完整覆盖需要约 {cycle} 天。</p>
            )}
          </div>
        </main>
        <aside className="vm-insights" aria-label="区域分析">
          <div className="vm-section-title">
            <h2>{selectedName}</h2>
            {selected && (
              <button className="text-button" onClick={() => setSelected(null)}>
                取消选择
              </button>
            )}
          </div>
          <p className="vm-subtitle">
            {CATEGORY_NAMES[draft.category] ?? draft.category} · {shownDay || '尚无数据'}
          </p>
          <div className="vm-hero">
            <span>{metric.short}</span>
            <strong>
              {summary ? formatMetric(metric, metricValue(summary, metric.key)) : '—'}
            </strong>
            <p>
              {summary
                ? `${formatCount(summary.count)} ${market === 'rent' ? '间符合条件的在租房间' : '条符合条件的在售记录'}`
                : '正在读取区域数据…'}
            </p>
          </div>
          <dl className="vm-stat-grid">
            {metrics
              .filter((m) => m.key !== metric.key)
              .map((m) => (
                <div key={m.key}>
                  <dt>{m.short}</dt>
                  <dd>{summary ? formatMetric(m, metricValue(summary, m.key)) : '—'}</dd>
                </div>
              ))}
          </dl>
          <p className="vm-note">
            价格指标至少需要 {meta.min_sample} 个有效样本。
            {market === 'rent'
              ? 'SUUMO 已合并同一房间的多条广告。'
              : '不同广告可能对应同一套住房。'}
          </p>
          <section className="vm-changes">
            <h3>近 7 天变化</h3>
            <p>
              {current.data?.change_start ?? '—'} 至 {shownDay || '—'}
            </p>
            <dl>
              {CHANGE_LABELS[market].map(([key, label]) => (
                <div key={key}>
                  <dt>{label}</dt>
                  <dd>
                    {formatCount(
                      current.data?.changes[key as keyof typeof current.data.changes] ?? 0,
                    )}
                  </dd>
                </div>
              ))}
            </dl>
            <p className="vm-note">
              按房源计，统计快照日前 7
              天内首次发现的变化。首轮新收录包含原已挂牌的房源；连续两轮未出现才确认下架。
            </p>
          </section>
          {history.loading ? (
            <p className="vm-note">正在计算同条件历史走势…</p>
          ) : history.error ? (
            <p className="error" role="alert">
              历史走势：{history.error}
            </p>
          ) : history.data?.note ? (
            <section className="vm-changes">
              <h3>历史走势</h3>
              <p className="vm-note" role="status">
                {history.data.note}
              </p>
            </section>
          ) : (
            <TrendChart
              title={`${metric.short}走势`}
              metric={metric}
              points={points.map((p) => ({
                date: p.date,
                value: metricValue(p, metric.key),
                sample: p[metric.sample],
              }))}
              current={Math.max(
                0,
                points.findIndex((p) => p.date === shownDay),
              )}
              onPick={(i) => setDay(points[i].date)}
            />
          )}
          <section className="vm-ranking">
            <h3>
              {LEVEL_LABELS[level]}排行 <span>按{metric.short}</span>
            </h3>
            {ranked.length ? (
              <ol>
                {ranked.map((r, i) => (
                  <li key={r.code}>
                    <button
                      onClick={() => {
                        setSelected(r.code)
                        const area = areas.info.get(r.code)
                        if (area) setFocus((f) => ({ bbox: area.bbox, id: f.id + 1 }))
                      }}
                    >
                      <span className="vm-rank-number">{i + 1}</span>
                      <span>{displayName(r.code, areas.info)}</span>
                      <b>{formatMetric(metric, metricValue(r, metric.key))}</b>
                    </button>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="vm-note">没有符合当前条件的区域。请放宽筛选条件。</p>
            )}
          </section>
          <footer className="vm-source">
            房源：SUUMO 列表页 · 地图：国土地理院
            <br />
            地址：国土交通省位置参照情報
            <br />
            边界：e-Stat 国勢調査 2020
            <br />
            走势为每周快照；2026-12-11 以前的买房走势由旧版逐条记录换算。
          </footer>
        </aside>
      </div>
    </div>
  )
}
