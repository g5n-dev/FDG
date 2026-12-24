import { useState } from 'react'
import { ArrowDownRight, ArrowUpRight, Minus } from 'lucide-react'
import s from './MetricDelta.module.css'

type Props = {
  baseline: number | null
  candidate: number | null
  unit: string
  direction?: 'gte' | 'lte'
  label?: string
  upperBound?: number
}

const trendName = {
  better: '改善',
  worse: '回落',
  flat: '持平',
  up: '上升',
  down: '下降',
}

type Pair = readonly [number | null, number | null]

// Only suppress rounding noise from floating-point aggregation. Keep the
// original observations and JSON exports untouched.
function difference([a, b]: Pair) {
  if (a == null || b == null || !Number.isFinite(a) || !Number.isFinite(b)) return null
  const delta = b - a
  return Math.abs(delta) <= 8 * Number.EPSILON * Math.max(Math.abs(a), Math.abs(b)) ? 0 : delta
}

const filters = ['全部指标', '有变化', '持平', '不可比'] as const
type Filter = (typeof filters)[number]

export function useDeltaFilter<T>(items: T[], values: (item: T) => Pair) {
  const [filter, setFilter] = useState<Filter>('全部指标')
  const groups: Record<Filter, T[]> = { 全部指标: items, 有变化: [], 持平: [], 不可比: [] }
  for (const item of items) {
    const delta = difference(values(item))
    groups[delta == null ? '不可比' : delta === 0 ? '持平' : '有变化'].push(item)
  }
  const active = groups[filter].length ? filter : '全部指标'
  return {
    visible: groups[active],
    toolbar: (
      <div className={s.toolbar}>
        <div className={s.filters} role="group" aria-label="筛选指标差异">
          {filters.map((name) => (
            <button
              type="button"
              key={name}
              disabled={!groups[name].length}
              aria-pressed={active === name}
              onClick={() => setFilter(name)}
            >
              {name} <b>{groups[name].length}</b>
            </button>
          ))}
        </div>
        <DeltaLegend />
      </div>
    ),
  }
}

export function formatDifference(delta: number, unit: string) {
  // Never present a small nonzero change as ±0.
  const precision =
    delta && Math.abs(delta) < 0.005 ? { maximumSignificantDigits: 2 } : { maximumFractionDigits: 2 }
  const value = new Intl.NumberFormat('zh-CN', precision).format(delta || 0)
  return (delta > 0 ? '+' : '') + value + (unit === '%' ? '个百分点' : unit === 'ms' ? ' ms' : unit)
}

// Both endpoints must come from the same population. A zero origin keeps
// nearby readings close. Extend the axis for signed metrics and rates above 100%.
export function MetricDelta({ baseline, candidate, unit, direction, label, upperBound }: Props) {
  if (baseline == null || candidate == null || !Number.isFinite(baseline) || !Number.isFinite(candidate))
    return (
      <span className={s.unavailable} data-trend="missing">
        不可比
      </span>
    )
  const delta = difference([baseline, candidate])!
  const higher = delta > 0
  const trend =
    delta === 0
      ? 'flat'
      : direction
        ? (direction === 'gte') === higher
          ? 'better'
          : 'worse'
        : higher
          ? 'up'
          : 'down'
  const Icon = delta === 0 ? Minus : higher ? ArrowUpRight : ArrowDownRight
  const min = Math.min(0, baseline, candidate)
  const max = Math.max(upperBound ?? (unit === '%' ? 100 : 0), baseline, candidate)
  const position = (n: number) => (100 * (n - min)) / (max - min || 1)
  const a = position(baseline)
  const b = delta === 0 ? a : position(candidate)
  return (
    <div className={s.delta} data-trend={trend}>
      <div className={s.heading}>
        <strong>
          {label && label + ' '}
          {formatDifference(delta, unit)}
        </strong>
        <span className={s.badge}>
          <Icon size={15} aria-hidden />
          {trendName[trend]}
        </span>
      </div>
      <div className={s.plot} aria-hidden data-flat={delta === 0}>
        <span className={s.link} style={{ left: Math.min(a, b) + '%', width: Math.abs(a - b) + '%' }} />
        <span className={s.before} style={{ left: a + '%' }} />
        <span className={s.after} style={{ left: b + '%' }} />
      </div>
    </div>
  )
}

export function DeltaLegend({ candidate = '候选' }: { candidate?: string }) {
  return (
    <div className={s.legend}>
      <span>
        <i className={s.before} aria-hidden />
        基线
      </span>
      <span>
        <i className={s.after} aria-hidden />
        {candidate}
      </span>
      <span>每行独立刻度，向右数值增大</span>
    </div>
  )
}
