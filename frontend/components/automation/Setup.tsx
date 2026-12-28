import { useRef, useState, type FormEvent } from 'react'
import {
  ArrowRight,
  ChevronRight,
  ClipboardCheck,
  Database,
  Play,
  Settings2,
  ShieldCheck,
  Workflow,
} from 'lucide-react'
import type { PageProps } from '../../lib/types'
import { ApiError, describe } from '../../lib/api'
import {
  intentSummary,
  dateObjective,
  successObjective,
  dateNote,
  successNote,
  dateTitle,
  successTitle,
} from '../../../web/opt_intent.js'
import { Pending, Pager, time, useResource } from '../evidence/shared'
import { base, label, statuses, type Catalog, type Flow, type Sample } from './model'
import { useCreation } from './useCreation'
import PlanningChat from './PlanningChat'
import { limits, type Draft, type Evidence } from './planner'
import s from './automation.module.css'

const defaults: Draft = {
  objective: successObjective,
  max_rounds: 3,
  max_candidates: 2,
  max_replays: 2000,
  max_minutes: 20,
  max_errors: 0,
  strategy: 'incremental',
  auto_gate: true,
}

// Historical claims can be impossible to locate even when a status is known.
// Never treat a simulated baseline mistake as a real customer-facing error.
function evidenceFor(chosen: Sample[], compare: boolean, customFlow: boolean): Evidence {
  const mistakes = new Set<Sample['status']>()
  const evidence = {
    total: chosen.length,
    known: 0,
    replayable: 0,
    falseClaims: 0,
    validConfirmations: 0,
    unknown: 0,
    compare,
    customFlow,
  }
  for (const { status, observed_verdict: verdict } of chosen) {
    if (status) evidence.replayable++
    if (status === 'PENDING' || status === 'REJECTED') mistakes.add(status)
    if (!verdict || verdict === 'unknown') {
      evidence.unknown++
      continue
    }
    evidence.known++
    if (verdict === 'false_claim') evidence.falseClaims++
    if (verdict === 'valid') evidence.validConfirmations++
  }
  return { ...evidence, mistakeKinds: mistakes.size }
}
const experiment = [
  ['pct', '每组分流（%）', 5, 1, 50],
  ['min_users', '每组最少人数', 30, 10, 500],
  ['coverage_pct', '最低覆盖率（%）', 95, 80, 100],
  ['max_handoff_pct', '转人工上限（%）', 10, 0, 20],
  ['duration_minutes', '最长观察（分钟）', 60, 1, 2880],
] as const
const pageSize = 25
function identity(x: Sample) {
  return JSON.stringify([x.source_target, x.source_environment, x.request_id])
}
function choose(samples: Sample[]) {
  const requests = new Set<string>()
  const selected = new Set<string>()
  for (const row of samples) {
    if (!requests.has(identity(row))) selected.add(row.id)
    requests.add(identity(row))
    if (selected.size === 500) break
  }
  return selected
}
type PlanCatalog = { saved: Flow[]; disabled_workflow_ids?: string[] }

function Form({ catalog, plans, api, go, user }: PageProps & { catalog: Catalog; plans: PlanCatalog }) {
  const flows = plans.saved
  const disabled = new Set(plans.disabled_workflow_ids)
  const { runs } = catalog
  const [samples, setSamples] = useState(catalog.samples)
  const [changed, setChanged] = useState(false)
  const [source, setSource] = useState(samples[0]?.source || '')
  const [compare, setCompare] = useState(false)
  const scope = compare ? samples : samples.filter((x) => x.source === source)
  const [selected, setSelected] = useState(() => choose(scope))
  const [offset, setOffset] = useState(0)
  const [q, setQ] = useState('')
  const [flow, setFlow] = useState('')
  const [draft, setDraft] = useState<Draft>(defaults)
  const { objective, auto_gate: gate } = draft
  const [customName, setCustomName] = useState<string | null>(null)
  const date = objective === dateObjective
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [recent, setRecent] = useState(5)
  const creation = useCreation({ api, go, user })
  const blocked = creation.phase !== 'ready' && creation.phase !== 'missing'
  const sending = useRef(false)
  const chosen = scope.filter((x) => selected.has(x.id))
  const versions = new Map<string, number>()
  for (const sample of samples) {
    const key = identity(sample)
    versions.set(key, (versions.get(key) ?? 0) + 1)
  }
  const planningScope = JSON.stringify([source, compare, flow, chosen.map((s) => [s.id, s.selection_key])])
  const evidence = evidenceFor(chosen, compare, Boolean(flow))
  const known = evidence.replayable
  const manual = flows.find((x) => x.id === flow)?.nodes.some((n) => n.use === 'optimizer.rules@1')
  const visible = scope.filter((x) =>
    [x.title, x.id, x.request_id].join(' ').toLowerCase().includes(q.trim().toLowerCase()),
  )
  const page = visible.slice(offset, offset + pageSize)
  function toggle(row: Sample) {
    const next = new Set(selected)
    if (next.has(row.id)) next.delete(row.id)
    else {
      for (const item of chosen) if (identity(item) === identity(row)) next.delete(item.id)
      if (next.size >= 500) {
        setError('最多选择 500 条，请先取消一条。')
        return
      }
      next.add(row.id)
    }
    setError('')
    setSelected(next)
  }
  async function refreshSelection() {
    if (busy) return
    setBusy(true)
    try {
      const fresh = (await api<Catalog>(base)).samples
      const before = new Map(chosen.map((row) => [row.id, row.selection_key]))
      // Never replace a reviewed choice with the first version of the same request.
      setSelected(
        new Set(
          fresh
            .filter((row) => row.selection_key && before.get(row.id) === row.selection_key)
            .map((row) => row.id),
        ),
      )
      setSamples(fresh)
      if (!fresh.some((row) => row.source === source)) setSource(fresh[0]?.source ?? '')
      setOffset(0)
      setQ('')
      setChanged(false)
      setError('已取消勾选发生变化的样本。请核对最新版本和来源，再选择要冻结的样本。')
    } catch (error) {
      setError(describe(error))
    } finally {
      setBusy(false)
    }
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (sending.current || busy || blocked || changed || !chosen.length) return
    if (chosen.some((row) => !row.selection_key)) {
      setChanged(true)
      setError('无法核对样本版本，请刷新后重新选择。')
      return
    }
    const form = new FormData(e.currentTarget)
    const plan = {
      ...(compare ? { compare_only: true, objective: successObjective } : { objective }),
      name: form.get('name'),
      sample_ids: chosen.map((x) => x.id),
      sample_bindings: Object.fromEntries(chosen.map((x) => [x.id, x.selection_key])),
      ...(date || compare
        ? {}
        : {
            workflow_id: flow || null,
            observation_source: form.get('observation_source'),
            strategy: form.get('strategy') || 'incremental',
            ...Object.fromEntries([...limits, ...experiment].map(([k]) => [k, Number(form.get(k))])),
          }),
    }
    const autoGate = !compare && !date && gate
    sending.current = true
    setError('')
    setBusy(true)
    try {
      await creation.create(plan, autoGate)
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && error.message.includes('冻结依据已变化')) {
        setChanged(true)
      }
      setError(describe(error))
    } finally {
      sending.current = false
      setBusy(false)
    }
  }
  return (
    <>
      <PlanningChat
        key={planningScope}
        draft={draft}
        evidence={evidence}
        onApply={(next) => {
          setDraft(next)
          setError('')
        }}
      />
      <form className={s.setup} onSubmit={submit}>
        <section className={'panel ' + s.selection}>
          <div className={s.heading}>
            <h2>
              <Database size={17} />
              开发样本
            </h2>
            <a href="#connections">
              导入数据
              <ArrowRight size={14} />
            </a>
          </div>
          <label className={s.check}>
            <input
              type="checkbox"
              aria-label="跨来源只读比较"
              checked={compare}
              onChange={(e) => {
                setCompare(e.target.checked)
                if (!e.target.checked) {
                  setSelected(
                    new Set(
                      samples.filter((x) => x.source === source && selected.has(x.id)).map((x) => x.id),
                    ),
                  )
                }
                setOffset(0)
                setQ('')
              }}
            />
            <span>
              跨来源只读比较<small>按实例和环境分别核对。退出时仅保留原来源的选择。</small>
            </span>
          </label>
          <div className={s.filters}>
            <select
              aria-label="样本来源"
              disabled={compare}
              value={compare ? '' : source}
              onChange={(e) => {
                const next = e.target.value
                setSource(next)
                setSelected(choose(samples.filter((x) => x.source === next)))
                setOffset(0)
                setQ('')
              }}
            >
              {compare && <option value="">全部来源</option>}
              {Array.from(new Set(samples.map((x) => x.source))).map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
            <input
              type="search"
              aria-label="检索开发样本"
              value={q}
              onChange={(e) => {
                setQ(e.target.value)
                setOffset(0)
              }}
              placeholder="搜索样本、请求编号"
            />
          </div>
          <div className={s.heading}>
            <b>已选择 {selected.size} 条</b>
            <div className="row">
              <button
                className="ghost"
                type="button"
                disabled={!visible.length}
                onClick={() => setSelected(choose(visible))}
              >
                选择筛选结果
              </button>
              <button
                type="button"
                className="ghost"
                disabled={!selected.size}
                onClick={() => setSelected(new Set())}
              >
                清空
              </button>
            </div>
          </div>
          <div className={s.scroll}>
            {page.map((x) => (
              <label className={s.sample} key={x.id}>
                <input
                  type="checkbox"
                  data-scope-sample={x.id}
                  value={x.id}
                  checked={selected.has(x.id)}
                  onChange={() => toggle(x)}
                />
                <span>
                  <b>{x.title}</b>
                  <small>
                    {x.id} · {x.request_id} · v{x.revision}
                  </small>
                  {(versions.get(identity(x)) ?? 0) > 1 && (
                    <>
                      <small>批次 {x.source}</small>
                      <small>回复摘录 · {x.response || '原始回复缺失'}</small>
                    </>
                  )}
                  <small>
                    实例 {x.source_target || '未声明'} · 环境 {x.source_environment || '未声明'}
                  </small>
                </span>
                <span className={'badge ' + (x.status ? 'gray' : 'warn')}>
                  {x.status ? statuses[x.status] : '待补证'}
                </span>
              </label>
            ))}
            {!page.length && (
              <p className="empty">{samples.length ? '未找到匹配的样本。' : '请先导入开发样本。'}</p>
            )}
          </div>
          <Pager
            offset={offset}
            size={pageSize}
            more={offset + pageSize < visible.length}
            change={setOffset}
          />
          <div className={s.breakdown}>
            <div className={s.heading}>
              <span>
                可核验 <b>{known}</b> 条
              </span>
              <span>
                待补证 <b>{chosen.length - known}</b> 条
              </span>
            </div>
            <div className={s.bar}>
              <i style={{ width: (chosen.length ? (known / chosen.length) * 100 : 0) + '%' }} />
            </div>
            <small>每个请求只取一个版本，最多 500 条。更换来源会重置选择。</small>
          </div>
        </section>
        <section className={'panel ' + s.config}>
          <div className={s.heading}>
            <h2>
              <Settings2 size={17} />
              执行设置
            </h2>
            <a href="#optimization/flows">
              <Workflow size={14} />
              流程编辑器
            </a>
          </div>
          <label className="field">
            调优目标
            <select
              disabled={compare}
              name="objective"
              aria-label="调优目标"
              value={compare ? successObjective : objective}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  objective: e.target.value === dateObjective ? dateObjective : successObjective,
                })
              }
            >
              <option value={successObjective}>减少未确认即承诺成功的误报</option>
              <option value={dateObjective}>日期与时刻继承 · 人工交接</option>
            </select>
          </label>
          <small className="muted" data-objective-note>
            {compare ? '仅核对原话和模拟基线，不生成可执行计划。' : date ? dateNote : successNote}
          </small>
          <label className="field">
            任务名称
            <input
              required
              name="name"
              maxLength={70}
              value={customName ?? (compare ? '跨来源只读比较' : date ? dateTitle : successTitle)}
              onChange={(e) => setCustomName(e.target.value)}
            />
          </label>
          <fieldset className={s.ruleFields} disabled={date || compare} hidden={date || compare}>
            <label className="field">
              执行流程
              <select value={flow} onChange={(e) => setFlow(e.target.value)}>
                <option value="">内置模板 · 受限搜索</option>
                {flows.map((f) => (
                  <option key={f.id} value={f.id} disabled={disabled.has(f.id)}>
                    {f.name} · v{f.revision}
                    {disabled.has(f.id) ? ' · 组合工具不可用' : ''}
                  </option>
                ))}
              </select>
            </label>
            {manual ? (
              <p className="muted">自定义流程只回放一次已冻结的规则。</p>
            ) : (
              <label className="field">
                搜索策略
                <select
                  name="strategy"
                  value={draft.strategy}
                  onChange={(e) =>
                    setDraft({ ...draft, strategy: e.target.value === 'strict' ? 'strict' : 'incremental' })
                  }
                >
                  <option value="incremental">按误报分布逐轮收紧</option>
                  <option value="strict">仅允许明确确认时回复成功</option>
                </select>
              </label>
            )}
            <details>
              <summary>搜索预算与通过条件</summary>
              <div className={s.fields}>
                {limits.map(([key, title, min, max]) => (
                  <label className="field" key={key}>
                    {title}
                    <input
                      type="number"
                      required
                      name={key}
                      value={Number.isNaN(draft[key]) ? '' : draft[key]}
                      min={min}
                      max={max}
                      onChange={(e) => setDraft({ ...draft, [key]: e.target.valueAsNumber })}
                    />
                  </label>
                ))}
              </div>
              <p className="muted">每轮需要完整额度，正确确认不得减少，缺证数不得增加。</p>
            </details>
            <details>
              <summary>审批后的本地实验计划</summary>
              <div className={s.fields}>
                <label className="field">
                  观测来源
                  <select name="observation_source" defaultValue="generated">
                    <option value="generated">本地模拟 · 仅演练</option>
                    <option value="imported">逐笔导入 · 隔离复算</option>
                  </select>
                </label>
                {experiment.map(([key, title, value, min, max]) => (
                  <label className="field" key={key}>
                    {title}
                    <input type="number" required name={key} defaultValue={value} min={min} max={max} />
                  </label>
                ))}
              </div>
              <p className="muted">参数随任务一同冻结。通过独立审批后由 FDE 另行启动。</p>
            </details>
            <label className={s.check}>
              <input
                type="checkbox"
                checked={gate}
                onChange={(e) => setDraft({ ...draft, auto_gate: e.target.checked })}
              />
              <span>
                <b>达标后自动提交一次独立验收</b>
                <small>
                  {gate
                    ? '通过后停在业务审批，未通过则转人工复核。'
                    : '达标后暂停，等待你核对候选并提交验收。'}
                </small>
              </span>
            </label>
          </fieldset>
          {creation.phase === 'checking' && <small>正在核对建单回执…</small>}
          {creation.notice && (
            <>
              <p role="alert" className="err">
                {creation.notice}
              </p>
              <button type="button" disabled={busy} onClick={creation.recover}>
                重新核对建单回执
              </button>
              {creation.phase === 'missing' && (
                <button type="button" disabled={busy} onClick={creation.discard}>
                  放弃本次重试
                </button>
              )}
            </>
          )}
          {error && (
            <p role="alert" className="err">
              {error}
            </p>
          )}
          {changed && (
            <button type="button" disabled={busy} onClick={refreshSelection}>
              重新核对样本
            </button>
          )}
          <button
            type="submit"
            className={'primary ' + s.start}
            disabled={!chosen.length || changed || busy || blocked}
          >
            <Play size={16} />
            {busy ? '正在提交…' : compare ? '生成只读比较' : date ? '核对日期并交接' : '冻结样本并启动迭代'}
          </button>
          <small className={s.safe}>
            <ShieldCheck size={15} />
            {compare
              ? '只读比较不启动后台搜索、审批或分流。'
              : date
                ? '保留原始判定，不进入自动搜索或分流。'
                : '后台仅执行隔离回放和验收，不会自动放流。'}
          </small>
        </section>
      </form>
      <section className={'panel ' + s.history}>
        <div className={s.heading}>
          <h2>
            <ClipboardCheck size={17} />
            最近任务
          </h2>
          <a href="#optimization">
            规则与沙盒
            <ChevronRight size={14} />
          </a>
        </div>
        {runs.slice(0, recent).map((r) => (
          <a className={s.record} href={'#automation/' + r.id} key={r.id}>
            <div>
              <b>{r.name}</b>
              <small>
                #{r.id.slice(-6)} · {time(r.updated_at)}
              </small>
              {!!r.intent_summary?.flagged && <small>{intentSummary(r.intent_summary)}</small>}
            </div>
            <span className="badge">{label(r)}</span>
            <ChevronRight size={15} />
          </a>
        ))}
        {!runs.length && <p className="empty">启动后可以在这里查看进度和历次结果。</p>}
        {runs.length > recent && (
          <button className="ghost" onClick={() => setRecent((n) => n + 10)}>
            查看更多
          </button>
        )}
      </section>
    </>
  )
}
export default function Setup(props: PageProps) {
  const catalog = useResource<Catalog>(props.api, base)
  const flows = useResource<PlanCatalog>(props.api, base + '/plans/catalog')
  if (!catalog.data) return <Pending {...catalog} />
  if (!flows.data) return <Pending {...flows} />
  return <Form {...props} catalog={catalog.data} plans={flows.data} />
}
