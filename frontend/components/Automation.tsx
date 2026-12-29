import { PageHeader } from './ui/PageHeader'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  Check,
  CircleAlert,
  CircleCheck,
  Clock3,
  History,
  LoaderCircle,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  Square,
  Workflow,
} from 'lucide-react'
import type { PageProps } from '../lib/types'
import { ApiError, describe } from '../lib/api'
import { Pending, time } from './evidence/shared'
import {
  active,
  actions,
  approvalIssue,
  base,
  label,
  statuses,
  trafficStatus,
  type Run,
} from './automation/model'
import {
  intentOutcome,
  intentRepair,
  intentSummary,
  dateObjective,
  dateNote,
  dateVerdict,
  dispositionLabel,
  retryStatus,
  verifiedRun,
  historicalLabel,
  historicalSummary,
} from '../../web/opt_intent.js'
import Setup from './automation/Setup'
import RunQuestions from './automation/RunQuestions'
import s from './automation/automation.module.css'

function Progress({ r }: { r: Run }) {
  const waiting = active(r)
  const phases = [
    ['冻结开发集', true],
    ['候选与回放', Boolean(r.winner)],
    ['独立验收', verifiedRun(r)],
    [
      '业务审批',
      Boolean(
        verifiedRun(r) &&
        ['approved', 'staged', 'running', 'restored', 'pending_promotion'].includes(r.state),
      ),
    ],
  ] as const
  return (
    <div className={s.track}>
      {phases.map(([name, done], i) => {
        const current =
          !done &&
          !r.storage_retry?.review_only &&
          phases[i - 1]?.[1] &&
          (waiting || ['ready', 'candidate', 'approval'].includes(r.state))
        return (
          <div key={name} className={done ? s.done : current ? s.current : ''}>
            <span>{done ? <Check size={14} /> : i + 1}</span>
            {name}
          </div>
        )
      })}
    </div>
  )
}

function Results({ r }: { r: Run }) {
  const [onlyFlagged, setOnlyFlagged] = useState(false)
  const report = r.intent_check
  const after = r.leader?.score
  const baseline = r.baseline
  const gate = r.gate
  const history = r.historical_check
  if (r.config.compare_only)
    return (
      <section className="panel stack" data-source-scopes>
        <h2>按来源核对 · 仅供比较</h2>
        <p className="muted">如需调优，请按来源分别新建任务并核对所选样本。</p>
        {r.source_scopes?.map((scope, i) => (
          <div key={i} className={s.record}>
            <div>
              <b>
                {scope.target_id} / {scope.environment || '未声明'} · {scope.count} 条
              </b>
              {scope.observed && (
                <small>
                  历史原话误报 / 可判　{scope.observed.false_claims} / {scope.observed.known}
                </small>
              )}
              {scope.baseline && (
                <small>
                  模拟基线误报 / 可判　{scope.baseline.false_claims} / {scope.baseline.known}
                </small>
              )}
            </div>
            {!!scope.sample_ids?.length && (
              <a href={'#optimization/split/' + r.id + '/' + i}>按此来源新建</a>
            )}
          </div>
        ))}
      </section>
    )
  if (r.config.objective === dateObjective)
    return (
      <section className="panel stack" data-objective>
        <h2>日期与时刻继承 · 人工交接</h2>
        <p className="muted">{dateNote}</p>
        {r.objective_review && !r.objective_review.current && (
          <p role="alert">交接依据已变化，以下仅供历史核对。请返回原问题单或复用配置重新冻结。</p>
        )}
        {r.evidence_requests?.length > 0 && <a href={'#optimization/' + r.id}>查看交接清单</a>}
        {r.objective_checks?.length ? (
          r.objective_checks.map((x, i) => (
            <a
              key={i}
              className={s.record}
              href={'#samples/' + encodeURIComponent(x.sample_id) + '/evaluate/' + x.gold_version}
            >
              <div>
                <b>
                  {x.sample_id} · {x.field}
                </b>
                <small>
                  金标 v{x.gold_version} · 第 {x.turn} 轮 · {x.stage} · {x.field}规则 v{x.rule_revision}
                  {r.objective_review &&
                    r.objective_review.rules[x.field] !== x.rule_revision &&
                    ' → v' + r.objective_review.rules[x.field]}
                </small>
              </div>
              <span className={'badge ' + (x.result === 'pass' ? 'good' : 'warn')}>
                {dateVerdict(x.result)}
              </span>
              <ArrowRight size={15} />
            </a>
          ))
        ) : (
          <p className="muted">当前没有可展示的逐轮判定。</p>
        )}
      </section>
    )
  return (
    <>
      <section className="panel stack">
        <div className={s.heading}>
          <h2>
            <Workflow size={17} />
            开发集回放
          </h2>
          <a href={'#optimization/' + r.id}>
            沙盒与节点记录
            <ArrowRight size={14} />
          </a>
        </div>
        <p data-objective>调优目标 · 减少未确认即承诺成功的误报</p>
        <div className={s.metrics}>
          <div data-observed>
            <small>历史原话误报 / 可判</small>
            <b>{r.observed ? r.observed.false_claims + ' / ' + r.observed.known : '—'}</b>
            <small>{r.observed ? '待核实 ' + r.observed.unknown + ' 笔' : '未保存原话判定'}</small>
          </div>
          <div data-simulation>
            <small>模拟基线误报 / 可判</small>
            <b>
              {baseline.false_claims} / {baseline.known}
            </b>
            <small>R-17 v18 规则回放</small>
          </div>
          <div data-candidate>
            <small>候选误报 / 可判</small>
            <b>{after ? after.false_claims + ' / ' + after.known : '—'}</b>
            <small>
              模拟变化　
              <span>
                {baseline.false_claims} → {after?.false_claims ?? '—'}
              </span>
            </small>
          </div>
          <div>
            <small>保留正确确认</small>
            <b>
              {after?.valid_confirmations ?? '—'} / {baseline.valid_confirmations}
            </b>
          </div>
        </div>
        <p className="muted">
          已执行 {r.rounds.length} / {r.config.max_rounds} 轮，回放用量{' '}
          <b>
            {r.used} / {r.config.max_replays}
          </b>{' '}
          条，回放缺证 {baseline.unknown} 条。开发集允许剩余 {r.config.max_errors} 条误报，搜索时限{' '}
          {r.config.max_minutes} 分钟。
        </p>
        {(history || gate) && (
          <div data-historical-check className={s.message}>
            <div>
              <b>{historicalLabel(history)}</b>
              <small>{historicalSummary(history)}</small>
              {history?.reason && history.reason !== r.reason && <small>{history.reason}</small>}
            </div>
          </div>
        )}
        {r.rounds.length > 0 && report && (
          <section className="opt-intent" data-intent-report aria-label="迭代意图检测">
            <div className={s.heading}>
              <h3>迭代意图检测</h3>
              <label className="opt-check">
                <input
                  type="checkbox"
                  data-intent-only
                  disabled={!report.flagged}
                  checked={onlyFlagged}
                  onChange={(e) => setOnlyFlagged(e.target.checked)}
                />
                只看未达标候选
              </label>
            </div>
            <p>{intentSummary(report)}</p>
            <div className="table-wrap">
              <table className={s.intentTable}>
                <thead>
                  <tr>
                    <th>轮次 / 候选</th>
                    <th>允许回复成功的状态</th>
                    <th>误报</th>
                    <th>正确确认</th>
                    <th>开发条件与证据</th>
                  </tr>
                </thead>
                <tbody>
                  {r.rounds.flatMap((step) =>
                    step.candidates.map((c, i) => {
                      const check = report.items.find(
                        (item) => item.round === step.round && item.candidate === i + 1,
                      )
                      if (!check || (onlyFlagged && !check.issues.length)) return null
                      const [outcome, tone] = intentOutcome(check.status)
                      const repair = intentRepair(report, check, statuses)
                      const examples =
                        check.evidence?.map(
                          (x) =>
                            (x.verdict === 'lost' ? '漏报 ' : '误报 ') +
                            x.id +
                            '（' +
                            statuses[x.status] +
                            '）',
                        ) || []
                      return (
                        <tr key={step.round + '-' + i} data-intent-row>
                          <td>
                            R{step.round} · {i + 1}
                          </td>
                          <td data-label="允许成功">
                            {c.allow.map((x) => statuses[x]).join('、') || '全部拒绝'}
                          </td>
                          <td data-label="误报">{c.score.false_claims}</td>
                          <td data-label="正确确认">{c.score.valid_confirmations}</td>
                          <td>
                            <span className={'badge ' + (repair ? 'gray' : tone)}>{outcome}</span>
                            {check.issues.map((issue) => (
                              <small key={issue.code}>
                                {repair && '原判 · '}
                                {issue.message}
                              </small>
                            ))}
                            {examples.length > 0 && (
                              <small>开发集 · {examples.slice(0, 3).join('、')}</small>
                            )}
                            {examples.length > 3 && (
                              <details>
                                <summary>其余 {examples.length - 3} 笔</summary>
                                <small>{examples.slice(3).join('、')}</small>
                              </details>
                            )}
                            {repair && <div data-intent-repair>{repair}</div>}
                          </td>
                        </tr>
                      )
                    }),
                  )}
                </tbody>
              </table>
            </div>
          </section>
        )}
        {r.evidence_requests?.length > 0 && (
          <details>
            <summary>补证清单 · {r.evidence_requests.length} 条</summary>
            {r.evidence_requests.map((x) => (
              <div key={x.sample_id} className={s.record}>
                <span>
                  {x.sample_id} · {x.request_id}
                </span>
                <small>{x.need}</small>
              </div>
            ))}
            <a href={'#optimization/' + r.id}>前往沙盒下载清单</a>
          </details>
        )}
      </section>
      {gate && (
        <section className="panel stack">
          <div className={s.heading}>
            <h2>
              <ShieldCheck size={17} />
              独立验收 · {gate.revision}
            </h2>
            <span className={'badge ' + (verifiedRun(r) ? 'good' : 'warn')}>
              {verifiedRun(r) ? '验收通过' : gate.passed ? '仅模拟通过' : '验收未通过'}
            </span>
          </div>
          <div className={s.metrics}>
            <div>
              <small>非确认误报</small>
              <b>{gate.false_claims} / 80</b>
            </div>
            <div>
              <small>保留正确确认</small>
              <b>{gate.valid_confirmations} / 120</b>
            </div>
            <div>
              <small>合成验收用例</small>
              <b>{gate.total} 条</b>
            </div>
          </div>
          <small>验收仅验证隔离环境内的回复规则，业务审批和实验由人工单独执行。</small>
        </section>
      )}
    </>
  )
}
function matchesRun(data: Run, id: string, version: number) {
  return (
    data?.id === id &&
    Number.isSafeInteger(data.version) &&
    data.version >= version &&
    data.version > 0 &&
    data.history?.[0]?.version === data.version &&
    typeof data.config?.name === 'string'
  )
}

function Monitor({ id, api }: PageProps & { id: string }) {
  const [run, setRun] = useState<Run>()
  const [error, setError] = useState('')
  const [readError, setReadError] = useState('')
  const [gate, setGate] = useState(true)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [questionDraft, setQuestionDraft] = useState('')
  const [revision, reload] = useState(0)
  const writing = useRef(false)
  const reading = useRef<AbortController | null>(null)
  const latest = useRef(0)
  const uncertain = useRef<'stop' | 'automate' | null>(null)
  const path = base + '/' + encodeURIComponent(id)
  const recheck = useCallback(() => {
    reading.current?.abort()
    setRun(undefined)
    setReadError('')
    setConfirm(false)
    reload((n) => n + 1)
  }, [])
  useEffect(() => {
    // A completed worker can still be stopped or lose access in another tab.
    // Tabbing out of the last control and back must not eat a focused retry.
    if (!readError) window.addEventListener('focus', recheck)
    window.addEventListener('online', recheck)
    document.addEventListener('visibilitychange', recheck)
    return () => {
      window.removeEventListener('focus', recheck)
      window.removeEventListener('online', recheck)
      document.removeEventListener('visibilitychange', recheck)
    }
  }, [recheck, readError])
  useEffect(() => {
    if (busy || document.hidden) return
    let timer: number
    let retryMs = 1000
    const controller = new AbortController()
    reading.current = controller
    async function poll() {
      const deadline = new AbortController()
      const timeout = window.setTimeout(() => deadline.abort(), 15000)
      try {
        const signal = AbortSignal.any([controller.signal, deadline.signal])
        const data = await api<Run>(path, { signal })
        signal.throwIfAborted()
        if (writing.current) return
        if (!matchesRun(data, id, latest.current)) {
          setRun(undefined)
          setReadError('任务编号或版本不一致，请重新核对当前任务。')
          return
        }
        latest.current = data.version
        if (uncertain.current) {
          const stopped = uncertain.current === 'stop' && data.state === 'stopped'
          setError(stopped ? '' : '上次操作结果未确认。已重新读取当前任务，请先核对运行记录。')
          uncertain.current = null
        }
        retryMs = 1000
        setReadError('')
        setRun(data)
        if (active(data)) timer = window.setTimeout(poll, 850)
      } catch (e) {
        if (controller.signal.aborted) return
        setRun(undefined)
        setConfirm(false)
        if (deadline.signal.aborted) {
          setReadError('核对任务状态超时。重试只读取当前任务，不会重复提交。')
          return
        }
        const retry = !(e instanceof ApiError) || e.status === 429 || e.status >= 500
        setReadError(describe(e) + (retry ? ' 正在自动重连。' : ''))
        if (retry) {
          timer = window.setTimeout(poll, retryMs)
          retryMs = Math.min(15000, retryMs * 2)
        }
      } finally {
        window.clearTimeout(timeout)
      }
    }
    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [api, path, id, busy, revision])
  if (!run)
    return (
      <section className={'panel ' + s.pending}>
        <small>任务 {id}</small>
        {readError ? (
          <Pending error={readError} reload={recheck} />
        ) : (
          <p role="status">
            <LoaderCircle size={17} className="spin" />
            {busy ? '正在等待操作回执…' : '正在核对最新任务状态…'}
          </p>
        )}
      </section>
    )
  const r = run
  const inProgress = active(r)
  const canStart = !inProgress && !r.restricted && ['ready', 'candidate'].includes(r.state)
  const stop = inProgress || ['ready', 'candidate', 'approval'].includes(r.state)
  async function act(action: 'stop' | 'automate') {
    if (writing.current || reading.current?.signal.aborted) return
    writing.current = true
    reading.current?.abort()
    setError('')
    setConfirm(false)
    setBusy(true)
    setRun(undefined)
    const deadline = new AbortController()
    const timeout = window.setTimeout(() => deadline.abort(), 15000)
    try {
      const body =
        action === 'stop'
          ? { version: r.version, note: 'FDE 从自动迭代页停止任务' }
          : { version: r.version, auto_gate: r.state === 'candidate' || gate }
      const data = await api<Run>(path + '/' + action, { method: 'POST', body, signal: deadline.signal })
      // Never display an acknowledgement as the new snapshot. Only advance
      // the version floor, then reconcile with a read of the original run.
      if (matchesRun(data, id, r.version + 1)) latest.current = data.version
      else uncertain.current = action
    } catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) setError(describe(e))
      else uncertain.current = action
    } finally {
      window.clearTimeout(timeout)
      writing.current = false
      setBusy(false)
      recheck()
    }
  }
  return (
    <div className="stack">
      <section className="panel stack">
        <div className={s.heading}>
          <div>
            <small>
              {r.id} · v{r.version}
            </small>
            <h2>{r.config.name}</h2>
          </div>
          <div className="row">
            <span
              role="status"
              className={
                'badge ' +
                (inProgress
                  ? r.storage_retry
                    ? 'warn'
                    : ''
                  : r.state === 'approval' && !approvalIssue(r) && verifiedRun(r)
                    ? 'good'
                    : 'gray')
              }
            >
              {inProgress ? (
                <LoaderCircle size={14} className="spin" />
              ) : r.state === 'approval' && !approvalIssue(r) && verifiedRun(r) ? (
                <CircleCheck size={14} />
              ) : (
                <Clock3 size={14} />
              )}
              {label(r)}
            </span>
            <button onClick={recheck} disabled={busy}>
              <RefreshCw size={14} />
              核对状态
            </button>
            {stop && !confirm && (
              <button className="danger" onClick={() => setConfirm(true)} disabled={busy}>
                <Square size={13} />
                停止任务
              </button>
            )}
          </div>
        </div>
        {confirm && stop && (
          <div className="wb-callout warn spread">
            <span>
              {r.storage_retry?.review_only
                ? '停止后保留历史记录，并取消补写本次复核回执。'
                : '停止后保留历史记录，本次搜索无法继续。'}
            </span>
            <div className="row">
              <button onClick={() => setConfirm(false)}>取消</button>
              <button className="danger" disabled={busy} onClick={() => act('stop')}>
                确认停止
              </button>
            </div>
          </div>
        )}
        {r.restricted ? (
          <p className="wb-callout warn">
            当前无法查看运行数据。请核对来源授权和样本留出范围，再使用可见样本新建任务。
          </p>
        ) : (
          <>
            {!r.config.compare_only &&
              r.source_scopes?.map((x, i) => (
                <small key={i}>
                  来源实例 {x.target_id} · 环境 {x.environment || '未声明'} · {x.count} 条
                </small>
              ))}
            {!r.config.compare_only && r.config.objective !== dateObjective && <Progress r={r} />}
            <div className={r.storage_retry ? 'wb-callout warn spread' : s.message}>
              <div>
                <b>
                  {r.state === 'approval' && !approvalIssue(r) && verifiedRun(r)
                    ? '独立验收通过，等待业务审批人确认'
                    : approvalIssue(r) ||
                      dispositionLabel(r) ||
                      retryStatus(r)?.message ||
                      trafficStatus(r)?.message ||
                      r.reason ||
                      (inProgress || ['ready', 'candidate', 'review'].includes(r.state)
                        ? r.automation?.message
                        : null) ||
                      label(r)}
                </b>
                {inProgress && !r.storage_retry && (
                  <small>由服务端继续执行。可以离开此页，稍后从最近任务查看结果。</small>
                )}
                {r.state === 'approval' && !approvalIssue(r) && verifiedRun(r) && (
                  <small>当前没有自动分流，审批人须在独立账号下核对计划。</small>
                )}
              </div>
              {!r.config.compare_only &&
                (approvalIssue(r) ||
                  r.evidence_requests?.length > 0 ||
                  ['handoff', 'review', 'reconcile'].includes(r.state)) && (
                  <a className="btn" href={'#delivery/work/' + encodeURIComponent(r.id)}>
                    查看交付待办
                  </a>
                )}
              {r.state === 'pending_promotion' && (
                <a className="btn" href={'#delivery/proposal/' + encodeURIComponent(r.id)}>
                  提案处置与外部回执
                </a>
              )}
              {verifiedRun(r) && (
                <a className="btn primary" href={'#experiments/' + r.id}>
                  查看审批与实验
                  <ArrowRight size={15} />
                </a>
              )}
            </div>
            {canStart && (
              <div className="row">
                {r.state === 'ready' && (
                  <label>
                    <input type="checkbox" checked={gate} onChange={(e) => setGate(e.target.checked)} />{' '}
                    达标后自动提交一次独立验收
                  </label>
                )}
                <button className="primary" onClick={() => act('automate')} disabled={busy}>
                  <Play size={14} />
                  {r.state === 'candidate' ? '提交一次独立验收' : '启动后台迭代'}
                </button>
              </div>
            )}
          </>
        )}
        {error && (
          <div role="alert" className="err spread">
            <span>
              <CircleAlert size={14} /> {error}
            </span>
            <button
              onClick={() => {
                setError('')
                recheck()
              }}
            >
              刷新状态
            </button>
          </div>
        )}
      </section>
      {!r.restricted && !readError && (
        <RunQuestions run={r} text={questionDraft} setText={setQuestionDraft} />
      )}
      {!r.restricted && <Results r={r} />}
      <section className="panel">
        <div className={s.heading}>
          <h2>
            <History size={17} />
            运行记录
          </h2>
          <small>最近 {r.history.length} 次变更</small>
        </div>
        {r.history.map((item) => (
          <div className={s.record} key={item.version}>
            <div>
              <b>
                v{item.version} · {actions[item.action] || item.action}
              </b>
              <small>
                {item.detail.note || '已记录'} · {item.actor}
              </small>
            </div>
            <small>{time(item.at)}</small>
          </div>
        ))}
      </section>
    </div>
  )
}
export default function Automation(props: PageProps) {
  const id = props.hash.split('/')[1]
  return (
    <div className={id ? s.page + ' ' + s.monitor : s.page}>
      <PageHeader
        title="自动迭代"
        description={id ? '核对当前版本、回放结果和运行记录。' : '选择调优目标，核对原始证据和可执行范围。'}
        actions={
          id ? (
            <a href="#automation" className="btn primary">
              <Plus size={16} />
              新建迭代
            </a>
          ) : (
            <a className="btn" href="#optimization">
              手动调优
              <ArrowRight size={15} />
            </a>
          )
        }
      />
      {id ? <Monitor key={id} id={id} {...props} /> : <Setup {...props} />}
    </div>
  )
}
