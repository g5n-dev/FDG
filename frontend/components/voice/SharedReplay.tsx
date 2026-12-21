'use client'
import { useEffect } from 'react'
import { ShieldCheck, Clock3, LockKeyhole, Star } from 'lucide-react'
import type { Api } from '../../lib/types'
import { Pending, time, useResource } from '../evidence/shared'
import { display, target, result, tone, type Metric, type State, type Issue } from './model'
import s from './ReplayViews.module.css'

type View = {
  summary: {
    calls: number
    turns: number
    known: number
    correct: number
    accuracy: number | null
    candidate_accuracy: number | null
    fixed: number
    regressed: number
    risk_calls: number
    risk_rate: number | null
    issues?: Record<Issue, number>
    north_star: Metric
    contract_verdict: State
  }
  expires_at: string
  finished_at: string
  stale: boolean
  verdict: State
  baseline_source: 'parent_candidate' | 'active'
  min_labeled: number
  rule_version: number
  checks: string[]
}
const names = { late: '响应超时', silence: '长静默', overlap: '坐席抢话', unanswered: '未见回复' }

export default function SharedReplay({ api, path }: { api: Api; path: string }) {
  const response = useResource<View>(api, path)
  const view = response.data
  const reload = response.reload
  useEffect(() => {
    if (!view) return
    const timer = window.setTimeout(
      reload,
      Math.max(1000, Math.min(60000, Date.parse(view.expires_at) - Date.now())),
    )
    return () => window.clearTimeout(timer)
  }, [view, reload])
  if (!view)
    return (
      <div className="panel">
        <Pending {...response} />
      </div>
    )
  const c = view.summary,
    m = c.north_star
  return (
    <div className={s.section}>
      <header className={s.head}>
        <div>
          <h1>评测结果看板</h1>
          <p>
            沙盒回放 ·{' '}
            {view.baseline_source === 'parent_candidate' ? '父任务候选' : '规则 v' + view.rule_version} ·{' '}
            {time(view.finished_at)}
          </p>
        </div>
        <span className="badge gray">
          <LockKeyhole size={14} />
          仅授权成员可读
        </span>
      </header>
      <section className={'panel ' + s.section}>
        <div className={s.head}>
          <h2>
            <ShieldCheck />
            本次评测
          </h2>
          <span className={tone(view.verdict)}>
            {view.verdict === 'pass' ? '通过' : view.verdict === 'fail' ? '未通过' : '证据不足'}
          </span>
        </div>
        <div className={s.cards}>
          <div>
            通话样本<b>{c.calls} 通</b>
          </div>
          <div>
            客户轮次<b>{c.turns} 轮</b>
          </div>
          {view.checks.includes('intent') && (
            <>
              <div>
                已标注轮次<b>{c.known} 轮</b>
                <small>最低要求 {view.min_labeled} 轮</small>
              </div>
              <div>
                基线意图准确率<b>{display(c.accuracy, '%')}</b>
              </div>
            </>
          )}
          {c.risk_rate != null && (
            <div>
              时间异常占比<b>{display(c.risk_rate, '%')}</b>
              <small>共 {c.risk_calls} 通</small>
            </div>
          )}
          {c.candidate_accuracy != null && (
            <div>
              候选准确率<b>{display(c.candidate_accuracy, '%')}</b>
              <small>
                修复 {c.fixed} · 退化 {c.regressed}
              </small>
            </div>
          )}
        </div>
        {c.issues && c.risk_rate != null && (
          <>
            <h2>
              <Clock3 />
              时间异常分布
            </h2>
            {(Object.keys(names) as Issue[]).map((k) => (
              <div className={s.bar} key={k}>
                <span>{names[k]}</span>
                <progress max={c.calls} value={c.issues![k]} />
                <b>{c.issues![k]} 通</b>
              </div>
            ))}
            <small>每类按通话去重，同一通可命中多个异常。</small>
          </>
        )}
      </section>
      <section className={'panel ' + s.section}>
        <div className={s.head}>
          <h2>
            <Star />
            冻结时的合同北极星
          </h2>
          <span className={tone(c.contract_verdict)}>合同{result(c.contract_verdict)}</span>
        </div>
        <p>
          {m.label}　<b>{display(m.value, m.unit)}</b>　目标 {target(m)}　可判 {m.known} / {m.total} 通
        </p>
        <small>
          北极星按全合同原始证据计算。{view.stale ? '数据或规则已更新，本页保留回放快照。' : ''}看板有效至{' '}
          {time(view.expires_at)}。
        </small>
      </section>
    </div>
  )
}
