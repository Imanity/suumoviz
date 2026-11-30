import {
  AGE_OPTIONS,
  WALK_OPTIONS,
  CATEGORY_NAMES,
  filterKey,
  LEVEL_LABELS,
  LEVELS,
  METRICS,
  type AgeKey,
  type WalkKey,
  type CategoryKey,
  type Index,
  type Level,
  type LevelMode,
  type MetricKey,
} from '../data'
import { formatCount } from '../format'
import type { AreaInfo } from '../geo'
import { Icon } from './Icon'

interface Props {
  index: Index
  categoryKey: CategoryKey
  age: AgeKey
  walk: WalkKey
  metricKey: MetricKey
  levelMode: LevelMode
  level: Level
  selected: string | null
  cities: AreaInfo[]
  total: number
  onCategoryChange: (value: CategoryKey) => void
  onAgeChange: (value: AgeKey) => void
  onWalkChange: (value: WalkKey) => void
  onMetricChange: (value: MetricKey) => void
  onLevelChange: (value: LevelMode) => void
  onSelect: (code: string | null) => void
  onReset: () => void
  onShowMap: () => void
}

export function FilterPanel({
  index,
  categoryKey,
  age,
  walk,
  metricKey,
  levelMode,
  level,
  selected,
  cities,
  total,
  onCategoryChange,
  onAgeChange,
  onWalkChange,
  onMetricChange,
  onLevelChange,
  onSelect,
  onReset,
  onShowMap,
}: Props) {
  const activeCount = Number(age !== 'any') + Number(walk !== 'any')
  const supported = (a: AgeKey, w: WalkKey) => {
    const key = filterKey(a, w)
    return key === null || index.filters.some((f) => f.key === key)
  }
  return (
    <aside className="filter-side" aria-label="房源筛选">
      <div className="sidebar-heading">
        <h2>
          <Icon name="filters" />
          筛选条件{activeCount > 0 && <span className="count-badge">{activeCount}</span>}
        </h2>
        <button className="text-button" onClick={onReset}>
          <Icon name="reset" size={13} />
          重置
        </button>
      </div>
      <div className="filter-content">
        <section className="filter-section">
          <h3 className="field-title">
            房屋类别<span>单选</span>
          </h3>
          <div className="category-grid" role="group" aria-label="房屋类别">
            {index.categories.map((c) => (
              <button
                key={c.key}
                className={`category-card ${c.key === categoryKey ? 'selected' : ''}`}
                aria-pressed={c.key === categoryKey}
                onClick={() => onCategoryChange(c.key)}
              >
                <span className="category-icon">
                  <Icon name={c.key.includes('condo') ? 'building' : 'home'} size={21} />
                </span>
                <strong>{CATEGORY_NAMES[c.key]}</strong>
                <small>{c.label}</small>
                <span className="choice-dot">
                  {c.key === categoryKey && <Icon name="check" size={10} />}
                </span>
              </button>
            ))}
          </div>
        </section>
        <section className="filter-section">
          <h3 className="field-title">
            房屋条件{activeCount > 0 && <span>{activeCount} 项已选</span>}
          </h3>
          <fieldset className="filter-field">
            <legend>
              筑年数 <span className="muted">/ 房龄</span>
            </legend>
            <div className="option-grid age-options">
              {AGE_OPTIONS.map((o) => (
                <button
                  key={o.key}
                  disabled={!supported(o.key, walk)}
                  className={age === o.key ? 'selected' : ''}
                  aria-pressed={age === o.key}
                  onClick={() => onAgeChange(o.key)}
                >
                  {o.label}
                </button>
              ))}
            </div>
          </fieldset>
          <fieldset className="filter-field">
            <legend>距车站步行时间</legend>
            <div className="option-grid walk-options">
              {WALK_OPTIONS.map((o) => (
                <button
                  key={o.key}
                  disabled={!supported(age, o.key)}
                  className={walk === o.key ? 'selected' : ''}
                  aria-pressed={walk === o.key}
                  onClick={() => onWalkChange(o.key)}
                >
                  {o.label}
                </button>
              ))}
            </div>
          </fieldset>
          <p className="field-help">
            房龄按所选日期的整年计算。启用条件后，不计入该字段未知的房源。
          </p>
          {index.filters.length === 0 && (
            <p className="error small">当前数据尚未提供房龄与步行时间筛选。</p>
          )}
        </section>
        <section className="filter-section">
          <label className="field-title" htmlFor="area-locate">
            区域定位
            <Icon name="pin" size={14} />
          </label>
          <select
            id="area-locate"
            value={selected?.slice(0, 5) ?? ''}
            onChange={(e) => onSelect(e.target.value || null)}
          >
            <option value="">全东京都</option>
            {cities.map((c) => (
              <option key={c.code} value={c.code}>
                {c.name}
              </option>
            ))}
          </select>
        </section>
        <section className="filter-section">
          <h3 className="field-title">
            地图显示
            <Icon name="layers" size={14} />
          </h3>
          <label className="input-label" htmlFor="metric">
            可视化指标
          </label>
          <select
            id="metric"
            value={metricKey}
            onChange={(e) => onMetricChange(e.target.value as MetricKey)}
          >
            {METRICS.map((m) => (
              <option key={m.key} value={m.key}>
                {m.label}
                {m.kind === 'unit' ? '（万円/m²）' : m.kind === 'price' ? '（万円）' : ''}
              </option>
            ))}
          </select>
          <fieldset className="filter-field">
            <legend>区域粒度</legend>
            <div className="option-grid level-options">
              {(['auto', ...LEVELS] as LevelMode[]).map((mode) => (
                <button
                  key={mode}
                  className={mode === levelMode ? 'selected' : ''}
                  aria-pressed={mode === levelMode}
                  onClick={() => onLevelChange(mode)}
                >
                  {mode === 'auto' ? '自动' : LEVEL_LABELS[mode]}
                </button>
              ))}
            </div>
          </fieldset>
          <p className="field-help">
            {levelMode === 'auto'
              ? `随缩放切换，当前为${LEVEL_LABELS[level]}。`
              : `固定显示${LEVEL_LABELS[level]}边界。`}
          </p>
        </section>
        <details className="methodology">
          <summary>数据来源与统计说明</summary>
          <p>
            在售口径：首次出现之后、最后一次采集后 {index.graceDays} 天内的房源。每 7
            天轮转采集，价格区间取下限，单价仅使用价格与面积均为单一值的房源。
          </p>
          <p>
            少于 {index.minSample}{' '}
            套时不显示价格。条件同时满足才会计入；历史归档缺少条件字段的房源仅计入不限条件的统计。
          </p>
          <p>房源：{index.sources.listings}</p>
          <p>地址：{index.sources.geo}</p>
          <p>边界：{index.sources.boundaries}</p>
          <p>底图：地理院タイル（国土地理院）</p>
        </details>
      </div>
      <div className="filter-summary">
        <div>
          <span className="eyebrow">全东京 · 符合当前条件</span>
          <strong>
            {formatCount(total)}
            <small> 套在售</small>
          </strong>
        </div>
        <span className="summary-icon">
          <Icon name="home" size={22} />
        </span>
        <button className="primary-button mobile-show-map" onClick={() => onShowMap()}>
          查看地图
          <Icon name="arrow" size={16} />
        </button>
      </div>
    </aside>
  )
}
