import { useEffect, useMemo, useRef, useState } from 'react'
import { AreaPanel } from './components/AreaPanel'
import { Icon } from './components/Icon'
import { FilterPanel } from './components/FilterPanel'
import { Timeline } from './components/Timeline'
import { type FocusRequest, MapView, type MapViewState, RAMP } from './components/MapView'
import { RankList } from './components/RankList'
import {
  CATEGORY_NAMES,
  type LevelMode,
  AGE_OPTIONS,
  WALK_OPTIONS,
  type AgeKey,
  type WalkKey,
  filterKey,
  type CategoryKey,
  type DayTable,
  type History,
  type Index,
  type Level,
  LEVEL_LABELS,
  levelForZoom,
  loadDay,
  loadHistory,
  loadIndex,
  type MetricKey,
  METRICS,
  parentOf,
  colorStops,
  ranked,
  type ScaleMode,
} from './data'
import { type Areas, loadAreas } from './geo'

const BASE = import.meta.env.BASE_URL
const TOKYO_BOUNDS = [139.1, 35.5, 139.92, 35.83] as const
type Phase =
  | { kind: 'loading' }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; index: Index; areas: Areas }
const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function App() {
  const [phase, setPhase] = useState<Phase>({ kind: 'loading' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setPhase({ kind: 'loading' })
    Promise.all([loadIndex(BASE), loadAreas(BASE)])
      .then(([index, areas]) => live && setPhase({ kind: 'ready', index, areas }))
      .catch((e: unknown) => live && setPhase({ kind: 'error', message: message(e) }))
    return () => {
      live = false
    }
  }, [attempt])
  if (phase.kind === 'loading')
    return (
      <div className="boot-state" role="status">
        <span className="brand-mark">
          <Icon name="home" size={26} />
        </span>
        <h1>SuumoViz</h1>
        <p className="muted">正在载入东京的房价地图…</p>
        <span className="loader" />
      </div>
    )
  if (phase.kind === 'error')
    return (
      <div className="boot-state">
        <h1>暂时无法加载地图</h1>
        <p className="error" role="alert">
          {phase.message}
        </p>
        <button className="primary-button" onClick={() => setAttempt((n) => n + 1)}>
          重新加载
        </button>
      </div>
    )
  return <Explorer index={phase.index} areas={phase.areas} />
}

// One request per file per page view; failures can be retried explicitly.
const cache = new Map<string, Promise<unknown>>()
interface Loaded<T> {
  key: string | null
  data: T | null
  error: string | null
}
function useCached<T>(key: string | null, load: () => Promise<T>): Loaded<T> {
  const [state, setState] = useState<Loaded<T>>({ key: null, data: null, error: null })
  useEffect(() => {
    if (key === null) return
    let live = true
    let promise = cache.get(key) as Promise<T> | undefined
    if (!promise) {
      promise = load()
      cache.set(key, promise)
      promise.catch(() => cache.delete(key))
    }
    promise.then(
      (data) => live && setState({ key, data, error: null }),
      (e: unknown) => live && setState({ key, data: null, error: message(e) }),
    )
    return () => {
      live = false
    }
    // The loader is derived entirely from the cache key.
  }, [key])
  return state.key === key ? state : { key, data: null, error: null }
}

type MobilePanel = 'filters' | 'map' | 'details'

function Explorer({ index, areas }: { index: Index; areas: Areas }) {
  const [categoryKey, setCategory] = useState<CategoryKey>(index.categories[0]?.key ?? 'used_condo')
  const [age, setAge] = useState<AgeKey>('any')
  const [walk, setWalk] = useState<WalkKey>('any')
  const [metricKey, setMetric] = useState<MetricKey>('unit_mean')
  const [levelMode, setLevelMode] = useState<LevelMode>('auto')
  const [dateIndex, setDateIndex] = useState(index.dates.length - 1)
  const [selected, setSelected] = useState<string | null>(null)
  const [view, setView] = useState<MapViewState | null>(null)
  const [focus, setFocus] = useState<FocusRequest | null>(null)
  const [scale, setScale] = useState<ScaleMode>('quantile')
  const [mobilePanel, setMobilePanel] = useState<MobilePanel>('map')
  const [retry, setRetry] = useState(0)
  const resultContent = useRef<HTMLDivElement>(null)
  useEffect(() => {
    resultContent.current?.scrollTo({ top: 0 })
  }, [selected])
  const profile = filterKey(age, walk)
  const category = index.categories.find((c) => c.key === categoryKey) ?? index.categories[0]
  const metric = METRICS.find((m) => m.key === metricKey) ?? METRICS[0]
  const level: Level = levelMode === 'auto' ? levelForZoom(view?.zoom ?? 9) : levelMode
  const date = index.dates[dateIndex]
  const latestDate = index.dates[index.dates.length - 1]
  const scope = `${category.key}/${profile ?? 'all'}/${retry}`
  const day = useCached<DayTable>(`day/${date}/${scope}`, () =>
    loadDay(BASE, date, category.key, undefined, profile),
  )
  const latest = useCached<DayTable>(`day/${latestDate}/${scope}`, () =>
    loadDay(BASE, latestDate, category.key, undefined, profile),
  )
  const history = useCached<History>(
    selected ? `history/${scope}/${parentOf(selected)}` : null,
    () => loadHistory(BASE, category.key, selected ?? '', undefined, profile),
  )
  const busy = day.data === null && !day.error
  const tokyoSeries = profile
    ? (category.filtered[profile] ?? index.dates.map(() => null))
    : category.tokyo
  const tokyoValues = tokyoSeries[dateIndex] ?? null
  const stops = useMemo(
    () =>
      latest.data
        ? colorStops(
            ranked(latest.data, level, metric.key).flatMap((r) =>
              r.value === null ? [] : [r.value],
            ),
            RAMP.length,
            scale,
          )
        : [],
    [latest.data, level, metric.key, scale],
  )
  const rows = useMemo(() => {
    if (!day.data) return []
    return ranked(day.data, level, metric.key, (code) => {
      const box = areas.info.get(code)?.bbox
      const bounds = view?.bounds
      if (!box || !bounds) return true
      return (
        box[0] <= bounds[2] && box[2] >= bounds[0] && box[1] <= bounds[3] && box[3] >= bounds[1]
      )
    })
  }, [day.data, level, metric.key, view, areas])
  const cities = useMemo(
    () =>
      [...areas.info.values()]
        .filter((a) => a.level === 'city')
        .sort((a, b) => a.code.localeCompare(b.code)),
    [areas],
  )
  const select = (code: string | null, move: boolean) => {
    setSelected(code)
    const box = code ? areas.info.get(code)?.bbox : TOKYO_BOUNDS
    if (move && box) setFocus({ bbox: [...box], id: performance.now() })
    if (code && window.matchMedia('(max-width: 960px)').matches) setMobilePanel('details')
  }
  const reset = () => {
    setAge('any')
    setWalk('any')
    setCategory(index.categories[0]?.key ?? 'used_condo')
  }
  const activeCount = Number(age !== 'any') + Number(walk !== 'any')
  const values = selected ? (day.data?.get(selected) ?? null) : tokyoValues
  const series = selected
    ? history.data
      ? (history.data.get(selected) ?? index.dates.map(() => null))
      : null
    : tokyoSeries
  const conditionLabel = [
    age !== 'any' ? `筑 ${AGE_OPTIONS.find((o) => o.key === age)?.label}` : '',
    walk !== 'any' ? `步行 ${WALK_OPTIONS.find((o) => o.key === walk)?.label}` : '',
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <div className="app" data-mobile-panel={mobilePanel}>
      <header className="topbar">
        <div className="brand-lockup">
          <span className="brand-mark">
            <Icon name="home" size={22} />
          </span>
          <div>
            <h1 className="brand">
              Suumo<span>Viz</span>
            </h1>
            <span className="brand-caption">东京住宅观察</span>
          </div>
        </div>
        <span className="spacer" />
        <span className="city-badge">
          <Icon name="pin" size={14} /> 東京都
        </span>
        <span className="update-status">
          <i />
          数据截至 {index.latestDate}
        </span>
      </header>
      <nav className="mobile-nav" aria-label="切换面板">
        {(
          [
            ['filters', 'filters', '筛选条件'],
            ['map', 'pin', '房价地图'],
            ['details', 'chart', '区域分析'],
          ] as const
        ).map(([panel, icon, label]) => (
          <button
            key={panel}
            aria-pressed={mobilePanel === panel}
            className={mobilePanel === panel ? 'selected' : ''}
            onClick={() => setMobilePanel(panel)}
          >
            <Icon name={icon} size={16} />
            {label}
            {panel === 'filters' && activeCount > 0 && (
              <span className="count-badge">{activeCount}</span>
            )}
          </button>
        ))}
      </nav>
      <div className="body">
        <FilterPanel
          index={index}
          categoryKey={category.key}
          age={age}
          walk={walk}
          metricKey={metricKey}
          levelMode={levelMode}
          level={level}
          selected={selected}
          cities={cities}
          total={tokyoValues?.count ?? 0}
          onCategoryChange={setCategory}
          onAgeChange={setAge}
          onWalkChange={setWalk}
          onMetricChange={setMetric}
          onLevelChange={setLevelMode}
          onSelect={(code) => select(code, true)}
          onReset={reset}
          onShowMap={() => setMobilePanel('map')}
        />
        <main className="map-wrap" aria-label="地图探索">
          <MapView
            areas={areas}
            level={level}
            table={day.data}
            metric={metric}
            stops={stops}
            scale={scale}
            onScale={setScale}
            minSample={index.minSample}
            selected={selected}
            focus={focus}
            onSelect={(code) => select(code, false)}
            onView={setView}
          />
          <div className="map-heading">
            <div>
              <span className="eyebrow">TOKYO PROPERTY EXPLORER</span>
              <h2>
                东京房价地图<span>{LEVEL_LABELS[level]}</span>
              </h2>
            </div>
            <p>
              {CATEGORY_NAMES[category.key]}
              <span className="dot-sep">·</span>
              {metric.short}
            </p>
            {conditionLabel && (
              <div className="active-filters">
                {age !== 'any' && (
                  <button onClick={() => setAge('any')} aria-label="移除筑年数筛选">
                    筑 {AGE_OPTIONS.find((o) => o.key === age)?.label}
                    <Icon name="close" size={12} />
                  </button>
                )}
                {walk !== 'any' && (
                  <button onClick={() => setWalk('any')} aria-label="移除步行时间筛选">
                    步行 {WALK_OPTIONS.find((o) => o.key === walk)?.label}
                    <Icon name="close" size={12} />
                  </button>
                )}
              </div>
            )}
          </div>
          <button className="map-reset" onClick={() => select(null, true)} title="回到全东京">
            <Icon name="pin" size={15} />
            全东京
          </button>
          {(busy || day.error || latest.error) && (
            <div
              className={`map-status ${day.error || latest.error ? 'is-error' : ''}`}
              role="status"
            >
              {day.error || latest.error ? (
                <>
                  {day.error || latest.error}
                  <button className="text-button" onClick={() => setRetry((n) => n + 1)}>
                    重试
                  </button>
                </>
              ) : (
                <>
                  <span className="loader" />
                  正在更新筛选结果…
                </>
              )}
            </div>
          )}
          <Timeline
            dates={index.dates}
            current={dateIndex}
            complete={index.complete}
            onPick={setDateIndex}
          />
        </main>
        <aside className="result-side" aria-label="区域可视化结果">
          <div className="sidebar-heading">
            <h2>
              <Icon name="chart" />
              区域洞察
            </h2>
            <span className="live-label">
              <i />
              {selected ? '已选区域' : '全东京'}
            </span>
          </div>
          <div ref={resultContent} className="result-content">
            <AreaPanel
              code={selected}
              info={areas.info}
              categoryLabel={CATEGORY_NAMES[category.key]}
              conditionLabel={conditionLabel}
              metric={metric}
              dates={index.dates}
              current={dateIndex}
              values={values}
              series={series}
              official={!selected && !profile ? (category.official[dateIndex] ?? null) : null}
              comparison={selected ? tokyoValues : null}
              loading={busy}
              error={day.error ?? (selected ? history.error : null)}
              onRetry={() => setRetry((n) => n + 1)}
              onSelect={(code) => select(code, true)}
              onPickDate={setDateIndex}
            />
            <section className="rank-section" aria-label="区域排行">
              <div className="rank-heading">
                <h3>视野内区域排行</h3>
                <span>{rows.length} 个区域</span>
              </div>
              <p className="field-help">
                {LEVEL_LABELS[level]} · 按{metric.short}从高到低 · 点击定位
              </p>
              {busy ? (
                <p className="empty-state">正在读取区域排行…</p>
              ) : day.error ? (
                <p className="empty-state">数据加载失败，请重试。</p>
              ) : (
                <RankList
                  rows={rows}
                  metric={metric}
                  info={areas.info}
                  selected={selected}
                  onSelect={(code) => select(code, true)}
                />
              )}
            </section>
            <p className="result-note">
              点击地图上的区域，查看该区域的统计与历史走势。价格单位为日元。
            </p>
          </div>
        </aside>
      </div>
    </div>
  )
}
