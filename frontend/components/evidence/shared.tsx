import { AlertCircle, Inbox, LoaderCircle, RefreshCw } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import type { PageProps } from '../../lib/types'
import s from './evidence.module.css'

export type Access = 'full' | 'io'
export type Message = { role: 'user' | 'assistant' | 'event'; turn: number; text: string }
export type Mark = { turn: number; stage?: string; field: string; actual?: unknown; visible: boolean }
export type Sample = {
  id: string
  title: string
  tags: string[]
  turns: number
  revision: number
  score: number | null
  uncertainty: number | null
  meta: {
    voice_binding_missing?: boolean
    voice_call_id?: string
    voice_project_id?: string
    voice_contract_version?: number
    cutoff?: number
    question?: string
    status?: string
    complete?: boolean
    request_id?: string
    snapshot_id?: string
    environment?: string
    source_mode?: Access
    reference?: string
    reason?: string
    observations?: Mark[]
    fields?: string[]
    response?: string
  }
}
export type Detail = {
  sample: Sample & {
    chat: Message[]
    outputs: string[]
    trace: { checkpoints?: Mark[]; state?: Record<string, unknown>; events?: Record<string, unknown>[] }
  }
  gold: Gold[]
  history: Run[]
}
export type Gold = {
  id: string
  revision: number
  sample_id: string
  expectation: Record<string, unknown>
  evidence: { turn?: number; key?: string; start?: number; end?: number; quote?: string }[]
  created_at: string
  source: string
}
export type Rule = { method: 'exact' | 'normalize' | 'contains'; revision: number }
export type Counts = { passed: number; known: number; total: number }
export type CheckResult = 'pass' | 'fail' | 'unknown' | 'error'
export type PairedReport = {
  common: number
  left_pass: number
  right_pass: number
  only_left: number
  only_right: number
  neither: number
  left_rate: number | null
  right_rate: number | null
  items: {
    turn: number
    stage: string
    left: CheckResult
    right: CheckResult
    outcome: 'same' | 'fixed' | 'regressed' | 'left' | 'right' | 'neither'
  }[]
}
export type Report = Counts & {
  // Historical reports predate field projections and separate execution errors.
  partial?: boolean
  fields?: string[]
  comparator?: string
  errors?: number
  failed?: number
  unknown?: number
  mode: Access
  gold: number
  rules: Record<string, Rule>
  checks: {
    turn: number
    stage: string
    expected: Record<string, unknown>
    actual: Record<string, unknown>
    result: CheckResult
  }[]
}
export type Run = { id: string; revision: number; report: Report; gold_version: number; created_at: string }

export const roles = { user: '用户', assistant: '客服', event: '系统事件' }
export const methods = { exact: '精确匹配', normalize: '归一化匹配', contains: '包含期望值' }
export const scopeName = { full: '全轨迹', io: '仅输入输出' }
export const sampleGroups = {
  origin: '样本来源',
  target: '接入系统',
  environment: '接入环境',
  month: '入库月份（UTC）',
  revision: '样本修订号',
  contract: '语音项目与合同版本',
}
export type SampleDimension = keyof typeof sampleGroups
export const sampleScopes = {
  all: '全部样本',
  known: '有时点证据',
  priority: '优先分 ≥ 80',
  missing: '待补证',
}
export type SampleScope = keyof typeof sampleScopes
export function isSystemAxis(axis?: SampleDimension | null): axis is 'target' | 'environment' {
  return axis === 'target' || axis === 'environment'
}
export function bucketLabel(
  axis: SampleDimension,
  key: string,
  targetName?: string,
  environment?: string | null,
) {
  if (axis === 'environment') {
    if (key === 'unknown') return '未归属接入环境'
    if (!/^e_[0-9a-f]{64}$/.test(key)) return null
    return (targetName || '系统') + ' · ' + (environment ?? '未声明环境') + ' · ' + key.slice(2, 10)
  }
  if (axis === 'target') {
    if (key === 'unknown') return '未归属接入系统'
    if (!/^t_[0-9a-f]{64}$/.test(key)) return null
    return (targetName || '系统') + ' · ' + key.slice(2, 10)
  }
  if (axis === 'contract') {
    if (key === 'nonvoice') return '非语音样本'
    if (key === 'unknown') return '语音合同关联待核对'
    const matched = /^(vp_[A-Za-z0-9_-]{20}):([1-9][0-9]{0,9})$/.exec(key)
    if (!matched || Number(matched[2]) >= 2 ** 31) return null
    return '项目 ' + matched[1] + ' · 合同 v' + matched[2]
  }
  if (axis === 'origin') {
    if (key === 'voice') return '语音通话'
    if (key === 'import') return '接入样本'
    return key === 'local' ? '本地样本' : null
  }
  if (key === 'unknown') return axis === 'revision' ? '修订号未知' : '入库月份未知'
  if (axis === 'month' && /^[0-9]{4}-(0[1-9]|1[0-2])$/.test(key)) return key
  if (axis === 'revision' && /^[1-9][0-9]{0,18}$/.test(key)) return '样本 v' + key
  return null
}

// An empty ID segment separates a scoped catalog from legacy sample deep links.
export function sampleDrill(
  tenant: string,
  scope: SampleScope,
  group?: { axis: SampleDimension; key: string },
) {
  return (
    'samples//' +
    encodeURIComponent(tenant) +
    '/' +
    scope +
    (group ? '/' + group.axis + '/' + group.key : '')
  )
}

export const samplePath = (id: string) => '#samples/' + encodeURIComponent(id)
export const display = (x: unknown) =>
  x == null ? '未采集' : typeof x === 'object' ? JSON.stringify(x) : String(x)
export const time = (date: string) =>
  new Date(date).toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
export const errorText = (error: unknown) =>
  error instanceof Error ? error.message : '服务暂时不可用，请稍后重试。'

export function useResource<T>(api: PageProps['api'], path: string | null) {
  const [attempt, retry] = useState(0)
  const [result, setResult] = useState<{ path: string; attempt: number; data?: T; error?: string }>()
  useEffect(() => {
    if (path === null) return
    const controller = new AbortController()
    const { signal } = controller
    api<T>(path, { signal }).then(
      (data) => {
        if (!signal.aborted) setResult({ path, attempt, data })
      },
      (error) => {
        if (!signal.aborted) setResult({ path, attempt, error: errorText(error) })
      },
    )
    return () => controller.abort()
  }, [api, path, attempt])
  const current = result?.path === path && result.attempt === attempt ? result : undefined
  return { data: current?.data, error: current?.error, reload: () => retry((n) => n + 1) }
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className={s.empty}>
      <Inbox size={26} aria-hidden="true" />
      <strong>{title}</strong>
      {children}
    </div>
  )
}

export function Pending({ error, reload }: { error?: string; reload: () => void }) {
  if (!error)
    return (
      <div className={s.empty} role="status">
        <LoaderCircle className={s.spin} size={22} aria-hidden="true" />
        正在读取数据…
      </div>
    )
  return (
    <div className={s.empty} role="alert">
      <AlertCircle size={24} aria-hidden="true" />
      <strong>{error}</strong>
      <button onClick={reload}>
        <RefreshCw size={14} />
        重试
      </button>
    </div>
  )
}

export function EvidenceStatus({ item }: { item: Sample }) {
  const known =
    item.meta.complete !== false && ['PENDING', 'CONFIRMED', 'REJECTED'].includes(item.meta.status ?? '')
  return <span className={known ? s.good : s.warn}>{known ? '回执可核验' : '待补证'}</span>
}

export function Scores({ counts }: { counts: Counts }) {
  const { passed, known, total } = counts
  const data = [
    ['可判通过率', passed, known],
    ['可判覆盖率', known, total],
    ['全量通过占比', passed, total],
  ] as const
  return (
    <div className={s.scores}>
      {data.map(([title, a, b]) => (
        <div key={title}>
          <span>{title}</span>
          <div className={s.metric}>
            {b ? (
              <strong>{Math.round((1000 * a) / b) / 10}%</strong>
            ) : (
              <b className={s.unavailable}>不可计算</b>
            )}
            <small>
              {a} / {b}
            </small>
          </div>
          <div className={s.track} aria-hidden="true">
            <i style={{ width: (b ? (100 * a) / b : 0) + '%' }} />
          </div>
        </div>
      ))}
    </div>
  )
}

export function Pager({
  offset,
  size,
  more,
  change,
}: {
  offset: number
  size: number
  more: boolean
  change: (offset: number) => void
}) {
  if (!offset && !more) return null
  return (
    <div className={s.row}>
      <button disabled={!offset} onClick={() => change(Math.max(0, offset - size))}>
        上一页
      </button>
      <span className={s.muted}>第 {1 + offset / size} 页</span>
      <button disabled={!more} onClick={() => change(offset + size)}>
        下一页
      </button>
    </div>
  )
}
