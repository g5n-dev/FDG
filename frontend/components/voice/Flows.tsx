'use client'

import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  CheckCircle2,
  ClipboardList,
  Copy,
  FileCheck2,
  GitBranch,
  Headphones,
  ListChecks,
  PauseCircle,
  Play,
  Plus,
  RotateCcw,
  Save,
  ShieldCheck,
  Trash2,
  UserCheck,
  Workflow,
  Zap,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { ApiError, describe } from '../../lib/api'
import { Pending, time, useResource } from '../evidence/shared'
import { target, type Context } from './model'
import s from './Flows.module.css'

const kinds = {
  collect: { label: '收集信息', icon: ClipboardList, hint: '等待信息补齐，满足条件后进入后续步骤。' },
  condition: {
    label: '条件判断',
    icon: GitBranch,
    hint: '依据已有事实分支。缺少事实时会等待，不会视为条件不成立。',
  },
  manual: {
    label: '人工处理',
    icon: UserCheck,
    hint: '填写审核结论等自定义字段，用于确认人工已完成处理。',
  },
  action: {
    label: '系统办理',
    icon: Zap,
    hint: '使用自定义字段记录目标系统返回的办理结果。这里不会调用外部系统。',
  },
  receipt: {
    label: '回执核验',
    icon: FileCheck2,
    hint: '通过业务回执或自定义凭证核验是否完成。仅本步骤可标记核验通过。',
  },
  handoff: { label: '转交人工', icon: Headphones, hint: '进入人工队列后结束本次推演，无需条件。' },
} as const
const sources = [
  ['call.receipt', '通话业务回执'],
  ['call.resolved', '是否解决'],
  ['call.transferred', '是否转接'],
  ['call.external_id', '原始通话编号'],
  ['call.risks', '质检异常数'],
] as const
const triggerLabels = { confirmed: '仅人工确认的意图', predicted: '允许机器预测，人工确认优先' }
const outcomes = { waiting: '等待补充', handoff: '转交人工', stopped: '流程终止', verified: '核验通过' }
type Kind = keyof typeof kinds
type Step = {
  id: string
  kind: Kind
  title: string
  owner: string
  field: string
  op: 'present' | 'equals' | 'not_equals'
  value: string
  yes: string
  no: string
}
type Definition = { name: string; trigger: keyof typeof triggerLabels; steps: Step[] }
type Item = {
  intent: string
  revision: number
  active_version: number | null
  active: Definition | null
  draft: Definition | null
  history: { version: number; created_at: string; definition: Definition }[]
}
type Catalog = { intents: string[]; items: Item[] }
type Trace = {
  status: keyof typeof outcomes
  at: string
  reason: string
  trace: { id: string; title: string; owner: string; result: string }[]
}
type Preview = { issues: string[]; result: Trace | null }
type Written = { revision: number; active_version: number | null; issues: string[] }
type Action = 'draft' | 'preview' | 'publish' | 'pause'
type Props = Context & { initialIntent: string }
const empty: Definition = { name: '', trigger: 'confirmed', steps: [] }
const destinationLabels: Record<string, string> = {
  next: '下一步',
  handoff: '转交人工',
  stop: '终止流程',
  done: '核验通过',
}
const fieldLabel = (key: string) => sources.find(([name]) => name === key)?.[1] ?? key
const isBoolean = (key: string) => key === 'call.resolved' || key === 'call.transferred'
function stepOf(kind: Kind): Step {
  return {
    id: 's' + crypto.randomUUID().slice(0, 12),
    kind,
    title: '',
    owner: '',
    field: '',
    op: 'present',
    value: '',
    yes: kind === 'receipt' ? 'done' : kind === 'handoff' ? 'handoff' : 'next',
    no: 'handoff',
  }
}
function example(intent: string): Definition {
  return {
    name: (intent || '通用') + '办理流程',
    trigger: 'confirmed',
    steps: [
      { ...stepOf('collect'), title: '收集申请信息', owner: '受理组', field: '申请信息' },
      {
        ...stepOf('manual'),
        title: '人工审核',
        owner: '审核组',
        field: '审核结论',
        op: 'equals',
        value: '通过',
      },
      { ...stepOf('receipt'), title: '核验办理回执', owner: '业务系统', field: '办理回执号' },
    ],
  }
}

function Choice({
  steps,
  index,
  yes,
  change,
}: {
  steps: Step[]
  index: number
  yes: boolean
  change: (value: string) => void
}) {
  const step = steps[index]
  const destinations = [
    ...(yes ? ['next'] : []),
    ...(yes && step.kind === 'receipt' ? ['done'] : []),
    'handoff',
    'stop',
  ]
  const current = yes ? step.yes : step.no
  const later = steps.slice(index + 1)
  const missing = !destinations.includes(current) && !later.some((item) => item.id === current)
  const dangling = current === 'next' && !later.length
  const label = yes ? '满足时' : '不满足时'
  return (
    <label className="field">
      {label}
      <select
        aria-label={'第 ' + (index + 1) + ' 步' + label}
        value={current}
        onChange={(e) => change(e.target.value)}
        aria-invalid={missing || dangling || undefined}
      >
        {missing && (
          <option value={current} disabled>
            原目标不可用，请重新选择
          </option>
        )}
        {destinations.map((key) => (
          <option key={key} value={key}>
            {destinationLabels[key]}
          </option>
        ))}
        {later.map((item, i) => (
          <option key={item.id} value={item.id}>
            第 {index + i + 2} 步 · {item.title || kinds[item.kind].label}
          </option>
        ))}
      </select>
      {dangling && <small className={s.amber}>请添加下一步或指定结束方式。</small>}
      {missing && <small className={s.amber}>分支只能指向当前步骤之后。</small>}
    </label>
  )
}

function StepForm({
  steps,
  index,
  io,
  patch,
  move,
  remove,
}: {
  steps: Step[]
  index: number
  io: boolean
  patch: (value: Partial<Step>) => void
  move: (delta: number) => void
  remove: () => void
}) {
  const step = steps[index]
  const prefix = '第 ' + (index + 1) + ' 步'
  const kind = kinds[step.kind]
  const customOnly = step.kind === 'action' || step.kind === 'manual'
  const isSource = sources.some(([id]) => id === step.field)
  const allowed = sources.filter(
    ([id]) => !customOnly && !(io && ['call.receipt', 'call.resolved'].includes(id)),
  )
  function changeKind(value: Kind) {
    if (value === 'handoff')
      patch({ kind: value, field: '', op: 'present', value: '', yes: 'handoff', no: 'handoff' })
    else
      patch({
        kind: value,
        ...(isSource && (value === 'action' || value === 'manual') ? { field: '', value: '' } : {}),
        yes:
          value === 'receipt' ? 'done' : step.kind === 'handoff' || step.yes === 'done' ? 'next' : step.yes,
      })
  }
  return (
    <div className={s.inspector}>
      <div className="spread">
        <h2>
          <kind.icon />第 {index + 1} 步
        </h2>
        <div className={s.controls}>
          <button aria-label={prefix + '上移'} title="上移" disabled={index === 0} onClick={() => move(-1)}>
            <ArrowUp />
          </button>
          <button
            aria-label={prefix + '下移'}
            title="下移"
            disabled={index === steps.length - 1}
            onClick={() => move(1)}
          >
            <ArrowDown />
          </button>
          <button aria-label={'删除' + prefix} className={s.danger} onClick={remove}>
            <Trash2 />
            删除
          </button>
        </div>
      </div>
      <div className={s.pair}>
        <label className="field">
          步骤类型
          <select
            aria-label={prefix + '类型'}
            value={step.kind}
            onChange={(e) => changeKind(e.target.value as Kind)}
          >
            {Object.entries(kinds).map(([key, value]) => (
              <option key={key} value={key}>
                {value.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          步骤名称
          <input
            aria-label={prefix + '名称'}
            value={step.title}
            maxLength={100}
            onChange={(e) => patch({ title: e.target.value })}
            placeholder="给此步骤命名"
          />
        </label>
      </div>
      <label className="field">
        负责队列或目标系统
        <input
          aria-label={prefix + '负责人'}
          value={step.owner}
          maxLength={100}
          onChange={(e) => patch({ owner: e.target.value })}
          placeholder="如受理组、工单系统"
        />
      </label>
      <div className={s.help}>{kind.hint}</div>
      {step.kind !== 'handoff' && (
        <>
          <div className={s.pair}>
            <label className="field">
              字段来源
              <select
                aria-label={prefix + '字段来源'}
                value={isSource ? step.field : ''}
                disabled={customOnly}
                onChange={(e) => patch({ field: e.target.value, value: '' })}
              >
                <option value="">自定义字段</option>
                {allowed.map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              {isSource ? '内置字段 · 只读' : '事实字段'}
              <input
                aria-label={prefix + '事实字段'}
                value={isSource ? fieldLabel(step.field) : step.field}
                readOnly={isSource}
                maxLength={80}
                onChange={(e) => patch({ field: e.target.value })}
                placeholder="如审核结论"
              />
            </label>
          </div>
          <div className={s.pair}>
            <label className="field">
              判断条件
              <select
                aria-label={prefix + '判断条件'}
                value={step.op}
                onChange={(e) => patch({ op: e.target.value as Step['op'], value: '' })}
              >
                <option value="present">已有记录</option>
                <option value="equals">等于</option>
                <option value="not_equals">不等于</option>
              </select>
            </label>
            {step.op !== 'present' && (
              <label className="field">
                比较值
                {isBoolean(step.field) ? (
                  <select
                    aria-label={prefix + '比较值'}
                    value={step.value}
                    onChange={(e) => patch({ value: e.target.value })}
                  >
                    <option value="">请选择</option>
                    <option value="true">是</option>
                    <option value="false">否</option>
                  </select>
                ) : (
                  <input
                    aria-label={prefix + '比较值'}
                    value={step.value}
                    maxLength={200}
                    onChange={(e) => patch({ value: e.target.value })}
                    placeholder="填写预期结果"
                  />
                )}
              </label>
            )}
          </div>
          <div className={s.pair}>
            <Choice steps={steps} index={index} yes change={(yes) => patch({ yes })} />
            {step.op !== 'present' && (
              <Choice steps={steps} index={index} yes={false} change={(no) => patch({ no })} />
            )}
          </div>
          {step.kind === 'receipt' && step.yes === 'done' && isSource && step.field !== 'call.receipt' && (
            <small className={s.amber}>核验通过需要业务回执或自定义凭证，请更换字段来源。</small>
          )}
        </>
      )}
    </div>
  )
}

function Outline({ steps, index, select }: { steps: Step[]; index: number; select: (i: number) => void }) {
  return (
    <ol className={s.steps} aria-label="流程步骤">
      {steps.map((step, i) => {
        const kind = kinds[step.kind]
        const route = (key: string) => {
          const next = steps.findIndex((item) => item.id === key)
          if (key === 'next') return i < steps.length - 1 ? '第 ' + (i + 2) + ' 步' : '待配置'
          return destinationLabels[key] || (next > i ? '第 ' + (next + 1) + ' 步' : '待重新选择')
        }
        return (
          <li key={step.id}>
            <button
              onClick={() => select(i)}
              aria-label={'编辑第 ' + (i + 1) + ' 步'}
              aria-current={index === i || undefined}
            >
              <span className={s.ordinal}>{i + 1}</span>
              <span className={s.caption}>
                <small>
                  <kind.icon />
                  {kind.label}
                </small>
                <b>{step.title || '待命名'}</b>
                <small>
                  {step.kind === 'handoff'
                    ? step.owner || '等待指定队列'
                    : step.op === 'present'
                      ? '满足后 → ' + route(step.yes)
                      : '满足 → ' + route(step.yes) + ' · 否则 → ' + route(step.no)}
                </small>
              </span>
            </button>
          </li>
        )
      })}
    </ol>
  )
}

function Result({ trace }: { trace: Trace }) {
  return (
    <div role="status" className={s.simulation} data-flow-result={trace.status}>
      <div className="spread">
        <b
          className={
            'badge ' + (trace.status === 'verified' ? 'good' : trace.status === 'waiting' ? 'warn' : 'gray')
          }
        >
          {outcomes[trace.status]}
        </b>
        <small>已演练 {trace.trace.length} 步</small>
      </div>
      <p>{trace.reason}</p>
      <ol>
        {trace.trace.map((step, i) => (
          <li key={step.id}>
            <span>{i + 1}</span>
            <div>
              <b>{step.title}</b>
              {step.owner && <small>{step.owner}</small>}
            </div>
            <strong>{step.result}</strong>
          </li>
        ))}
      </ol>
    </div>
  )
}

function editable(item?: Item | null) {
  return item?.draft ?? item?.active ?? item?.history[0]?.definition ?? empty
}

function Builder({ ctx, initial }: { ctx: Props; initial: Catalog }) {
  const endpoint = ctx.path + '/flows'
  const [book, setBook] = useState(initial)
  const start = ctx.initialIntent.trim() || initial.intents[0] || ''
  const [intent, setIntent] = useState(start)
  const [custom, setCustom] = useState(!initial.intents.includes(start))
  const [selected, setSelected] = useState(0)
  const item = custom ? undefined : book.items.find((x) => x.intent === intent)
  const [definition, setDefinition] = useState<Definition>(() => editable(item))
  const [snapshot, setSnapshot] = useState<Definition>()
  const [source, setSource] = useState('')
  const [facts, setFacts] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<Action | 'reload' | ''>('')
  const [error, setError] = useState('')
  const [issues, setIssues] = useState<string[]>([])
  const [report, setReport] = useState<Trace | null>(null)
  const [dirty, setDirty] = useState(false)
  const [reloadNeeded, setReloadNeeded] = useState(false)
  const [notice, setNotice] = useState('')
  const receipt = useRef<{ fingerprint: string; key: string } | null>(null)
  const footer = useRef<HTMLDivElement>(null)
  const retry = useRef<HTMLButtonElement>(null)
  const { steps } = definition
  const choices = book.items.flatMap((x) => [
    ...(x.draft && x.intent !== intent ? [{ label: x.intent + ' · 已存草稿', def: x.draft }] : []),
    ...x.history.map((h) => ({
      label: x.intent + ' · v' + h.version + ' · ' + time(h.created_at),
      def: h.definition,
    })),
    ...(x.active && !x.history.some((h) => h.version === x.active_version)
      ? [{ label: x.intent + ' · 使用中', def: x.active }]
      : []),
  ])
  const fields = [
    ...new Set(
      steps
        .filter((step) => step.kind !== 'handoff')
        .map((x) => x.field.trim())
        .filter(Boolean),
    ),
  ]
  const duplicate = custom && book.intents.includes(intent.trim())
  const unavailable = !!busy || !intent.trim() || duplicate || reloadNeeded
  const metric = ctx.board.report.north_star
  const io = ctx.session.user.mode === 'io'
  useEffect(() => {
    if (!dirty) return
    function leave(e: BeforeUnloadEvent) {
      e.preventDefault()
      e.returnValue = true
    }
    function guard(event: MouseEvent) {
      if (
        event.defaultPrevented ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey ||
        event.shiftKey ||
        event.button !== 0
      )
        return
      const link =
        event.target instanceof Element && event.target.closest<HTMLAnchorElement>('a[href^="#"]')
      if (
        link &&
        link.target !== '_blank' &&
        link.hash !== location.hash &&
        !confirm('流程修改尚未保存，仍要离开当前页面吗？')
      ) {
        event.preventDefault()
        event.stopPropagation()
      }
    }
    window.addEventListener('beforeunload', leave)
    document.addEventListener('click', guard, true)
    return () => {
      window.removeEventListener('beforeunload', leave)
      document.removeEventListener('click', guard, true)
    }
  }, [dirty])
  useEffect(() => {
    const panel = footer.current
    if (!panel || (!notice && !error)) return
    // The fieldset loses focus while saving. Don't steal it back from another part of the page.
    if (document.activeElement !== document.body && !panel.contains(document.activeElement)) return
    if (!busy && reloadNeeded) retry.current?.focus({ preventScroll: true })
    // The action bar is inline on narrow screens and can grow again after the catalog is read.
    panel.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [busy, error, notice, reloadNeeded])
  function clearFeedback() {
    setIssues([])
    setReport(null)
    setNotice('')
    setError('')
  }
  function selectIntent(value: string) {
    if (dirty && !confirm('切换意图会丢弃本页未保存的编辑，仍要切换吗？')) return
    const fresh = value === '__new__'
    const found = fresh ? null : book.items.find((x) => x.intent === value)
    setIntent(fresh ? '' : value)
    setCustom(fresh)
    setSelected(0)
    setSource('')
    setDefinition(editable(found))
    setSnapshot(undefined)
    setFacts({})
    setDirty(false)
    setReloadNeeded(false)
    clearFeedback()
  }
  function edit(patch: Partial<Definition>) {
    clearFeedback()
    setDirty(true)
    setDefinition((old) => ({ ...old, ...patch }))
  }
  function replace(def: Definition) {
    setSnapshot(definition)
    edit(def)
    setSelected(0)
    setFacts({})
  }
  function patch(value: Partial<Step>) {
    edit({ steps: steps.map((step, i) => (i === selected ? { ...step, ...value } : step)) })
  }
  function add() {
    if (steps.length >= 24) return
    setSnapshot(definition)
    edit({ steps: [...steps, stepOf('collect')] })
    setSelected(steps.length)
  }
  function remove() {
    setSnapshot(definition)
    edit({ steps: steps.filter((_, i) => i !== selected) })
    setSelected(Math.max(0, Math.min(selected, steps.length - 2)))
  }
  function move(delta: number) {
    const dest = selected + delta
    if (dest < 0 || dest >= steps.length) return
    const changed = steps.slice()
    changed.splice(dest, 0, ...changed.splice(selected, 1))
    setSnapshot(definition)
    edit({ steps: changed })
    setSelected(dest)
  }
  async function reload() {
    if (dirty && !confirm('重新载入会丢弃未保存的修改，仍要继续吗？')) return
    setBusy('reload')
    try {
      const data = await ctx.api<Catalog>(endpoint)
      const updated = data.items.find((x) => x.intent === intent.trim())
      setBook(data)
      setDefinition(editable(updated))
      setCustom(!data.intents.includes(intent.trim()))
      setIntent(intent.trim())
      setSource('')
      setSelected(0)
      setDirty(false)
      setSnapshot(undefined)
      setReloadNeeded(false)
      clearFeedback()
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy('')
    }
  }
  async function run(action: Action) {
    if (unavailable) return
    setBusy(action)
    clearFeedback()
    const name = intent.trim()
    try {
      if (action === 'preview') {
        const values = Object.fromEntries(
          fields.filter((f) => Object.hasOwn(facts, f) && facts[f].trim()).map((f) => [f, facts[f].trim()]),
        )
        const answer = await ctx.api<Preview>(endpoint + '/preview', {
          method: 'POST',
          body: { intent: name, definition, facts: values },
        })
        setIssues(answer.issues)
        setReport(answer.result)
        return
      }
      const payload = {
        intent: name,
        previous: item?.revision ?? 0,
        ...(action === 'pause' ? {} : { definition }),
      }
      const fingerprint = JSON.stringify([action, payload])
      if (receipt.current?.fingerprint !== fingerprint) {
        // Split the 12-character UUID suffix so a random digit run cannot
        // trip the contact-data check. Keep all bits and reuse the key on retry.
        const id = crypto.randomUUID()
        receipt.current = { fingerprint, key: id.slice(0, -6) + '-' + id.slice(-6) }
      }
      const response = await ctx.api<Written>(endpoint + '/' + action, {
        method: 'POST',
        body: { ...payload, operation: receipt.current.key },
      })
      receipt.current = null
      setIssues(response.issues)
      const message =
        action === 'draft'
          ? '草稿已保存'
          : action === 'publish'
            ? '已启用流程 v' + response.active_version
            : '流程已暂停'
      setNotice(message)
      if (action !== 'pause') {
        setDirty(false)
        setSnapshot(undefined)
      }
      setReloadNeeded(true)
      const latest = await ctx.api<Catalog>(endpoint)
      setBook(latest)
      setIntent(name)
      setCustom(false)
      setSource('')
      const saved = latest.items.find((x) => x.intent === name)
      if (action !== 'pause' && saved) {
        const fresh = saved.draft ?? saved.active ?? definition
        setDefinition(fresh)
        setSelected((i) => Math.min(i, Math.max(0, fresh.steps.length - 1)))
      }
      setReloadNeeded(false)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setReloadNeeded(true)
      setError(describe(err))
    } finally {
      setBusy('')
    }
  }
  // A confirmed write can be newer than the catalog if the follow-up read failed.
  const activeVersion = reloadNeeded ? null : item?.active_version
  const status = reloadNeeded
    ? busy
      ? '正在载入'
      : '待重新载入'
    : activeVersion
      ? '已启用 v' + activeVersion
      : item?.history.length
        ? '已暂停'
        : item?.draft
          ? '已存草稿'
          : '待配置'
  return (
    <div className={s.root}>
      <fieldset disabled={!!busy} className={s.workspace} aria-busy={!!busy}>
        <section className={'panel ' + s.setup}>
          <div className="spread">
            <div className="row">
              <h2>
                <Workflow />
                意图流程
              </h2>
              <span
                data-flow-status=""
                className={'badge ' + (reloadNeeded ? 'warn' : activeVersion ? 'good' : 'gray')}
              >
                {status}
              </span>
              {activeVersion != null && (
                <a href={ctx.link + '/work/' + encodeURIComponent(intent.trim())}>
                  跟踪处理
                  <ArrowRight />
                </a>
              )}
              {dirty ? (
                <small>有未保存的修改</small>
              ) : activeVersion && item?.draft ? (
                <small>正在编辑已存草稿</small>
              ) : null}
            </div>
            <small>
              合同主目标　
              <b>
                {metric.label} {target(metric)}
              </b>
            </small>
          </div>
          <div className={s.scope}>
            <ShieldCheck />
            <span>
              仅在当前合同版本内校验流程。启用后可核对通话进度，不会调用外部系统、自动退款或实际转接。
            </span>
          </div>
          <div className={s.setupGrid}>
            <label className="field">
              选择意图
              <select
                aria-label="选择意图"
                disabled={reloadNeeded}
                value={custom ? '__new__' : intent}
                onChange={(e) => selectIntent(e.target.value)}
              >
                {book.intents.map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
                <option value="__new__">自定义意图</option>
              </select>
            </label>
            {custom && (
              <label className="field">
                新意图名称
                <input
                  value={intent}
                  disabled={reloadNeeded}
                  maxLength={80}
                  placeholder="输入要配置的意图"
                  onChange={(e) => {
                    setIntent(e.target.value)
                    setSource('')
                    clearFeedback()
                  }}
                />
              </label>
            )}
            <label className="field">
              流程名称
              <input
                maxLength={100}
                value={definition.name}
                onChange={(e) => edit({ name: e.target.value })}
                placeholder="输入便于识别的名称"
              />
            </label>
            <label className="field">
              触发依据
              <select
                aria-label="触发依据"
                value={definition.trigger}
                onChange={(e) => edit({ trigger: e.target.value as Definition['trigger'] })}
              >
                {Object.entries(triggerLabels).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {duplicate && (
            <p role="alert" className={s.problem}>
              此意图已存在，请从意图列表选择。
            </p>
          )}
          {choices.length > 0 && (
            <div className={s.clone}>
              <select aria-label="复制来源" value={source} onChange={(e) => setSource(e.target.value)}>
                <option value="">选择其他意图或历史版本</option>
                {choices.map((x, i) => (
                  <option value={i} key={x.label}>
                    {x.label}
                  </option>
                ))}
              </select>
              <button
                disabled={!source}
                onClick={() => {
                  const selected = choices[Number(source)]
                  if (selected) replace(selected.def)
                }}
              >
                <Copy />
                复制为草稿
              </button>
            </div>
          )}
        </section>
        <section className={'panel ' + s.builder}>
          <div className="spread">
            <h2>
              <ListChecks />
              流程步骤 <small>{steps.length} / 24</small>
            </h2>
            <div className={s.controls}>
              {snapshot && (
                <button
                  title="还原上次结构调整前的流程"
                  onClick={() => {
                    replace(snapshot)
                    setSnapshot(undefined)
                  }}
                >
                  <RotateCcw />
                  撤销调整
                </button>
              )}
              <button onClick={() => replace(example(intent.trim()))}>使用示例流程</button>
              <button className="primary" disabled={steps.length >= 24} onClick={add}>
                <Plus />
                添加步骤
              </button>
            </div>
          </div>
          {steps.length === 0 ? (
            <div className={s.empty}>
              <Workflow size={30} />
              <b>该意图尚未配置流程</b>
              <p>添加第一步，或从收集信息、人工审核和回执核验这三个示例步骤开始。</p>
            </div>
          ) : (
            <div className={s.editor}>
              <Outline steps={steps} index={selected} select={setSelected} />
              <StepForm steps={steps} index={selected} io={io} patch={patch} move={move} remove={remove} />
            </div>
          )}
        </section>
        {steps.length > 0 && (
          <section className={'panel ' + s.simulator}>
            <div className="spread">
              <h2>
                <Play />
                流程演练
              </h2>
              <button disabled={unavailable} onClick={() => run('preview')}>
                <Play />
                {busy === 'preview' ? '正在演练…' : '演练流程'}
              </button>
            </div>
            <small>
              留空可测试缺少事实时的处理。内置业务字段在真实通话中只读，仅在这里可填写模拟值。演练不会保存数据或启用流程。
            </small>
            {fields.length > 0 && (
              <div className={s.facts}>
                {fields.map((field) => (
                  <label className="field" key={field}>
                    {fieldLabel(field)}
                    <input
                      type="text"
                      aria-label={'模拟事实 · ' + fieldLabel(field)}
                      value={Object.hasOwn(facts, field) ? facts[field] : ''}
                      maxLength={500}
                      onChange={(e) => {
                        setFacts({ ...facts, [field]: e.target.value })
                        clearFeedback()
                      }}
                      placeholder={isBoolean(field) ? '填写 true 或 false' : '未提供'}
                    />
                  </label>
                ))}
              </div>
            )}
            {report && <Result trace={report} />}
          </section>
        )}
        <div ref={footer} className={s.footer}>
          {notice && (
            <div role="status" className={s.success}>
              <CheckCircle2 />
              {notice}
            </div>
          )}
          {issues.length > 0 && (
            <div role="alert" className={s.issues}>
              <b>请核对以下配置</b>
              <ul>
                {issues.map((text, i) => (
                  <li key={i}>{text}</li>
                ))}
              </ul>
            </div>
          )}
          {error && (
            <p role="alert" className={s.problem}>
              {error}
            </p>
          )}
          <div className="spread">
            <small>
              {reloadNeeded
                ? busy
                  ? '正在核对最新修订…'
                  : '当前配置尚未同步，请重新载入后再操作'
                : (item ? '修订 ' + item.revision + ' · ' : '') + '保存草稿不会影响当前启用版本'}
            </small>
            <div className={s.controls}>
              {reloadNeeded && !busy && (
                <button ref={retry} className={s.reload} onClick={reload}>
                  重新载入最新配置
                </button>
              )}
              {activeVersion != null && (
                <button disabled={unavailable} onClick={() => run('pause')}>
                  <PauseCircle />
                  暂停流程
                </button>
              )}
              <button disabled={unavailable} onClick={() => run('draft')}>
                <Save />
                {busy === 'draft' ? '保存中…' : '保存草稿'}
              </button>
              <button
                className="primary"
                disabled={unavailable || !steps.length}
                onClick={() => run('publish')}
              >
                {busy === 'publish' ? '启用中…' : '启用流程'}
                <ArrowRight />
              </button>
            </div>
          </div>
        </div>
      </fieldset>
    </div>
  )
}

export default function Flows(props: Props) {
  const response = useResource<Catalog>(props.api, props.path + '/flows')
  if (!response.data)
    return (
      <section className="panel">
        <Pending {...response} />
      </section>
    )
  return <Builder key={props.path + '#' + props.initialIntent} ctx={props} initial={response.data} />
}
