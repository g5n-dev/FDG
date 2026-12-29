import { dispositionLabel, retryStatus } from '../../../web/opt_intent.js'

export const base = '/api/optimization'
export const states: Record<string, string> = {
  ready: '待搜索',
  candidate: '待独立验收',
  approval: '待审批',
  approved: '已批准',
  staged: '待核实版本',
  reconcile: '待核实',
  stopped: '已停止',
  handoff: '待人工交接',
  stable: '无需变更',
  review: '待复核',
  rejected: '已驳回',
  restored: '基线已恢复',
  pending_promotion: '待复核提案',
}
export const statuses = { PENDING: '待确认', CONFIRMED: '已确认', REJECTED: '已拒绝' }
export const actions: Record<string, string> = {
  create: '冻结样本与配置',
  automate: '启动后台迭代',
  auto_step: '后台搜索一轮',
  auto_gate: '后台独立验收',
  auto_failed: '后台执行失败',
  stop: '停止任务',
  step: '手动搜索一轮',
  search: '执行搜索',
  gate: '独立验收',
  approve: '批准',
  reject: '驳回',
  stage: '零流量暂存',
  verify: '核实版本',
  feed: '接收实验请求',
  finish: '结束观察',
  expiry: '租约到期',
  drift: '实验依据变化止流',
}
type Status = keyof typeof statuses
type Job = {
  status: 'queued' | 'running' | 'completed' | 'cancelled' | 'failed'
  message: string
  auto_gate: boolean
  requested_by: string
  updated_at: string
}
export type Sample = {
  selection_key: string
  response: string
  id: string
  title: string
  request_id: string
  source: string
  source_target: string
  source_environment: string
  status: Status | null
  observed_verdict?: 'false_claim' | 'valid' | 'lost' | 'withheld' | 'unknown'
  revision: number
}
export type Flow = { id: string; name: string; revision: number; nodes: { use: string }[] }
type IntentSummary = {
  total: number
  flagged: number
  flagged_rounds: number[]
  pending?: number
  repairs?: {
    round: number
    candidate: number
    by_round: number
    by_candidate: number
    removed: Status[]
    before: number
    after: number
  }[]
}
export type Summary = {
  id: string
  name: string
  state: string
  traffic_verified?: boolean
  eligibility?: 'current' | 'expired' | 'stale' | 'unverified' | 'superseded'
  disposition?: string
  storage_retry?: { attempts: number; next_at: string; review_only?: boolean }
  updated_at: string
  automation: Job | null
  intent_summary?: IntentSummary
}
export type Catalog = { runs: Summary[]; samples: Sample[] }
type Score = { known: number; unknown: number; false_claims: number; valid_confirmations: number }
type Candidate = {
  allow: Status[]
  qualified: boolean
  score: Score
  issues?: { code: string; message: string }[]
}
export interface Run extends Omit<Summary, 'name'> {
  version: number
  restricted?: boolean
  observed?: Score
  historical_check?: {
    passed: boolean
    fixed: number
    introduced: number
    lost_confirmations: number
    reason: string
  }
  objective_review?: { current: boolean; rules: Record<string, number> }
  objective_checks?: {
    rule_revision: number
    sample_id: string
    gold_version: number
    turn: number
    field: string
    stage: string
    result: string
  }[]
  source_scopes?: {
    target_id: string
    environment: string
    count: number
    observed?: Score
    baseline?: Score
    sample_ids?: string[]
  }[]
  config: {
    compare_only?: boolean
    objective?: string
    name: string
    max_rounds: number
    max_minutes: number
    max_replays: number
    max_errors: number
  }
  rounds: { round: number; used: number; candidates: Candidate[] }[]
  baseline: Score
  used: number
  reason?: string
  leader?: Candidate
  winner?: Candidate
  gate?: {
    passed: boolean
    total: number
    revision: string
    false_claims: number
    valid_confirmations: number
  }
  evidence_requests: { sample_id: string; request_id: string; need: string }[]
  history: {
    version: number
    action: string
    actor: string
    at: string
    detail: { note?: string; round: number; replays: number }
  }[]
  intent_check?: IntentSummary & {
    items: {
      round: number
      candidate: number
      status: string
      issues: { code: string; message: string }[]
      evidence?: { id: string; status: Status; verdict: string }[]
    }[]
  }
}
export const active = (r: Summary | Run) =>
  r.automation?.status === 'queued' || r.automation?.status === 'running'

// The stored run stays running while the target is being reconciled. Only the
// latest read-back can confirm traffic, even when the run version is unchanged.
export function trafficStatus(r: Summary | Run) {
  if (r.state !== 'running' || active(r)) return
  return r.traffic_verified === true
    ? { label: '分流中', message: '已核实目标回执，可在审批与实验页查看观测记录。' }
    : { label: '回执待核对', message: '无法确认当前分流，请在审批与实验页重新核对目标。' }
}

export function approvalIssue(r: Summary | Run) {
  if (r.state !== 'approval' || r.eligibility === 'current') return
  if (r.eligibility === 'superseded') return '已生成后继快照'
  return r.eligibility === 'expired'
    ? '审批已过期'
    : r.eligibility === 'stale'
      ? '审批依据变化'
      : '审批待核实'
}

export function label(r: Summary | Run) {
  const retry = retryStatus(r)
  if (retry) return retry.label
  if (active(r)) return r.automation?.status === 'queued' ? '已排队' : '后台运行中'
  return approvalIssue(r) ?? dispositionLabel(r) ?? trafficStatus(r)?.label ?? states[r.state] ?? r.state
}
