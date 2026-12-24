'use client'

import {
  Calculator,
  CalendarClock,
  CircleCheck,
  Database,
  FileChartColumn,
  GitCompareArrows,
  History,
  ListFilter,
  Pause,
  Play,
  Plus,
  RefreshCw,
  ScanSearch,
  Workflow,
} from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent, type ReactNode, type RefObject } from 'react'
import { ApiError, describe } from '../../lib/api'
import type { Api } from '../../lib/types'
import { Pending, time, useResource } from '../evidence/shared'
import f from './Assessments.module.css'
import s from './EvaluationWorkflows.module.css'
import v from './Voice.module.css'

const scenarios = {
  tts: 'TTS',
  service: '智能客服',
  qa: '智能质检',
  coaching: '智能陪练',
} as const
const caseKeyPattern = String.raw`[A-Za-z0-9][A-Za-z0-9_.:\/\-]{0,119}`
const stages = {
  select: '自动选数',
  evaluate: '评测计算',
  compare: '批次对比',
  report: '生成报告',
} as const
type Stage = keyof typeof stages
const stageIcons = {
  select: ListFilter,
  evaluate: Calculator,
  compare: GitCompareArrows,
  report: FileChartColumn,
}
const stageIds = Object.keys(stages) as Stage[]
const stepStatuses = { completed: '完成', waiting: '待补证', pending: '待执行' } as const
type StepStatus = keyof typeof stepStatuses
const statuses = {
  queued: '已排队',
  running: '正在运行',
  completed: '已完成',
  waiting: '待补证',
  failed: '运行失败',
} as const
type Status = keyof typeof statuses
type Policy = 'common' | 'independent'
type Kind = 'samples' | 'latest_run'
type Versioned = { name: string; version: string }
type Source = {
  kind: Kind
  plan_id: string
  dataset: Versioned & { case_namespace?: string }
  model: Versioned
  scenario?: keyof typeof scenarios
  locale?: string
  window_hours?: number
  include_legacy?: boolean
}
type WorkflowConfig = {
  id: string
  name: string
  policy: Policy
  limit: number
  left: Source
  right: Source
  interval_minutes?: number | null
  enabled: boolean
  next_due?: string | null
  message?: string | null
}
type SideSelection = {
  available: number
  selected: number
  unkeyed?: number
  reason?: string | null
}
type Selection = {
  left: SideSelection
  right: SideSelection
  shared_available?: number | null
}
type Execution<C> = {
  id: string
  status: Status
  source: 'manual' | 'schedule'
  created_at: string
  message?: string | null
  as_of?: string
  selection?: Selection
  steps?: { id: Stage; status: StepStatus }[]
  comparison?: C
}
type DeskPlan = { id: string; name: string; adapter: string; definitions: { scenario?: string }[] }
type DeskAdapter = { id: string; input_kind: 'samples' | 'benchmark' | 'json' }
type Page<T> = { items: T[]; next_offset?: number | null }

const value = (data: FormData, name: string) => String(data.get(name) ?? '').trim()

function errorMessage(error: unknown) {
  if (error instanceof ApiError && Array.isArray(error.detail)) {
    const messages = error.detail.map((issue) => issue?.msg).filter((msg) => typeof msg === 'string')
    if (messages.length) return messages.join('；')
  }
  return describe(error)
}

function Failure({ message }: { message: string }) {
  return message ? (
    <p role="alert" className="err">
      {message}
    </p>
  ) : null
}

function StageRail({ steps, label }: { steps: { id: Stage; status?: StepStatus }[]; label: string }) {
  return (
    <ol aria-label={label} className={s.stages}>
      {steps.map(({ id, status }) => {
        const Icon = status === 'completed' ? CircleCheck : stageIcons[id]
        return (
          <li key={id} data-status={status}>
            <div className={s.stageIcon}>
              <Icon size={17} aria-hidden="true" />
            </div>
            <div className={s.stageText}>
              <strong>{stages[id]}</strong>
              {status && <small>{stepStatuses[status]}</small>}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

function SourceEditor({
  side,
  plans,
  adapters,
  common,
}: {
  side: 'left' | 'right'
  plans: DeskPlan[]
  adapters: DeskAdapter[]
  common: boolean
}) {
  const [preferredKind, setKind] = useState<Kind>('samples')
  const [planId, setPlanId] = useState('')
  const [preferredScenario, setScenario] = useState('service')
  const kind = common ? 'samples' : preferredKind
  const choices =
    kind === 'samples'
      ? plans.filter((plan) =>
          adapters.some((adapter) => adapter.id === plan.adapter && adapter.input_kind === 'samples'),
        )
      : plans
  const plan = choices.find((item) => item.id === planId) ?? choices[0]
  const plannedScenario = plan?.definitions.find((item) => item.scenario)?.scenario
  const scenario = plannedScenario ?? preferredScenario

  return (
    <fieldset className={s.source} data-side={side}>
      <legend>
        <span>
          <Database size={14} aria-hidden="true" />
          {side === 'left' ? '基线来源' : '候选来源'}
        </span>
      </legend>
      <div className={s.sourceFields}>
        <label className={f.field}>
          <strong>来源类型</strong>
          <select
            name={side + '-kind'}
            value={kind}
            onChange={(event) => setKind(event.target.value as Kind)}
          >
            <option value="samples">自动抽取项目样本</option>
            <option value="latest_run" disabled={common}>
              最新已保存批次
            </option>
          </select>
        </label>
        <label className={f.field}>
          <strong>评测配置</strong>
          <select
            name={side + '-plan'}
            required
            value={plan?.id ?? ''}
            onChange={(event) => setPlanId(event.target.value)}
          >
            {!choices.length && <option value="">请先保存对应评测配置</option>}
            {choices.map((item) => (
              <option value={item.id} key={item.id}>
                {item.name} · {item.adapter}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className={s.sourceFields}>
        {[
          ['dataset', '数据集名称'],
          ['dataset-version', '数据集版本'],
          ['model', '模型名称'],
          ['model-version', '模型版本'],
        ].map(([name, label]) => (
          <label className={f.field} key={name}>
            <strong>{label}</strong>
            <input name={side + '-' + name} maxLength={100} required />
          </label>
        ))}
        <label className={f.field}>
          <strong>任务命名空间</strong>
          <input
            name={side + '-namespace'}
            maxLength={120}
            pattern={caseKeyPattern}
            placeholder="booking-v1"
          />
        </label>
        {kind === 'samples' && (
          <>
            <label className={f.field}>
              <strong>场景</strong>
              <select
                name={side + '-scenario'}
                value={scenario}
                onChange={(event) => setScenario(event.target.value)}
              >
                {Object.entries(scenarios)
                  .filter(([id]) => !plannedScenario || id === plannedScenario)
                  .map(([id, label]) => (
                    <option key={id} value={id}>
                      {label}
                    </option>
                  ))}
              </select>
            </label>
            <label className={f.field}>
              <strong>语言或地区</strong>
              <input
                name={side + '-locale'}
                maxLength={35}
                pattern="[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
                placeholder="不限"
              />
            </label>
            <label className={f.field}>
              <strong>时间窗口（小时）</strong>
              <input name={side + '-hours'} type="number" min={1} max={8760} step={1} placeholder="不限" />
            </label>
          </>
        )}
      </div>
      {kind === 'latest_run' ? (
        <small>按配置、数据集与模型版本匹配，可引用已保存的外部结果。任务命名空间须与批次一致。</small>
      ) : (
        !common && (
          <label className={f.check}>
            <input name={side + '-legacy'} type="checkbox" />
            纳入未归档样本
          </label>
        )
      )}
    </fieldset>
  )
}

function source(data: FormData, side: 'left' | 'right'): Source {
  const get = (name: string) => value(data, side + '-' + name)
  const namespace = get('namespace')
  const kind = get('kind') as Kind
  const common = {
    kind,
    plan_id: get('plan'),
    dataset: {
      name: get('dataset'),
      version: get('dataset-version'),
      ...(namespace ? { case_namespace: namespace } : {}),
    },
    model: { name: get('model'), version: get('model-version') },
  }
  if (
    ![
      common.plan_id,
      common.dataset.name,
      common.dataset.version,
      common.model.name,
      common.model.version,
    ].every(Boolean)
  )
    throw Error('请填写两侧的评测配置、数据集和模型版本。')
  if (kind === 'latest_run') return common
  const include_legacy = data.has(side + '-legacy')
  if (include_legacy && namespace) throw Error('纳入未归档样本时请清空该侧任务命名空间。')
  return {
    ...common,
    scenario: get('scenario') as Source['scenario'],
    ...(get('locale') ? { locale: get('locale') } : {}),
    ...(get('hours') ? { window_hours: Number(get('hours')) } : {}),
    ...(include_legacy ? { include_legacy } : {}),
  }
}

function Editor({
  api,
  url,
  plans,
  adapters,
  onSaved,
  morePlans,
  formRef,
}: {
  api: Api
  url: string
  plans: DeskPlan[]
  adapters: DeskAdapter[]
  onSaved: (workflow: WorkflowConfig) => void
  morePlans?: ReactNode
  formRef: RefObject<HTMLFormElement | null>
}) {
  const [policy, setPolicy] = useState<Policy>('common')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const last = useRef<{ id: string; payload: string } | null>(null)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current) return
    const form = event.currentTarget
    const data = new FormData(form)
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const name = value(data, 'name')
      if (!name) throw Error('请填写编排名称。')
      const interval = value(data, 'interval')
      const fields = {
        name,
        policy,
        limit: Number(value(data, 'limit')),
        left: source(data, 'left'),
        right: source(data, 'right'),
        ...(interval ? { interval_minutes: Number(interval) } : {}),
      }
      const payload = JSON.stringify(fields)
      if (last.current?.payload !== payload) last.current = { id: crypto.randomUUID(), payload }
      const { id } = last.current
      const saved = await api<WorkflowConfig>(url, { method: 'POST', body: { ...fields, id } })
      if (saved.id !== id) throw Error('暂未确认保存，请保留内容并重试。')
      last.current = null
      form.reset()
      onSaved(saved)
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      pending.current = false
      setBusy(false)
    }
  }

  if (!plans.length)
    return (
      <div className={'panel ' + v.empty}>先在手动评测页保存配置，再为自动编排选择两侧的评测口径。</div>
    )

  return (
    <form aria-label="新建评测编排" className={'panel ' + s.panel} ref={formRef} onSubmit={submit}>
      <h2>
        <Workflow aria-hidden="true" />
        新建评测编排
      </h2>
      <StageRail label="编排步骤" steps={stageIds.map((id) => ({ id }))} />
      <fieldset disabled={busy} className={f.form}>
        <div className={s.settings}>
          <label className={f.field}>
            <strong>编排名称</strong>
            <input name="name" required maxLength={100} />
          </label>
          <label className={f.field}>
            <strong>选数方式</strong>
            <select value={policy} onChange={(event) => setPolicy(event.target.value as Policy)}>
              <option value="common">仅取两侧共同任务</option>
              <option value="independent">两侧独立抽取</option>
            </select>
          </label>
          <label className={f.field}>
            <strong>每侧样本上限</strong>
            <input name="limit" type="number" min={1} max={500} step={1} defaultValue={100} required />
          </label>
          <label className={f.field}>
            <strong>自动运行间隔（分钟）</strong>
            <input
              name="interval"
              type="number"
              min={15}
              max={10080}
              step={1}
              placeholder="留空为手动触发"
            />
          </label>
        </div>
        <small className={s.policy}>
          {policy === 'common'
            ? '两侧须来自同场景的项目样本，并且任务标识可在同一数据集版本或同一命名空间中对齐。'
            : '按各自条件抽取数据，存在可对齐任务时显示配对指标。样本上限只作用于项目样本。'}
        </small>
        <div className={s.sourcePair}>
          <SourceEditor side="left" plans={plans} adapters={adapters} common={policy === 'common'} />
          <SourceEditor side="right" plans={plans} adapters={adapters} common={policy === 'common'} />
        </div>
      </fieldset>
      <Failure message={error} />
      <div className={s.formActions}>
        {morePlans}
        <button className="primary" disabled={busy}>
          {busy ? '正在保存…' : '保存评测编排'}
        </button>
      </div>
    </form>
  )
}

function SelectionView({
  selection,
  heading,
  asOf,
}: {
  selection: Selection
  heading: string
  asOf?: string
}) {
  return (
    <section aria-label={heading} className={s.selection}>
      <div className={v.spread}>
        <strong>{heading}</strong>
        {asOf && <small>取数时点 {time(asOf)}</small>}
        {selection.shared_available != null && (
          <small>符合条件的共同任务 {selection.shared_available} 个</small>
        )}
      </div>
      <div className={s.sourcePair}>
        {(['left', 'right'] as const).map((side) => {
          const item = selection[side]
          return (
            <div key={side} className={s.measure} data-side={side}>
              <strong className={s.measureLabel}>{side === 'left' ? '基线' : '候选'}</strong>
              <div className={s.count}>
                <span>
                  <b>{item.selected}</b> 选中
                </span>
                <small>{item.available} 可用</small>
              </div>
              {!!item.unkeyed && <small>未归档样本 {item.unkeyed} 条</small>}
              {item.reason && <small>{item.reason}</small>}
            </div>
          )
        })}
      </div>
    </section>
  )
}

function Paging({
  offset,
  next,
  onPage,
}: {
  offset: number
  next?: number | null
  onPage: (offset: number) => void
}) {
  if (!offset && next == null) return null
  return (
    <div className={v.actions}>
      <button type="button" disabled={!offset} onClick={() => onPage(Math.max(0, offset - 20))}>
        上一页
      </button>
      <button
        type="button"
        disabled={next == null}
        onClick={() => {
          if (next != null) onPage(next)
        }}
      >
        下一页
      </button>
    </div>
  )
}

function WorkflowRuns<C>({
  api,
  url,
  workflow,
  plans,
  onToggle,
  renderComparison,
}: {
  api: Api
  url: string
  workflow: WorkflowConfig
  plans: DeskPlan[]
  onToggle: () => void
  renderComparison: (data: C) => ReactNode
}) {
  const [runId, setRunId] = useState('')
  const [offset, setOffset] = useState(0)
  const [showPreview, setPreview] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const requestId = useRef('')
  const history = useResource<Page<Execution<C>>>(api, url + '/runs?limit=20&offset=' + offset)
  const picked = runId || history.data?.items[0]?.id
  const result = useResource<Execution<C>>(api, picked ? url + '/runs/' + encodeURIComponent(picked) : null)
  const preview = useResource<{ selection: Selection; as_of: string }>(
    api,
    showPreview ? url + '/preview' : null,
  )
  const { data: execution, reload } = result
  useEffect(() => {
    if (execution?.status !== 'queued' && execution?.status !== 'running') return
    const timer = window.setTimeout(reload, 950)
    return () => window.clearTimeout(timer)
  }, [execution?.status, reload])

  async function mutate(action: 'run' | 'toggle') {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      if (action === 'run') {
        requestId.current ||= crypto.randomUUID()
        const created = await api<Execution<C>>(url + '/runs', {
          method: 'POST',
          body: { id: requestId.current },
        })
        if (created.id !== requestId.current) throw Error('暂未确认运行已入队，请重试。')
        requestId.current = ''
        setOffset(0)
        setRunId(created.id)
        history.reload()
      } else {
        await api<WorkflowConfig>(url + '/toggle', { method: 'POST', body: { enabled: !workflow.enabled } })
        onToggle()
      }
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      pending.current = false
      setBusy(false)
    }
  }

  const description = (side: Source) =>
    side.dataset.name + ' · ' + side.dataset.version + ' / ' + side.model.name + ' · ' + side.model.version
  const planName = (side: Source) => plans.find((plan) => plan.id === side.plan_id)?.name ?? side.plan_id

  return (
    <div className={s.workspace}>
      <section aria-label="执行评测编排" className={'panel ' + s.panel}>
        <div className={v.spread}>
          <h2>{workflow.name}</h2>
          <small className={s.schedule} data-enabled={workflow.enabled}>
            <CalendarClock size={15} aria-hidden="true" />
            {workflow.interval_minutes
              ? `每 ${workflow.interval_minutes} 分钟 · ${workflow.enabled ? '定时运行已启用' : '定时运行已暂停'}`
              : '手动触发'}
          </small>
        </div>
        <div className={s.details}>
          <small>
            {workflow.policy === 'common' ? '仅取两侧共同任务' : '两侧独立抽取'} · 每侧最多 {workflow.limit}{' '}
            个项目样本
          </small>
          {workflow.next_due && workflow.enabled && <small>下次运行 {time(workflow.next_due)}</small>}
          {workflow.message && <small>{workflow.message}</small>}
        </div>
        <div className={s.sourcePair}>
          {(['left', 'right'] as const).map((key) => {
            const side = workflow[key]
            return (
              <div key={key} className={s.measure} data-side={key}>
                <strong className={s.measureLabel}>{key === 'left' ? '基线' : '候选'}</strong>
                <b>{planName(side)}</b>
                <small>{description(side)}</small>
                <small>
                  {side.kind === 'latest_run' ? '最新已保存批次' : '项目样本'}
                  {side.locale && ' · ' + side.locale}
                  {side.window_hours != null && ' · 最近 ' + side.window_hours + ' 小时'}
                  {side.include_legacy && ' · 含未归档样本'}
                </small>
              </div>
            )
          })}
        </div>
        <div className={s.runActions}>
          <button type="button" className="primary" disabled={busy} onClick={() => void mutate('run')}>
            <Play size={15} aria-hidden="true" />
            运行编排
          </button>
          <button
            type="button"
            onClick={() => {
              if (showPreview) preview.reload()
              setPreview(true)
            }}
          >
            <ScanSearch size={16} aria-hidden="true" />
            预览选数
          </button>
          {workflow.interval_minutes != null && (
            <button type="button" disabled={busy} onClick={() => void mutate('toggle')}>
              {workflow.enabled ? (
                <Pause size={15} aria-hidden="true" />
              ) : (
                <CalendarClock size={15} aria-hidden="true" />
              )}
              {workflow.enabled ? '暂停定时运行' : '启用定时运行'}
            </button>
          )}
        </div>
        <Failure message={error} />
        {showPreview &&
          (preview.data ? (
            <SelectionView
              selection={preview.data.selection}
              asOf={preview.data.as_of}
              heading="选数预览"
            />
          ) : (
            <Pending {...preview} />
          ))}
      </section>
      <section aria-label="编排运行记录" className={'panel ' + s.panel}>
        <div className={v.spread}>
          <h2>
            <History size={17} aria-hidden="true" />
            编排运行记录
          </h2>
          <button
            type="button"
            onClick={() => {
              history.reload()
              reload()
            }}
          >
            <RefreshCw size={15} aria-hidden="true" />
            刷新运行
          </button>
        </div>
        {history.data ? (
          <>
            {!!history.data.items.length && (
              <label className={f.field}>
                <strong>历史运行</strong>
                <select value={picked ?? ''} onChange={(event) => setRunId(event.target.value)}>
                  {picked && !history.data.items.some((item) => item.id === picked) && (
                    <option value={picked}>当前运行</option>
                  )}
                  {history.data.items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {time(item.created_at)} · {item.source === 'schedule' ? '定时' : '手动'}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <Paging
              offset={offset}
              next={history.data.next_offset}
              onPage={(page) => {
                setOffset(page)
                setRunId('')
              }}
            />
            {!picked && <div className={v.empty}>暂无运行记录。</div>}
          </>
        ) : (
          <Pending {...history} />
        )}
        {picked &&
          (execution ? (
            <>
              <p role="status" data-status={execution.status} className={s.status}>
                {statuses[execution.status]}
                {execution.message ? ' · ' + execution.message : ''}
              </p>
              {!!execution.steps?.length && <StageRail label="本次执行步骤" steps={execution.steps} />}
              {execution.selection && (
                <SelectionView selection={execution.selection} heading="本次选数" asOf={execution.as_of} />
              )}
            </>
          ) : (
            <Pending {...result} />
          ))}
      </section>
      {execution?.comparison && renderComparison(execution.comparison)}
    </div>
  )
}

export default function EvaluationWorkflows<C>({
  api,
  url,
  plans,
  adapters,
  renderComparison,
  morePlans,
}: {
  api: Api
  url: string
  plans: DeskPlan[]
  adapters: DeskAdapter[]
  renderComparison: (data: C) => ReactNode
  morePlans?: ReactNode
}) {
  const [selected, setSelected] = useState('')
  const [offset, setOffset] = useState(0)
  const editor = useRef<HTMLFormElement>(null)
  const savedList = useRef<HTMLElement>(null)
  const revealSaved = useRef('')
  const workflows = useResource<Page<WorkflowConfig>>(api, url + '?limit=20&offset=' + offset)
  const active = workflows.data?.items.find((item) => item.id === selected) ?? workflows.data?.items[0]
  const activeId = active?.id

  useEffect(() => {
    if (!activeId || activeId !== revealSaved.current) return
    revealSaved.current = ''
    savedList.current?.scrollIntoView({ block: 'start' })
    savedList.current?.focus({ preventScroll: true })
  }, [activeId])

  return (
    <div className={s.workspace}>
      {active && workflows.data && (
        <section
          className={'panel ' + s.panel + ' ' + s.saved}
          aria-label="已保存编排列表"
          ref={savedList}
          tabIndex={-1}
        >
          <label className={f.field}>
            <strong>已保存编排</strong>
            <select value={active.id} onChange={(event) => setSelected(event.target.value)}>
              {workflows.data.items.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          {!!plans.length && (
            <button
              type="button"
              onClick={() => {
                editor.current?.scrollIntoView({ block: 'start' })
                editor.current
                  ?.querySelector<HTMLInputElement>('[name="name"]')
                  ?.focus({ preventScroll: true })
              }}
            >
              <Plus size={16} aria-hidden="true" />
              新建评测编排
            </button>
          )}
          <Paging offset={offset} next={workflows.data.next_offset} onPage={setOffset} />
        </section>
      )}
      {active && (
        <WorkflowRuns<C>
          key={active.id}
          api={api}
          url={url + '/' + encodeURIComponent(active.id)}
          workflow={active}
          plans={plans}
          onToggle={workflows.reload}
          renderComparison={renderComparison}
        />
      )}
      <Editor
        api={api}
        url={url}
        plans={plans}
        adapters={adapters}
        formRef={editor}
        morePlans={morePlans}
        onSaved={(workflow) => {
          revealSaved.current = workflow.id
          setSelected(workflow.id)
          setOffset(0)
          workflows.reload()
        }}
      />
      {workflows.data ? (
        !active && (
          <>
            <div className={'panel ' + v.empty}>暂无已保存的评测编排。</div>
            {!!offset && <Paging offset={offset} onPage={setOffset} />}
          </>
        )
      ) : (
        <Pending {...workflows} />
      )}
    </div>
  )
}
