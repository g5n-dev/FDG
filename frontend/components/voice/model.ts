import type { WorkspaceProps } from '../../lib/types'

export type Goal = { key: string; threshold: number }
export type Rule = { intent: string; keywords: string[] }
export type State = 'pass' | 'fail' | 'unknown'
export type Definition = {
  key: string
  label: string
  unit: '%' | 'ms'
  op: 'gte' | 'lte'
  definition: string
}
export type Metric = Goal &
  Definition & {
    known: number
    total: number
    value: number | null
    gap: number | null
    numerator: number | null
    status: State
  }
export type Report = { total: number; north_star: Metric; guards: Metric[]; verdict: State }
export type DemoKind = 'service' | 'qa'
export type Issue = 'late' | 'silence' | 'overlap' | 'unanswered'
export type Project = {
  demo_kind?: DemoKind | null
  project_id: string
  name: string
  contract_no: string
  version: number
  demo: boolean
}
export type Contract = Project & {
  clause: string
  start_date: string
  end_date: string
  actor: string
  created_at: string
  min_calls: number
  min_coverage: number
  north_star: Goal
  guards: Goal[]
  response_limit_ms: number
  silence_limit_ms: number
  interruption_limit: number
}
export type Projects = { items: Project[]; metrics: Definition[] }
export type Board = {
  quality_counts: Record<Issue | 'all' | 'risk' | 'unlabeled', number>
  contract: Contract
  versions: { version: number; contract_no: string; start_date: string; end_date: string }[]
  report: Report
  measured_at: string
}
export type Context = WorkspaceProps & { board: Board; projects: Projects; path: string; link: string }
export const base = '/api/voice/projects'
export const display = (n: number | null, unit = '') =>
  n === null
    ? '—'
    : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(n) +
      (unit === 'ms' ? ' ms' : unit)
export const target = (m: Metric) => (m.op === 'gte' ? '≥ ' : '≤ ') + display(m.threshold, m.unit)
export function result(state: State) {
  return { pass: '达标', fail: '未达标', unknown: '证据不足' }[state]
}
export const tone = (state: State) => 'badge ' + { pass: 'good', fail: 'bad', unknown: 'warn' }[state]
export const route = (p: Project) => 'voice/' + p.project_id + '/' + p.version
export type Score = {
  total: number
  known: number
  correct: number
  detected: number
  accuracy: number | null
  precision: number | null
  f1: number | null
}
export type IntentInfo = {
  revision: number
  rules: Rule[]
  intents: string[]
  score: Score
  errors: { id: string; title: string; expected: string; intent: string }[]
  history: { revision: number; actor: string; created_at: string; rules: Rule[] }[]
}
