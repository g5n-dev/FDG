import { useEffect, useMemo, useRef, useState } from 'react'
import { Layers3, ChevronDown, ChartColumn, ArrowUpRight, ChevronRight, X } from 'lucide-react'
import { fraction, groupPortfolio, total, usagePath } from '../../web/portfolio.js'
import type { WorkspaceProps } from '../lib/types'
import {
  bucketLabel,
  isSystemAxis,
  sampleDrill,
  sampleGroups,
  useResource,
  Pending,
  type SampleDimension,
  type SampleScope,
} from './evidence/shared'
import type { Portfolio } from './Dashboard'
import { DateRangeFields } from './ui/DateRangeFields'
import s from './PortfolioAnalysis.module.css'

const measures = [
  ['samples', '业务样本', '条', 'samples'],
  ['coverage', '时点证据覆盖率', '%', 'samples', 'known'],
  ['known', '有时点证据的样本', '条', 'samples'],
  ['ready', '优先分 ≥ 80', '条', 'samples'],
  ['goldRate', '金标覆盖率', '%', 'insights', 'gold'],
  ['gold', '冻结金标样本', '条', 'insights'],
  ['evaluations', '评测次数', '次', 'insights'],
  ['campaigns', '专家问卷', '次', 'reviews'],
  ['pending', '租户待收判断', '份', 'reviews'],
  ['submitted', '已交判断', '份', 'reviews'],
  ['conflicts', '争议样本项', '项', 'reviews'],
  ['cases_total', '问题总数', '条', 'cases'],
  ['open', '跟进中的问题', '条', 'cases'],
  ['closure', '问题结清率', '%', 'cases', 'open'],
  ['feedback', '业务反馈', '条', 'cases'],
  ['runs', '调优任务', '个', 'optimization'],
  ['waiting', '待审批任务', '个', 'experiments'],
  ['active', '分流中实验', '项', 'experiments'],
  ['traffic_pending', '分流回执待核对', '项', 'experiments'],
  ['connections', '目标系统', '个', 'connections'],
  ['tools', '可用工具', '个', 'connections/tools'],
  ['models', '启用模型', '个', 'models'],
  ['model_disputes', '模型用量争议', '笔', 'models'],
  ['model_estimated', '模型估算记录', '笔', 'models'],
] as const
type Measure = (typeof measures)[number]
type Slice = { key: string; label: string; rows: Portfolio[] }
type Dimension = 'tenant' | 'mode' | 'industry'
type Distribution = 'priority' | 'turns'
const bins = {
  priority: ['低于 50', '50 至不足 80', '80 及以上', '未评分'],
  turns: ['1 轮', '2–3 轮', '4–6 轮', '7 轮及以上', '未知'],
}

function calculate(rows: Portfolio[], measure: Measure) {
  const [field, , , , base] = measure
  if (!base) {
    const value = total(rows, field)
    const note =
      field === 'model_disputes'
        ? '有回执且尚未核对的用量争议'
        : field === 'model_estimated'
          ? '上限或字节估算的已结算笔数，非实际费用'
          : ''
    return { value, note: value === null ? '数据不完整' : note }
  }
  const denominator = field === 'closure' ? 'cases_total' : 'samples'
  const count = total(rows, base)
  const size = total(rows, denominator)
  if (count === null || size === null || rows.some((row) => row[base] > row[denominator]))
    return { value: null, note: '数据不完整' }
  const n = field === 'closure' ? size - count : count
  const note =
    field === 'closure'
      ? '已结清 / 全部问题'
      : field === 'goldRate'
        ? '冻结金标 / 可见样本'
        : '时点证据 / 可见样本'
  return { value: fraction(n, size), note: size ? n + ' / ' + size + ' · ' + note : '暂无分母 · ' + note }
}

function distribution(rows: Portfolio[], kind: Distribution) {
  const result = bins[kind].map(() => 0)
  for (const row of rows) {
    const counts = row.distributions?.[kind]
    if (
      !Array.isArray(counts) ||
      counts.length !== result.length ||
      counts.some((n) => !Number.isSafeInteger(n) || n < 0) ||
      counts.reduce((a, b) => a + b, 0) !== row.samples
    )
      return null
    counts.forEach((n, i) => {
      result[i] += n
    })
  }
  return result
}

// Interpolate between ordered values. Missing values and undefined
// rates are counted separately and never take the place of measured zeroes.
function quantile(sorted: number[], p: number) {
  if (!sorted.length) return null
  const index = (sorted.length - 1) * p
  const lower = sorted[Math.floor(index)]
  return lower + (sorted[Math.ceil(index)] - lower) * (index - Math.floor(index))
}

function metricBins(rows: Portfolio[], measure: Measure) {
  const values = rows.map((row) => calculate([row], measure).value)
  const rate = measure[2] === '%'
  const max = values.reduce<number>((n, v) => Math.max(n, v ?? 0), 0)
  const step = Math.max(1, Math.ceil(max / 4))
  const ranges = Array.from({ length: Math.ceil(max / step) }, (_, i) => {
    const from = 1 + step * i,
      to = Math.min(max, step * (i + 1))
    return from === to ? String(from) : from + '–' + to
  })
  const labels = rate
    ? ['0–<25%', '25–<50%', '50–<75%', '75–100%', '无有效值']
    : ['0', ...ranges, '无有效值']
  const counts = labels.map(() => 0)
  for (const v of values) {
    const index =
      v === null ? labels.length - 1 : rate ? Math.min(3, Math.floor(v * 4)) : Math.ceil(v / step)
    counts[index]++
  }
  return { labels, counts }
}

type ChartKind = Distribution | 'metric'
function Histogram({
  rows,
  label,
  measure,
  kind,
  change,
}: {
  rows: Portfolio[]
  label: string
  measure: Measure
  kind: ChartKind
  change: (value: ChartKind) => void
}) {
  const byMetric = kind === 'metric'
  const { counts: values, labels } = byMetric
    ? metricBins(rows, measure)
    : { counts: distribution(rows, kind), labels: bins[kind] }
  const count = byMetric ? rows.length : total(rows, 'samples')
  return (
    <div className={s.histogram}>
      <div className={s.subhead}>
        <h3>{byMetric ? '指标分布' : '样本分布'}</h3>
        <select
          aria-label="分布字段"
          value={kind}
          onChange={(e) => change(e.target.value as Distribution | 'metric')}
        >
          <option value="metric">租户指标值</option>
          <option value="priority">优先分</option>
          <option value="turns">对话轮次</option>
        </select>
      </div>
      <p>
        {label} · {byMetric ? count + ' 个租户' : count === null ? '样本数未知' : count + ' 条样本'}
      </p>
      {!values || count === null ? (
        <p role="status">分布数据不完整</p>
      ) : (
        <div className={s.bins}>
          {values.map((n, i) => (
            <div key={i} className={s.bin}>
              <span>{labels[i]}</span>
              <i aria-hidden>
                <b style={{ width: count ? (100 * n) / count + '%' : '0%' }} />
              </i>
              <strong data-bin-count>{n}</strong>
              <small>{count ? ((100 * n) / count).toFixed(1) + '%' : '—'}</small>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

type Cohort = {
  bucket: string
  samples: number
  known: number
  ready: number
  target_name?: string
  environment?: string | null
  project_name?: string
  contract_no?: string
}
const cohortFields = ['samples', 'known', 'ready'] as const

// Month indices avoid timezone conversion and Date.UTC's treatment of years below 100.
function monthIndex(key: string) {
  const [year, month] = key.split('-').map(Number)
  return year * 12 + month - 1
}

function monthLabel(index: number) {
  return String(Math.floor(index / 12)).padStart(4, '0') + '-' + String((index % 12) + 1).padStart(2, '0')
}

function monthRangeError(start: string, end: string) {
  if (!start || !end) return '请选择起始月份和结束月份。'
  if (![start, end].every((key) => bucketLabel('month', key) === key && key >= '0001-01'))
    return '请输入有效月份，格式为 YYYY-MM。'
  if (start > end) return '起始月份不能晚于结束月份。'
  if (monthIndex(end) - monthIndex(start) >= 12) return '含起止月份，最多可选 12 个月。'
}

function MonthlyTrend({ rows, tenant }: { rows: Cohort[]; tenant: string }) {
  const [range, setRange] = useState<[string, string] | null>(null)
  const byMonth = new Map<string, Cohort>()
  let first = Infinity,
    last = -Infinity,
    unknown = 0
  for (const row of rows) {
    if (row.bucket === 'unknown') {
      unknown = row.samples
      continue
    }
    const index = monthIndex(row.bucket)
    first = Math.min(first, index)
    last = Math.max(last, index)
    byMonth.set(row.bucket, row)
  }
  if (!byMonth.size)
    return (
      <section aria-label="入库月份趋势" className={s.trend}>
        没有可用于趋势的入库月份 · 月份未知 {unknown} 条
      </section>
    )

  const [start, end] = range ?? [monthLabel(Math.max(first, last - 11)), monthLabel(last)]
  const error = monthRangeError(start, end)
  return (
    <section aria-label="入库月份趋势" className={s.trend}>
      <div className={s.trendFilters}>
        <div className={s.trendTitle}>
          <h3>时点证据覆盖率</h3>
          <span>仅筛选趋势 · UTC · 最多 12 个月</span>
        </div>
        <DateRangeFields
          type="month"
          labels={['起始月份', '结束月份']}
          value={[start, end]}
          onChange={setRange}
          min="0001-01"
          max="9999-12"
          error={error}
        />
        <button type="button" className="ghost" disabled={!range} onClick={() => setRange(null)}>
          恢复默认
        </button>
      </div>
      {!error && <TrendWindow {...{ byMonth, tenant, start, end, unknown }} />}
    </section>
  )
}

function TrendWindow({
  byMonth,
  tenant,
  start,
  end,
  unknown,
}: {
  byMonth: Map<string, Cohort>
  tenant: string
  start: string
  end: string
  unknown: number
}) {
  const first = monthIndex(start)
  const months = Array.from({ length: monthIndex(end) - first + 1 }, (_, i) => {
    const key = monthLabel(first + i)
    const row = byMonth.get(key)
    return { key, row, rate: row ? row.known / row.samples : null }
  })
  const rates: number[] = []
  let samples = 0,
    known = 0
  let swing: { from: string; to: string; delta: number } | undefined
  for (const [i, { key, row, rate }] of months.entries()) {
    if (!row || rate === null) continue
    samples += row.samples
    known += row.known
    rates.push(rate)
    const previous = months[i - 1]
    if (!previous || previous.rate === null) continue
    const delta = rate - previous.rate
    if (!swing || Math.abs(delta) >= Math.abs(swing.delta)) swing = { from: previous.key, to: key, delta }
  }
  rates.sort((a, b) => a - b)
  let earlier = 0,
    later = 0
  for (const [key, row] of byMonth) {
    if (key < start) earlier += row.samples
    if (key > end) later += row.samples
  }
  const percent = (rate: number) => (100 * rate).toFixed(1) + '%'
  const points = swing ? Math.abs(100 * swing.delta) : 0
  return (
    <>
      <div className={s.trendStats} role="status">
        {samples ? (
          <>
            <strong>{percent(known / samples)}</strong>
            <span>
              有证据 / 样本 {known} / {samples}
            </span>
            <span>月中位数 {percent(quantile(rates, 0.5)!)}</span>
            <span>月 P90 {percent(quantile(rates, 0.9)!)}</span>
          </>
        ) : (
          '所选区间没有入库样本。'
        )}
      </div>
      <div className={s.months}>
        {months.map(({ key, row, rate }) => {
          if (!row || rate === null)
            return (
              <div key={key} data-month={key} className={s.monthGap}>
                <span>{key}</span>
                <i aria-hidden />
                无样本
              </div>
            )
          const missing = row.samples - row.known
          return (
            <a
              key={key}
              data-month={key}
              data-incomplete={!!missing}
              href={'#' + sampleDrill(tenant, missing ? 'missing' : 'all', { axis: 'month', key })}
              aria-label={key + ' · ' + (missing ? '待补证 ' + missing : '全部样本 ' + row.samples) + ' 条'}
            >
              <span>{key}</span>
              <i aria-hidden>
                <b style={{ width: 100 * rate + '%' }} />
              </i>
              <strong>{percent(rate)}</strong>
              <span>
                {row.known} / {row.samples}
              </span>
              <span>
                {missing ? '待补 ' + missing : '查看全部'} <ChevronRight size={12} aria-hidden />
              </span>
            </a>
          )
        })}
      </div>
      {samples > 0 && (
        <div className={s.swing}>
          {!swing ? (
            '没有相邻的有效月份'
          ) : !points ? (
            '相邻有效月份的覆盖率均持平'
          ) : (
            <>
              相邻月最大变化 · {swing.from} → {swing.to}{' '}
              <b>
                {swing.delta > 0 ? '上升' : '下降'} {points < 0.05 ? '不足 0.1' : points.toFixed(1)}{' '}
                个百分点
              </b>
            </>
          )}
        </div>
      )}
      <small>
        {start} 至 {end} · UTC。
        {samples > 0 && <>合计按样本数加权，分位数按 {rates.length} 个有样本月份的覆盖率线性插值。</>}
        月份未知 {unknown} 条 · 更早 {earlier} 条 · 更晚 {later} 条，均未计入。
      </small>
    </>
  )
}

function SampleCohorts({
  current,
  api,
  refresh,
  axis,
  setAxis,
  canGroupTargets,
}: Pick<WorkspaceProps, 'api' | 'refresh'> & {
  current: Portfolio
  canGroupTargets: boolean
  axis: SampleDimension | null
  setAxis: (axis: SampleDimension | null) => void
}) {
  const state = useResource<Cohort[]>(api, axis ? '/api/dashboard/sample-groups?dimension=' + axis : null)
  const rows = state.data
  // A later read can reflect a new import or a scope change. Don't join two snapshots blindly.
  const valid =
    axis &&
    Array.isArray(rows) &&
    rows.every(
      (row) =>
        row &&
        typeof row.bucket === 'string' &&
        bucketLabel(axis, row.bucket) &&
        (!isSystemAxis(axis) ||
          row.bucket === 'unknown' ||
          (typeof row.target_name === 'string' && row.target_name.trim())) &&
        (axis !== 'environment' ||
          row.bucket === 'unknown' ||
          row.environment === null ||
          (typeof row.environment === 'string' && row.environment.trim())) &&
        (axis !== 'contract' ||
          !row.bucket.includes(':') ||
          (typeof row.project_name === 'string' &&
            row.project_name.trim() &&
            typeof row.contract_no === 'string' &&
            row.contract_no.trim())) &&
        cohortFields.every(
          (field) => Number.isSafeInteger(row[field]) && row[field] >= 0 && row[field] <= row.samples,
        ) &&
        row.samples > 0,
    ) &&
    new Set(rows.map((row) => row.bucket)).size === rows.length &&
    cohortFields.every((field) => rows.reduce((sum, row) => sum + row[field], 0) === current[field])
  const unassigned = valid && isSystemAxis(axis) ? rows?.find((row) => row.bucket === 'unknown') : undefined
  return (
    <section className={s.cohorts} aria-label="样本溯源">
      <div className={s.subhead}>
        <button
          className={s.expand}
          aria-label={(axis ? '收起' : '展开') + '样本溯源'}
          aria-expanded={!!axis}
          onClick={() => setAxis(axis ? null : 'origin')}
        >
          <Layers3 size={17} />
          样本溯源
          <ChevronDown size={16} />
        </button>
        <span>当前租户 · {current.name}</span>
        {axis ? (
          <select
            aria-label="样本分组"
            value={axis}
            onChange={(e) => setAxis(e.target.value as SampleDimension)}
          >
            {Object.entries(sampleGroups)
              .filter(([key]) => !isSystemAxis(key as SampleDimension) || canGroupTargets)
              .map(([key, title]) => (
                <option key={key} value={key}>
                  {title}
                </option>
              ))}
          </select>
        ) : (
          <span>来源、{canGroupTargets && '接入系统、接入环境、'}入库月份、样本修订号与语音合同</span>
        )}
      </div>
      {axis && (
        <>
          <p>
            {axis === 'environment'
              ? '按系统实例和导入时声明的环境分组。未声明环境不推断为生产。仅输入输出、独立结果和无法核对来源的样本列为未归属。'
              : axis === 'target'
                ? '按导入时的系统实例分组，短编号区分同名系统。未归属包括本地、语音、独立结果和关联待核对的样本。'
                : axis === 'month'
                  ? '按 UTC 入库月份归集当前可见样本，不代表当月历史覆盖率。'
                  : axis === 'contract'
                    ? '按通话导入时的项目与合同版本归集。时点证据仅统计业务回复依据，语音解决率请打开对应合同。'
                    : axis === 'revision'
                      ? '按样本当前修订号分组，与规则和合同版本分开。'
                      : '按语音通话、接入样本和本地样本归类。'}{' '}
            点击数量查看明细，优先分仅用于排序。
          </p>
          {rows === undefined ? (
            <Pending {...state} />
          ) : !valid ? (
            <div role="alert">
              样本分组与大盘无法核对，请刷新后重试。 <button onClick={refresh}>刷新大盘</button>
            </div>
          ) : !rows.length ? (
            <p role="status">当前租户没有可见样本</p>
          ) : (
            <>
              {axis === 'month' && <MonthlyTrend rows={rows} tenant={current.id} />}
              {isSystemAxis(axis) && (
                <div className={s.assignment}>
                  <strong>
                    已归属 {current.samples - (unassigned?.samples ?? 0)} 条 ·{' '}
                    {rows.length - Number(!!unassigned)} {axis === 'environment' ? '个分组' : '个系统'}
                  </strong>
                  {unassigned ? (
                    <a href={'#' + sampleDrill(current.id, 'all', { axis, key: 'unknown' })}>
                      未归属 {unassigned.samples} 条 <ChevronRight size={15} aria-hidden />
                    </a>
                  ) : (
                    <span>未归属 0 条</span>
                  )}
                </div>
              )}
              <div className={s.cohortRows} data-expanded={isSystemAxis(axis) && rows.length <= 3}>
                {rows.map(
                  ({
                    bucket: key,
                    samples,
                    known,
                    ready,
                    project_name,
                    contract_no,
                    target_name,
                    environment,
                  }) => {
                    const [project, version] = key.split(':')
                    const contract = axis === 'contract' && version
                    const label = contract
                      ? project_name + ' · ' + contract_no + ' · 合同 v' + version
                      : bucketLabel(axis, key, target_name, environment)
                    const href = (scope: SampleScope) => '#' + sampleDrill(current.id, scope, { axis, key })
                    return (
                      <div className={s.cohort} key={key} data-cohort>
                        <div>
                          {contract ? (
                            <a
                              className={s.contract}
                              href={'#voice/' + project + '/' + version + '/contract'}
                              aria-label={'查看合同 · ' + label}
                            >
                              <strong>{project_name}</strong>
                              <span>
                                {contract_no} · 合同 v{version} <ArrowUpRight size={14} aria-hidden />
                              </span>
                            </a>
                          ) : isSystemAxis(axis) && key !== 'unknown' && target_name ? (
                            <>
                              {' '}
                              {axis === 'environment' && (
                                <strong className={s.environment} data-undeclared={environment === null}>
                                  {environment ?? '未声明环境'}
                                </strong>
                              )}
                              <strong className={s.targetName}>
                                {target_name}
                                <span> · {key.slice(2, 10)}</span>
                              </strong>
                            </>
                          ) : (
                            <strong>{label}</strong>
                          )}
                          <span>占样本 {((100 * samples) / current.samples).toFixed(1)}%</span>
                        </div>
                        <div className={s.cover}>
                          <span>
                            时点证据覆盖率 <b>{((100 * known) / samples).toFixed(1)}%</b>
                          </span>
                          <i aria-hidden>
                            <b style={{ width: (100 * known) / samples + '%' }} />
                          </i>
                        </div>
                        <a href={href('all')} aria-label={label + ' · 全部样本 ' + samples + ' 条'}>
                          样本 <b>{samples}</b>
                        </a>
                        <a href={href('known')} aria-label={label + ' · 有时点证据 ' + known + ' 条'}>
                          有证据 <b>{known}</b>
                        </a>
                        <a
                          href={href('missing')}
                          aria-label={label + ' · 待补证 ' + (samples - known) + ' 条'}
                        >
                          待补证 <b>{samples - known}</b>
                        </a>
                        <a href={href('priority')} aria-label={label + ' · 优先分 ≥ 80 ' + ready + ' 条'}>
                          ≥ 80 分 <b>{ready}</b>
                        </a>
                      </div>
                    )
                  },
                )}
              </div>
            </>
          )}
        </>
      )}
    </section>
  )
}

type Selection = {
  scope: string
  dimension: Dimension
  metric: string
  selected: string | null
  kind: ChartKind
  axis: SampleDimension | null
}
const lastSelection = new WeakMap<WorkspaceProps['user'], Selection>()

export default function PortfolioAnalysis({
  api,
  refresh,
  current,
  portfolio,
  user,
  switchTenant,
  go,
}: Pick<WorkspaceProps, 'user' | 'switchTenant' | 'go' | 'api' | 'refresh'> & {
  portfolio: Portfolio[]
  current: Portfolio
}) {
  const [prior] = useState<Selection | undefined>(() => {
    const saved = history.state?.fdgAnalysis
    return saved?.user === user.id && saved?.tenant === user.tenant
      ? saved.selection
      : lastSelection.get(user)
  })
  const [scope, setScope] = useState(prior?.scope ?? 'all')
  const [dimension, setDimension] = useState<Dimension>(prior?.dimension ?? 'tenant')
  const [metric, setMetric] = useState<string>(prior?.metric ?? 'samples')
  const [selected, pick] = useState<string | null>(prior?.selected ?? null)
  const [kind, change] = useState<ChartKind>(prior?.kind ?? 'priority')
  const canGroupTargets = user.role === 'fde' && user.mode === 'full' && !user.is_agent
  const [axis, setAxis] = useState<SampleDimension | null>(() => {
    for (const axis of Object.keys(sampleGroups) as SampleDimension[]) {
      if (isSystemAxis(axis) && !canGroupTargets) continue
      if (location.hash === '#dashboard/' + axis + '/' + encodeURIComponent(user.tenant)) return axis
    }
    return isSystemAxis(prior?.axis) && !canGroupTargets ? null : (prior?.axis ?? null)
  })
  const selection = useMemo(
    () => ({ scope, dimension, metric, selected, kind, axis }),
    [scope, dimension, metric, selected, kind, axis],
  )
  const previous = useRef(selection)
  // Keep only chart choices on this history entry, never sample searches or counts.
  useEffect(() => {
    lastSelection.set(user, selection)
    if (location.hash.split('/')[0] !== '#dashboard') return
    const hash =
      location.hash.startsWith('#dashboard/') && selection.axis
        ? '#dashboard/' + selection.axis + '/' + encodeURIComponent(user.tenant)
        : '#dashboard'
    // Back already restored this entry. Resubmitting its URL to the router
    // on mount can overwrite a subsequent Forward after the browser moved on.
    if (previous.current === selection && hash === location.hash) return
    previous.current = selection
    const state = { ...history.state, fdgAnalysis: { user: user.id, tenant: user.tenant, selection } }
    history.replaceState(state, '', hash)
  }, [user, selection])
  const measure = measures.find(([id]) => id === metric)!
  const [, name, unit, to] = measure
  const destination = (id: string) => {
    const ledger = usagePath(id, metric)
    if (ledger) return ledger
    if (to === 'experiments') return 'experiments//' + encodeURIComponent(id) + '/' + metric
    if (to !== 'samples') return to
    return sampleDrill(id, metric === 'ready' ? 'priority' : metric === 'samples' ? 'all' : 'known')
  }
  const rate = unit === '%'
  const rows = scope === 'current' ? portfolio.filter((t) => t.id === user.tenant) : portfolio
  const groups: Slice[] = groupPortfolio(rows, dimension)
  const breakdown = groups
    .map((group) => ({ ...group, ...calculate(group.rows, measure) }))
    .sort((a, b) => (b.value ?? -1) - (a.value ?? -1))
  const focused = breakdown.find((g) => g.key === selected)
  const max = rate ? 1 : Math.max(1, ...breakdown.map((g) => g.value ?? 0))
  const summary = calculate(rows, measure)
  const numeric = rows
    .map((row) => calculate([row], measure).value)
    .filter((v): v is number => v !== null)
    .sort((a, b) => a - b)
  const display = (v: number | null) =>
    v === null ? '—' : rate ? (100 * v).toFixed(1) + '%' : v.toLocaleString('zh-CN') + ' ' + unit
  const title = scope === 'current' ? '当前租户' : '全部授权租户'
  return (
    <section className={s.analysis} aria-label="指标分析">
      <div className={s.head}>
        <h2>
          <ChartColumn size={19} />
          指标分析
        </h2>
        <div className={s.controls}>
          <select
            aria-label="分析范围"
            value={scope}
            onChange={(e) => {
              setScope(e.target.value)
              pick(null)
            }}
          >
            <option value="all">全部授权租户</option>
            <option value="current">当前租户</option>
          </select>
          <select aria-label="分析指标" value={metric} onChange={(e) => setMetric(e.target.value)}>
            {measures.map(([key, text]) => (
              <option key={key} value={key}>
                {text}
              </option>
            ))}
          </select>
          <select
            aria-label="分组维度"
            value={dimension}
            onChange={(e) => {
              setDimension(e.target.value as Dimension)
              pick(null)
            }}
          >
            <option value="tenant">按租户</option>
            <option value="industry">按行业</option>
            <option value="mode">按接入范围</option>
          </select>
        </div>
      </div>
      <div className={s.grid}>
        <div className={s.summary} aria-live="polite">
          <span>
            {name} · {rows.length} 个租户
          </span>
          <strong data-aggregate>{display(summary.value)}</strong>
          <small data-aggregate-base>
            {summary.note ||
              (summary.value === null
                ? '数据不完整'
                : metric === 'active'
                  ? '目标、冻结依据与有效租约均已核实'
                  : metric === 'traffic_pending'
                    ? '记录为运行中，当前分流未核实'
                    : '当前可见记录合计')}
          </small>
          <div>
            租户中位数 <b>{display(quantile(numeric, 0.5))}</b>
          </div>
          <div title="按租户的有效指标值排序，在相邻位置间线性插值">
            租户 P90 <b>{display(quantile(numeric, 0.9))}</b>
          </div>
          {numeric.length !== rows.length && (
            <small>
              有数值的租户 {numeric.length} / {rows.length}
            </small>
          )}
        </div>
        <div className={s.groupList}>
          <div className={s.subhead}>
            <h3>分组对比</h3>
            <span>选择分组可查看分布与明细</span>
          </div>
          <div className={s.bars}>
            {breakdown.map(({ key, label, value, note }) => (
              <button
                key={key}
                data-group
                aria-label={label}
                aria-pressed={key === selected}
                onClick={() => pick(key === selected ? null : key)}
              >
                <span>
                  {label}
                  <strong>
                    {display(value)}
                    <ChevronRight size={14} />
                  </strong>
                </span>
                <i aria-hidden>
                  <b style={{ width: ((value ?? 0) / max) * 100 + '%' }} />
                </i>
                {rate && <small>{note.split(' · ')[0]}</small>}
              </button>
            ))}
          </div>
        </div>
        <Histogram
          kind={kind}
          change={change}
          measure={measure}
          rows={focused?.rows ?? rows}
          label={focused?.label ?? title}
        />
      </div>
      {focused && (
        <div className={s.drill}>
          <button onClick={() => pick(null)}>
            <X size={14} />
            取消分组筛选
          </button>
          {focused.rows.map((t) => (
            <button
              key={t.id}
              aria-label={'进入' + t.name + '查看明细'}
              onClick={() =>
                t.id === user.tenant ? go(destination(t.id)) : switchTenant(t.id, destination(t.id))
              }
            >
              {t.name} · {metric === 'coverage' ? '查看有证据的样本' : '查看明细'}
              <ArrowUpRight size={15} />
            </button>
          ))}
        </div>
      )}
      <SampleCohorts {...{ current, api, refresh, axis, setAxis, canGroupTargets }} />
    </section>
  )
}
