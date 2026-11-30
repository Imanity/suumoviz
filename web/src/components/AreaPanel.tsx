import { lineage, type Metric, METRICS, metricValue, type Values } from '../data'
import { formatCount, formatMetric } from '../format'
import type { AreaInfo } from '../geo'
import { Icon } from './Icon'
import { type TrendPoint, TrendChart } from './TrendChart'

interface Props {
  code: string | null // null: all of Tokyo
  info: Map<string, AreaInfo>
  categoryLabel: string
  conditionLabel: string
  metric: Metric
  dates: string[]
  current: number
  values: Values | null // on the current date
  series: (Values | null)[] | null // per date; null while loading
  official: number | null // SUUMO's own count (all of Tokyo only)
  comparison: Values | null
  loading: boolean
  error: string | null
  onRetry: () => void
  onSelect: (code: string | null) => void
  onPickDate: (index: number) => void
}

export function AreaPanel(props: Props) {
  const {
    code,
    info,
    categoryLabel,
    conditionLabel,
    metric,
    dates,
    current,
    values,
    series,
    official,
    comparison,
    loading,
    error,
  } = props
  const path = code ? lineage(code) : []
  const name = code ? (info.get(code)?.name ?? code) : '東京都'
  const value = metricValue(values, metric.key)
  const baseline = metricValue(comparison, metric.key)
  const difference =
    value !== null && baseline !== null && baseline > 0 ? (value / baseline - 1) * 100 : null
  const points: TrendPoint[] | null = series
    ? dates.map((date, i) => ({
        date,
        value: metricValue(series[i], metric.key),
        sample: series[i] ? series[i]![metric.sample] : null,
      }))
    : null

  return (
    <section className="panel" aria-label="所选区域" aria-busy={loading}>
      <nav className="crumbs" aria-label="区域层级">
        {code ? (
          <button type="button" className="link" onClick={() => props.onSelect(null)}>
            東京都
          </button>
        ) : (
          <span>東京都</span>
        )}
        {path.slice(0, -1).map((c) => (
          <span key={c}>
            <span className="sep" aria-hidden="true">
              ›
            </span>
            <button type="button" className="link" onClick={() => props.onSelect(c)}>
              {info.get(c)?.name ?? c}
            </button>
          </span>
        ))}
      </nav>
      <div className="area-title-row">
        <h2 className="panel-title">{name}</h2>
        <span className="area-pin">
          <Icon name="pin" size={18} />
        </span>
      </div>
      <p className="area-subtitle">
        {categoryLabel} <span className="dot-sep">·</span> {dates[current]}
      </p>
      {conditionLabel && <p className="condition-label">{conditionLabel}</p>}
      {loading ? (
        <p className="empty-state" role="status">
          正在读取筛选后的区域数据…
        </p>
      ) : values ? (
        <>
          <div className="metric-hero">
            <span>{metric.short}</span>
            <strong>{value === null ? '样本不足' : formatMetric(metric, value)}</strong>
            {metric.kind !== 'count' && difference !== null && (
              <p className="comparison">
                <span className={difference > 0 ? 'higher' : 'lower'}>
                  {difference > 0 ? '+' : ''}
                  {difference.toFixed(1)}%
                </span>{' '}
                相比同条件的全东京{metric.short}
              </p>
            )}
            {metric.kind !== 'count' && (
              <p className="hero-sample">
                基于 {formatCount(values[metric.sample])} 套符合条件的房源
              </p>
            )}
          </div>
          <dl className="stats">
            {METRICS.filter((m) => m.key !== metric.key).map((m) => {
              const value = metricValue(values, m.key)
              return (
                <div key={m.key}>
                  <dt>{m.short}</dt>
                  <dd>
                    {value === null ? (
                      <span className="muted small">样本不足</span>
                    ) : (
                      formatMetric(m, value)
                    )}
                  </dd>
                </div>
              )
            })}
          </dl>
          <p className="sample-note">
            有价格 {formatCount(values.n)} 套 · 可算单价 {formatCount(values.unit_n)} 套
            {official !== null && <> · SUUMO 公布在售 {formatCount(official)} 套</>}
          </p>
        </>
      ) : (
        <div className="empty-state">
          <Icon name="home" size={26} />
          <strong>{error ? '暂时无法显示数据' : '没有符合条件的在售房源'}</strong>
          <span>
            {error ? '请重试加载当前区域。' : '试着放宽房龄或步行时间条件，或选择其他日期。'}
          </span>
        </div>
      )}
      {error ? (
        <p className="error small" role="alert">
          {error}{' '}
          <button className="text-button" onClick={props.onRetry}>
            重试
          </button>
        </p>
      ) : points ? (
        <TrendChart
          title={`${metric.short}走势`}
          metric={metric}
          points={points}
          current={current}
          onPick={props.onPickDate}
        />
      ) : (
        <p className="muted small">正在读取走势…</p>
      )}
    </section>
  )
}
