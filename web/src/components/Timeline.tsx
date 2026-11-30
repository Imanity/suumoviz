import { formatDay } from '../format'
import { Icon } from './Icon'

interface Props {
  dates: string[]
  current: number
  complete: boolean
  onPick: (index: number) => void
}

export function Timeline({ dates, current, complete, onPick }: Props) {
  return (
    <section className="timeline-card" aria-label="历史日期">
      <div className="timeline-heading">
        <label htmlFor="timeline">
          <span className="eyebrow">观察日期</span>
          <strong>{dates[current].replaceAll('-', '.')}</strong>
        </label>
        <span className="timeline-caption">
          {complete ? '沿时间轴，查看区域房价变化' : '采集尚未完成首个周期，当前为初步统计'}
        </span>
        <button
          className="text-button"
          disabled={current === dates.length - 1}
          onClick={() => onPick(dates.length - 1)}
        >
          回到最新
          <Icon name="arrow" size={14} />
        </button>
      </div>
      <div className="timeline">
        <button
          className="step"
          aria-label="上一个数据日期"
          disabled={current === 0}
          onClick={() => onPick(Math.max(0, current - 1))}
        >
          ‹
        </button>
        <div className="timeline-track">
          <input
            id="timeline"
            type="range"
            min={0}
            max={Math.max(0, dates.length - 1)}
            step={1}
            value={current}
            disabled={dates.length < 2}
            aria-valuetext={dates[current]}
            onChange={(e) => onPick(Number(e.target.value))}
          />
          <div className="timeline-ends">
            <span>{formatDay(dates[0])}</span>
            <span>{dates.length > 1 ? `${dates.length} 个观测日` : '暂无更早记录'}</span>
            <span>{formatDay(dates[dates.length - 1])}</span>
          </div>
        </div>
        <button
          className="step"
          aria-label="下一个数据日期"
          disabled={current === dates.length - 1}
          onClick={() => onPick(Math.min(dates.length - 1, current + 1))}
        >
          ›
        </button>
      </div>
    </section>
  )
}
