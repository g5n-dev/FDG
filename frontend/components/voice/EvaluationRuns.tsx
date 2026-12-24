'use client'

import { ClipboardList, Columns2, Download, Play, Workflow } from 'lucide-react'
import { useRef, useState, type FormEvent } from 'react'
import { ApiError, describe } from '../../lib/api'
import type { Api } from '../../lib/types'
import { batchDirection } from '../../lib/metric-direction'
import { MetricDelta, formatDifference, useDeltaFilter } from '../ui/MetricDelta'
import { Pending, time, useResource } from '../evidence/shared'
import EvaluationWorkflows from './EvaluationWorkflows'
import { display } from './model'
import f from './Assessments.module.css'
import s from './EvaluationRuns.module.css'
import v from './Voice.module.css'

const layers = {
  component: '单项与轮次',
  conversation: '整段对话',
  task: '端到端任务',
} as const
type Layer = keyof typeof layers
const layerKeys = Object.keys(layers) as Layer[]
const caseKeyPattern = String.raw`[A-Za-z0-9][A-Za-z0-9_.:\/\-]{0,119}`
const scenarios: Record<string, string> = {
  tts: 'TTS',
  service: '智能客服',
  qa: '智能质检',
  coaching: '智能陪练',
}
type Metric = {
  id: string
  label: string
  layer: Layer
  unit: string
  method: string
  description?: string
  scenario?: string
}
type Adapter = {
  id: string
  label: string
  description: string
  kind: 'internal' | 'external'
  input_kind: 'samples' | 'benchmark' | 'json'
  metrics: Metric[]
}
type Threshold = { op: 'gte' | 'lte'; value: number }
type Plan = {
  id: string
  name: string
  adapter: string
  method_profile?: string | null
  definitions: Metric[]
  metric_ids: string[]
  thresholds: Record<string, Threshold>
}
type Model = { name: string; version: string }
type Batch = {
  id: string
  name: string
  plan_id: string
  adapter: string
  method_profile?: string | null
  dataset: Model & { case_namespace?: string | null }
  model: Model
  created_at: string
}
type Outcome = Metric & {
  numerator: number | null
  value: number | null
  denominator: number | null
  known: number | null
  total: number | null
  missing?: number
  undefined?: number
  errors?: number
  partial?: boolean
  p50?: number
  p95?: number
  threshold?: Threshold | null
  gate: 'passed' | 'failed' | 'unknown' | 'none'
}
type Run = Batch & { metrics: Record<string, Outcome> }
type Comparison = {
  left: Batch
  right: Batch
  rows: {
    id: string
    label: string
    layer: Layer
    unit: string
    left: Outcome | null
    right: Outcome | null
    status: 'paired' | 'same_metric' | 'incompatible' | 'missing'
    delta: number | null
    matched: number
    paired_delta: number | null
    paired_left: number | null
    paired_right: number | null
  }[]
}

const optLabel = (adapter: Adapter) =>
  (adapter.kind === 'internal' ? '内部' : '外部') + ' · ' + adapter.label
const value = (n: number | null, unit: string) => (n == null ? '—' : display(n, unit))
const fieldText = (data: FormData, name: string) => String(data.get(name) ?? '').trim()
const scopeLabel = ({ name, version }: Model) => name + ' · ' + version

function requestError(error: unknown) {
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

function useImmutableSave<T extends { id: string }>(
  api: Api,
  path: string,
  read: (id: string) => Promise<T | undefined>,
) {
  const prior = useRef<{ id: string; payload: string } | null>(null)
  const pending = useRef(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(build: () => Record<string, unknown>, saved: (result: T) => void) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const fields = build()
      const payload = JSON.stringify(fields)
      if (prior.current?.payload !== payload) prior.current = { id: crypto.randomUUID(), payload }
      const { id } = prior.current
      const data = { ...fields, id }
      if (new Blob([JSON.stringify(data)]).size > 12 * 1024 * 1024)
        throw Error('请求超过 12 MiB，请缩小本次评测范围。')
      const receipt = await api<T>(path, { method: 'POST', body: data })
      const result = receipt.id === id ? await read(id) : undefined
      if (result?.id !== id) throw Error('暂未确认保存结果。请保留内容并重试。')
      prior.current = null
      saved(result)
    } catch (cause) {
      setError(requestError(cause))
    } finally {
      pending.current = false
      setBusy(false)
    }
  }
  return { busy, error, submit }
}

type MetricChoice = { op: '' | Threshold['op']; target: string }
const initialChoice: MetricChoice = { op: '', target: '' }

function PlanEditor({
  api,
  url,
  adapters,
  onSaved,
}: {
  api: Api
  url: string
  adapters: Adapter[]
  onSaved: (plan: Plan) => void
}) {
  const [adapterId, setAdapterId] = useState('')
  const [scenario, setScenario] = useState('service')
  const [selected, setSelected] = useState<Record<string, MetricChoice>>({})
  const adapter = adapters.find((item) => item.id === adapterId) ?? adapters[0]
  const options =
    adapter?.metrics.filter((metric) => !metric.scenario || metric.scenario === scenario) ?? []
  const availableScenarios = Object.keys(scenarios).filter((key) =>
    adapter?.metrics.some((metric) => metric.scenario === key),
  )
  const save = useImmutableSave(api, url, (id) => api<Plan>(url + '/' + encodeURIComponent(id)))

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    const name = fieldText(fields, 'name')
    const method_profile = fieldText(fields, 'method-profile')
    void save.submit(
      () => {
        const metric_ids = options
          .filter((metric) => Object.hasOwn(selected, metric.id))
          .map(({ id }) => id)
        if (!name) throw Error('请填写配置名称。')
        if (!adapter || !metric_ids.length) throw Error('请至少选择一个指标。')
        const thresholds: Record<string, Threshold> = {}
        for (const id of metric_ids) {
          const { op, target } = selected[id]
          if (!op) continue
          if (!target || !Number.isFinite(Number(target))) throw Error('请填写有效的阈值。')
          thresholds[id] = { op, value: Number(target) }
        }
        return {
          name,
          adapter: adapter.id,
          metric_ids,
          thresholds,
          ...(method_profile ? { method_profile } : {}),
        }
      },
      (result) => {
        form.reset()
        setSelected({})
        onSaved(result)
      },
    )
  }

  return (
    <form className={`panel ${v.stack} ${s.surface}`} aria-label="创建评测配置" onSubmit={submit}>
      <h2>
        <ClipboardList aria-hidden="true" />
        评测配置
      </h2>
      <fieldset className={f.form} disabled={save.busy}>
        <div className={s.editorFields}>
          <label className={f.field}>
            <strong>配置名称</strong>
            <input name="name" required maxLength={100} placeholder="例如 客服版本回归" />
          </label>
          <label className={f.field}>
            <strong>数据来源</strong>
            <select
              value={adapter?.id ?? ''}
              onChange={(event) => {
                const id = event.target.value
                const next = adapters.find((item) => item.id === id)
                const nextScenarios = next?.metrics.flatMap((metric) => metric.scenario || []) ?? []
                if (!nextScenarios.includes(scenario)) setScenario(nextScenarios[0] ?? 'service')
                setAdapterId(id)
                setSelected({})
              }}
            >
              {adapters.map((item) => (
                <option key={item.id} value={item.id}>
                  {optLabel(item)}
                </option>
              ))}
            </select>
          </label>
          {adapter?.input_kind !== 'samples' && adapter?.id !== 'task-receipt@1' && (
            <label className={f.field}>
              <strong>方法口径版本</strong>
              <input
                key={adapter?.id}
                name="method-profile"
                maxLength={120}
                pattern={caseKeyPattern}
                required={adapter?.id === 'external@1'}
                placeholder="vendor-suite.v1"
              />
              <small>填写计分规则和数据预处理的版本编号，口径有变化时更新编号。</small>
            </label>
          )}
          {availableScenarios.length > 0 && (
            <label className={f.field}>
              <strong>指标场景</strong>
              <select
                value={scenario}
                onChange={(event) => {
                  setScenario(event.target.value)
                  setSelected({})
                }}
              >
                {availableScenarios.map((key) => (
                  <option key={key} value={key}>
                    {scenarios[key]}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <small>{adapter?.description}</small>
        <div className={s.metrics} role="group" aria-label="按层选择指标" tabIndex={0}>
          {layerKeys.map((layer) => {
            const metrics = options.filter((metric) => metric.layer === layer)
            if (metrics.length === 0) return null
            return (
              <fieldset className={s.metricGroup} key={layer}>
                <legend>{layers[layer]}</legend>
                {metrics.map((metric) => {
                  const choice = selected[metric.id]
                  return (
                    <div className={s.metricRow} data-selected={!!choice} key={metric.id}>
                      <label className={s.metricOption}>
                        <input
                          type="checkbox"
                          aria-label={metric.label}
                          checked={!!choice}
                          onChange={(event) => {
                            const enabled = event.target.checked
                            setSelected((prior) => {
                              const next = { ...prior }
                              if (enabled) next[metric.id] = initialChoice
                              else delete next[metric.id]
                              return next
                            })
                          }}
                        />
                        <span>
                          <strong>{metric.label}</strong>
                          <small>{metric.id}</small>
                        </span>
                      </label>
                      {choice && (
                        <div className={s.threshold}>
                          <select
                            aria-label={metric.label + ' 阈值方式'}
                            value={choice.op}
                            onChange={(event) => {
                              const op = event.target.value as MetricChoice['op']
                              setSelected((prior) => ({ ...prior, [metric.id]: { ...choice, op } }))
                            }}
                          >
                            <option value="">无阈值</option>
                            <option value="gte">至少</option>
                            <option value="lte">至多</option>
                          </select>
                          {choice.op && (
                            <input
                              type="number"
                              step="any"
                              required
                              aria-label={metric.label + ' 阈值'}
                              placeholder={metric.unit || '阈值'}
                              value={choice.target}
                              onChange={(event) => {
                                const target = event.target.value
                                setSelected((prior) => ({ ...prior, [metric.id]: { ...choice, target } }))
                              }}
                            />
                          )}
                        </div>
                      )}
                    </div>
                  )
                })}
              </fieldset>
            )
          })}
        </div>
      </fieldset>
      <Failure message={save.error} />
      <div className={`${v.spread} ${s.editorActions}`}>
        <small>{Object.keys(selected).length} 项已选 · 已保存的配置保留原指标与阈值。</small>
        <button className="primary" disabled={save.busy}>
          {save.busy ? '正在保存…' : '保存配置'}
        </button>
      </div>
    </form>
  )
}

type Sample = { id: string; title: string; model: string; version: string }
const sampleLimit = 100

function SampleInput({ api, path, scenario }: { api: Api; path: string; scenario: string }) {
  const [picked, setPicked] = useState('')
  const [caseId, setCaseId] = useState('')
  const [mapping, setMapping] = useState('')
  const [page, setPage] = useState(0)
  const resource = useResource<{ items: Sample[]; total: number }>(
    api,
    path +
      '/samples?' +
      new URLSearchParams({ scenario, limit: String(sampleLimit), offset: String(page) }),
  )
  const items = resource.data?.items ?? []
  return (
    <div className={v.stack}>
      <small>样本场景 · {scenarios[scenario] ?? scenario}</small>
      <label className={f.field}>
        <strong>任务与样本映射</strong>
        <textarea
          name="mapping"
          rows={4}
          required
          spellCheck={false}
          value={mapping}
          placeholder="case-001,sample-001"
          onChange={(event) => setMapping(event.target.value)}
        />
        <small>每行填写任务 ID,样本 ID。同一个任务在各批次使用相同任务 ID。</small>
      </label>
      <details className={s.samplePicker}>
        <summary>从已标注或已导入的样本中选择</summary>
        {resource.data ? (
          <>
            <div className={f.fields}>
              <label className={f.field}>
                <strong>当前页样本</strong>
                <select value={picked} onChange={(event) => setPicked(event.target.value)}>
                  <option value="">{items.length ? '选择样本' : '当前场景没有样本'}</option>
                  {items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.title} · {item.model} · {item.version} · {item.id}
                    </option>
                  ))}
                </select>
              </label>
              <label className={f.field}>
                <strong>任务 ID</strong>
                <input value={caseId} onChange={(event) => setCaseId(event.target.value)} maxLength={120} />
              </label>
            </div>
            <div className={v.spread}>
              <div className={v.actions}>
                <button
                  type="button"
                  disabled={!page}
                  onClick={() => {
                    setPage(page - sampleLimit)
                    setPicked('')
                  }}
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={page + sampleLimit >= resource.data.total}
                  onClick={() => {
                    setPage(page + sampleLimit)
                    setPicked('')
                  }}
                >
                  下一页
                </button>
                <small>共 {resource.data.total} 条</small>
              </div>
              <button
                type="button"
                disabled={!picked || !caseId.trim() || /[,\r\n]/.test(caseId)}
                onClick={() => {
                  setMapping((prior) =>
                    [prior.trim(), caseId.trim() + ',' + picked].filter(Boolean).join('\n'),
                  )
                  setCaseId('')
                  setPicked('')
                }}
              >
                加入任务与样本映射
              </button>
            </div>
          </>
        ) : (
          <Pending {...resource} />
        )}
      </details>
    </div>
  )
}

function BenchmarkInput({ api, path }: { api: Api; path: string }) {
  const history = useResource<{ items: Pick<Batch, 'id' | 'name' | 'created_at'>[] }>(
    api,
    path + '/benchmarks/tau-voice',
  )
  if (!history.data) return <Pending {...history} />
  return (
    <label className={f.field}>
      <strong>τ-Voice 批次</strong>
      <select name="benchmark" required defaultValue="">
        <option value="">
          {history.data.items.length ? '选择 τ-Voice 批次' : '请先在 τ-Voice 页保存批次'}
        </option>
        {history.data.items.map((batch) => (
          <option key={batch.id} value={batch.id}>
            {time(batch.created_at)} · {batch.name}
          </option>
        ))}
      </select>
    </label>
  )
}

function sourceInput(adapter: Adapter, scenario: string | undefined, data: FormData) {
  if (adapter.input_kind === 'samples') {
    const samples = fieldText(data, 'mapping')
      .split(/\r?\n/)
      .filter((line) => line.trim())
      .map((line) => {
        const [case_id, sample_id, extra] = line.split(',').map((part) => part.trim())
        if (!case_id || !sample_id || extra !== undefined) throw Error('每行应填写任务 ID,样本 ID。')
        return { case_id, sample_id }
      })
    if (!scenario || !samples.length) throw Error('请填写当前场景的任务与样本映射。')
    return { scenario, samples }
  }
  if (adapter.input_kind === 'benchmark') {
    const benchmark_id = fieldText(data, 'benchmark')
    if (!benchmark_id) throw Error('请选择已经保存的 τ-Voice 批次。')
    return { benchmark_id }
  }
  let result: unknown
  try {
    result = JSON.parse(fieldText(data, 'source'))
  } catch {
    throw Error('请填写有效的外部结果 JSON。')
  }
  if (!result || typeof result !== 'object' || Array.isArray(result))
    throw Error('外部结果的顶层应为 JSON 对象。')
  return result
}

function RunEditor({
  api,
  path,
  plans,
  selected,
  onPlan,
  adapters,
  onSaved,
  morePlans,
}: {
  api: Api
  path: string
  plans: Plan[]
  selected: string
  onPlan: (id: string) => void
  adapters: Adapter[]
  onSaved: (run: Run) => void
  morePlans?: React.ReactNode
}) {
  const plan = plans.find((item) => item.id === selected) ?? plans[0]
  const adapter = adapters.find((item) => item.id === plan?.adapter)
  const scenario = plan?.definitions.find((metric) => metric.scenario)?.scenario
  const url = path + '/evaluations/runs'
  const save = useImmutableSave(api, url, (id) => api<Run>(url + '/' + encodeURIComponent(id)))

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    void save.submit(() => {
      if (!plan || !adapter) throw Error('请选择仍可运行的评测配置。')
      const name = fieldText(data, 'name')
      const dataset = { name: fieldText(data, 'dataset'), version: fieldText(data, 'dataset-version') }
      const model = { name: fieldText(data, 'model'), version: fieldText(data, 'model-version') }
      const case_namespace = fieldText(data, 'case-namespace')
      if (![name, dataset.name, dataset.version, model.name, model.version].every(Boolean))
        throw Error('请填写批次名称、数据集和模型版本。')
      return {
        name,
        plan_id: plan.id,
        dataset: { ...dataset, ...(case_namespace ? { case_namespace } : {}) },
        model,
        input: sourceInput(adapter, scenario, data),
      }
    }, onSaved)
  }

  if (!plans.length)
    return (
      <div className={`panel ${v.empty} ${s.surface}`}>保存评测配置后，可对指定数据集运行并保存结果。</div>
    )

  return (
    <form className={`panel ${v.stack} ${s.surface}`} aria-label="创建评测批次" onSubmit={submit}>
      <h2>
        <Play aria-hidden="true" />
        评测批次
      </h2>
      <fieldset className={f.form} disabled={save.busy}>
        <div className={s.editorFields}>
          <label className={f.field}>
            <strong>评测配置</strong>
            <select value={plan.id} onChange={(event) => onPlan(event.target.value)}>
              {plans.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {item.adapter}
                </option>
              ))}
            </select>
          </label>
          <label className={f.field}>
            <strong>批次名称</strong>
            <input name="name" required maxLength={100} />
          </label>
        </div>
        <div className={s.editorFields}>
          {[
            ['dataset', '数据集名称'],
            ['dataset-version', '数据集版本'],
            ['model', '模型名称'],
            ['model-version', '模型版本'],
          ].map(([name, label]) => (
            <label className={f.field} key={name}>
              <strong>{label}</strong>
              <input name={name} required maxLength={100} />
            </label>
          ))}
        </div>
        {adapter && adapter.input_kind !== 'benchmark' && adapter.id !== 'external@1' && (
          <label className={f.field}>
            <strong>共同任务命名空间</strong>
            <input name="case-namespace" maxLength={120} pattern={caseKeyPattern} placeholder="可留空" />
            <small>跨数据集配对时填写相同的命名空间，并为共同任务使用相同任务 ID。</small>
          </label>
        )}
        {adapter?.input_kind === 'samples' && scenario && (
          <>
            <small>内部样本的模型和版本须与批次填写的一致。</small>
            <SampleInput key={plan.id} api={api} path={path} scenario={scenario} />
          </>
        )}
        {adapter?.input_kind === 'benchmark' && <BenchmarkInput key={plan.id} api={api} path={path} />}
        {adapter?.input_kind === 'json' && (
          <label className={f.field}>
            <strong>外部结果 JSON</strong>
            <textarea
              key={plan.id}
              name="source"
              rows={6}
              required
              spellCheck={false}
              placeholder={
                adapter.id === 'external@1'
                  ? JSON.stringify({
                      metrics: {
                        [plan.metric_ids[0]]: { numerator: 8, denominator: 10, known: 10, total: 12 },
                      },
                    })
                  : adapter.id === 'task-receipt@1'
                    ? JSON.stringify(
                        {
                          scenario,
                          cases: [
                            {
                              case_id: 'booking-01',
                              expected_final_state: 'REBOOKED',
                              observed_final_state: 'REBOOKED',
                              outcome_reference: 'receipt-001',
                            },
                          ],
                        },
                        null,
                        2,
                      )
                    : undefined
              }
            />
            <small>
              {adapter.id === 'external@1'
                ? '以指标 ID 为键提供分子、分母、有效数和总数。请在上传前移除原文、凭据和个人信息。'
                : adapter.id === 'task-receipt@1'
                  ? '填写当前场景的任务 ID、预期终态、观测终态及回执编号。回执缺失计为缺证。请移除原文、凭据和个人信息。'
                  : '根据所选适配器的格式提供结果 JSON。请在上传前移除凭据及无关个人信息。'}
            </small>
          </label>
        )}
        {!adapter && <p role="alert">当前配置的适配器不可用。</p>}
      </fieldset>
      <Failure message={save.error} />
      <div className={`${v.spread} ${s.editorActions}`}>
        <div>{morePlans}</div>
        <button
          className="primary"
          disabled={save.busy || !adapter || (adapter.input_kind === 'samples' && !scenario)}
        >
          {save.busy ? '正在运行并读回…' : '运行并保存'}
        </button>
      </div>
    </form>
  )
}

const gateText = { passed: '达标', failed: '未达标', unknown: '缺证', none: '无阈值' }

function MetricValue({ metric }: { metric: Outcome | null }) {
  if (!metric) return <small>未配置</small>
  return (
    <span className={s.value}>
      <strong className={s.metricValue}>{value(metric.value, metric.unit)}</strong>
      <span className={s.coverage}>
        <small>分母 {metric.denominator == null ? '—' : metric.denominator}</small>
        <small>覆盖 {metric.total == null ? '—' : (metric.known ?? '—') + '/' + metric.total}</small>
      </span>
      {metric.partial && <small>来源为部分结果</small>}
      {!!metric.missing && <small>缺证 {metric.missing}</small>}
      {!!metric.undefined && <small>无有效分母 {metric.undefined}</small>}
      {!!metric.errors && <small>算子异常 {metric.errors}</small>}
      {metric.p50 != null && <small>P50 {value(metric.p50, metric.unit)}</small>}
      {metric.p95 != null && <small>P95 {value(metric.p95, metric.unit)}</small>}
    </span>
  )
}

function BatchContext({ batch, side }: { batch: Batch; side?: 'baseline' | 'candidate' }) {
  return (
    <div className={s.batch} data-side={side}>
      {side && <span className={s.batchRole}>{side === 'baseline' ? '基线' : '候选'}</span>}
      <strong className={s.batchName}>{batch.name}</strong>
      <dl className={s.batchMeta}>
        <dt>数据集</dt>
        <dd>{scopeLabel(batch.dataset)}</dd>
        <dt>模型</dt>
        <dd>{scopeLabel(batch.model)}</dd>
        {batch.method_profile && (
          <>
            <dt>方法口径版本</dt>
            <dd>{batch.method_profile}</dd>
          </>
        )}
        {batch.dataset.case_namespace && (
          <>
            <dt>共同任务命名空间</dt>
            <dd>{batch.dataset.case_namespace}</dd>
          </>
        )}
      </dl>
    </div>
  )
}

// Only the approved aggregate fields cross the export boundary.
function exportMetric(metric: Outcome | null) {
  if (!metric) return null
  const {
    id,
    label,
    layer,
    unit,
    method,
    value,
    numerator,
    denominator,
    known,
    total,
    missing,
    undefined: undefinedCount,
    errors,
    partial,
    p50,
    p95,
    gate,
    threshold,
  } = metric
  return {
    id,
    label,
    layer,
    unit,
    method,
    value,
    numerator,
    denominator,
    known,
    total,
    missing,
    undefined: undefinedCount,
    errors,
    partial,
    p50,
    p95,
    gate,
    threshold,
  }
}

function download(filename: string, payload: unknown) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }),
  )
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 500)
}

function RunReport({ run, plan }: { run: Run; plan?: Plan }) {
  const metrics = Object.values(run.metrics)
  return (
    <div className={v.stack}>
      <BatchContext batch={run} />
      <div className={v.spread}>
        <small>
          数据来源 · {run.adapter}
          {plan ? ' · 配置 ' + plan.name : ''}
        </small>
        <button
          onClick={() =>
            download('fdg-evaluation-summary.json', { version: 1, metrics: metrics.map(exportMetric) })
          }
        >
          <Download size={16} aria-hidden="true" /> 导出汇总 JSON
        </button>
      </div>
      {layerKeys.map((layer) => {
        const rows = metrics.filter((metric) => metric.layer === layer)
        if (!rows.length) return null
        return (
          <div className={s.metricLayer} key={layer}>
            <h3>{layers[layer]}</h3>
            <div className={`table-wrap ${s.tableFrame}`}>
              <table className={`${v.table} ${s.resultTable}`} aria-label={layers[layer] + '指标'}>
                <thead>
                  <tr>
                    <th scope="col">指标</th>
                    <th scope="col">结果</th>
                    <th scope="col">阈值</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((metric) => (
                    <tr key={metric.id}>
                      <td>
                        <strong>{metric.label}</strong>
                        <small>
                          {metric.id} · {metric.method}
                        </small>
                      </td>
                      <td data-title="结果">
                        <MetricValue metric={metric} />
                      </td>
                      <td data-title="阈值">
                        <span className={s.value}>
                          <strong className={s.gate} data-gate={metric.gate}>
                            {gateText[metric.gate]}
                          </strong>
                          {metric.threshold && (
                            <small>
                              {metric.threshold.op === 'gte' ? '≥ ' : '≤ '}
                              {value(metric.threshold.value, metric.unit)}
                            </small>
                          )}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )
      })}
    </div>
  )
}

type CasePair = {
  case_id: string
  left_value: number
  right_value: number
  left_denominator: number
  right_denominator: number
  delta: number
}

function PairedCases({
  api,
  url,
  left,
  right,
  metric,
  unit,
}: {
  api: Api
  url: string
  left: string
  right: string
  metric: string
  unit: string
}) {
  const [open, setOpen] = useState(false)
  const [offsets, setOffsets] = useState([0])
  const query = new URLSearchParams({ left, right, metric, offset: String(offsets.at(-1) ?? 0) })
  const result = useResource<Page<CasePair> & { total: number }>(
    api,
    open ? url + '/compare/cases?' + query.toString() : null,
  )
  const next = result.data?.next_offset
  return (
    <details className={s.pairedCases} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>查看配对任务</summary>
      {open &&
        (result.data ? (
          <div className={s.caseList}>
            <small>共同任务 {result.data.total} 个</small>
            <ul>
              {result.data.items.map((pair) => (
                <li key={pair.case_id}>
                  <strong>
                    {pair.case_id} · {formatDifference(pair.delta, unit)}
                  </strong>
                  <small>
                    基线 {value(pair.left_value, unit)}（分母 {pair.left_denominator}） · 候选{' '}
                    {value(pair.right_value, unit)}（分母 {pair.right_denominator}）
                  </small>
                </li>
              ))}
            </ul>
            {(offsets.length > 1 || next != null) && (
              <div className={v.actions}>
                <button
                  type="button"
                  disabled={offsets.length <= 1}
                  onClick={() => setOffsets((prior) => prior.slice(0, -1))}
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={next == null}
                  onClick={() => {
                    if (next != null) setOffsets((prior) => [...prior, next])
                  }}
                >
                  下一页
                </button>
              </div>
            )}
          </div>
        ) : (
          <Pending {...result} />
        ))}
    </details>
  )
}

function CompareResult({ api, url, data }: { api: Api; url: string; data: Comparison }) {
  const { visible, toolbar } = useDeltaFilter(data.rows, (row) => {
    if (row.status === 'paired') return [row.paired_left, row.paired_right]
    if (row.status === 'same_metric') return [row.left?.value ?? null, row.right?.value ?? null]
    return [null, null]
  })
  return (
    <section className={`panel ${v.stack} ${s.surface}`} aria-label="批次对比结果">
      <div className={v.spread}>
        <h2>
          <Columns2 aria-hidden="true" />
          批次对比结果
        </h2>
        <button
          onClick={() =>
            download('fdg-evaluation-comparison.json', {
              version: 1,
              rows: data.rows.map(
                ({
                  left,
                  right,
                  id,
                  label,
                  layer,
                  unit,
                  status,
                  delta,
                  matched,
                  paired_delta,
                  paired_left,
                  paired_right,
                }) => ({
                  id,
                  label,
                  layer,
                  unit,
                  status,
                  delta,
                  matched,
                  paired_delta,
                  paired_left,
                  paired_right,
                  left: exportMetric(left),
                  right: exportMetric(right),
                }),
              ),
            })
          }
        >
          <Download size={16} aria-hidden="true" /> 导出对比摘要
        </button>
      </div>
      <div className={s.batchPair}>
        <BatchContext batch={data.left} side="baseline" />
        <BatchContext batch={data.right} side="candidate" />
      </div>
      <small className={s.comparisonNote}>
        差值以候选减基线计算。配对结果仅使用两边都有有效观测的共同任务。方向仅描述该指标的变化，不表示统计显著性。
      </small>
      {toolbar}
      {layerKeys.map((layer) => {
        const rows = visible.filter((metric) => metric.layer === layer)
        if (!rows.length) return null
        return (
          <div key={layer} className={s.metricLayer}>
            <h3>{layers[layer]}</h3>
            <div className={`table-wrap ${s.tableFrame}`}>
              <table
                className={`${v.table} ${s.resultTable} ${s.compareTable}`}
                aria-label={layers[layer] + '对比'}
              >
                <thead>
                  <tr>
                    <th scope="col">指标</th>
                    <th scope="col">基线</th>
                    <th scope="col">候选</th>
                    <th scope="col">差异与可比性</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.id}>
                      <td className={s.metricName}>
                        <strong>{row.label}</strong>
                        <small>{row.id}</small>
                      </td>
                      <td data-title="基线" className={s.comparisonSide}>
                        <MetricValue metric={row.left} />
                      </td>
                      <td data-title="候选" className={s.comparisonSide}>
                        <MetricValue metric={row.right} />
                      </td>
                      <td data-title="差异" className={s.comparisonDelta}>
                        <div className={s.value}>
                          {row.status === 'paired' ? (
                            <>
                              <MetricDelta
                                baseline={row.paired_left}
                                candidate={row.paired_right}
                                direction={batchDirection(row.id, row.left, row.right)}
                                unit={row.unit}
                                label="配对差值"
                              />
                              <small>
                                {row.matched} 个共同任务 · {value(row.paired_left, row.unit)} →{' '}
                                {value(row.paired_right, row.unit)}
                              </small>
                              <PairedCases
                                key={data.left.id + ':' + data.right.id}
                                api={api}
                                url={url}
                                left={data.left.id}
                                right={data.right.id}
                                metric={row.id}
                                unit={row.unit}
                              />
                            </>
                          ) : row.status === 'same_metric' ? (
                            <>
                              <MetricDelta
                                baseline={row.left?.value ?? null}
                                candidate={row.right?.value ?? null}
                                unit={row.unit}
                                label="汇总差值"
                              />
                              <small>同口径，未配对</small>
                            </>
                          ) : (
                            <span className="badge gray">
                              {row.status === 'incompatible' ? '指标口径不同' : '缺少一侧有效结果'}
                            </span>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )
      })}
    </section>
  )
}

function BatchOptions({ items }: { items: Batch[] }) {
  return items.map((batch) => (
    <option key={batch.id} value={batch.id}>
      {batch.name} · {scopeLabel(batch.dataset)} · {scopeLabel(batch.model)}
    </option>
  ))
}

function Compare({ api, url, batches }: { api: Api; url: string; batches: Batch[] }) {
  const [left, setLeft] = useState('')
  const [right, setRight] = useState('')
  const [query, setQuery] = useState('')
  const comparison = useResource<Comparison>(api, query ? url + '/compare?' + query : null)
  return (
    <>
      <form
        className={`panel ${v.stack} ${s.surface}`}
        aria-label="比较评测批次"
        onSubmit={(event) => {
          event.preventDefault()
          if (left && right && left !== right) setQuery(new URLSearchParams({ left, right }).toString())
        }}
      >
        <h2>
          <Columns2 aria-hidden="true" />
          批次对比
        </h2>
        <div className={s.batchPair}>
          <label className={f.field}>
            <strong>基线批次</strong>
            <select value={left} required onChange={(event) => setLeft(event.target.value)}>
              <option value="">选择基线</option>
              <BatchOptions items={batches} />
            </select>
          </label>
          <label className={f.field}>
            <strong>候选批次</strong>
            <select value={right} required onChange={(event) => setRight(event.target.value)}>
              <option value="">选择候选</option>
              <BatchOptions items={batches} />
            </select>
          </label>
        </div>
        <div className={v.spread}>
          <small>
            {left && left === right ? '请选择两个不同的批次。' : '不同数据集可按指标口径和共同任务对比。'}
          </small>
          <button className="primary" disabled={!left || !right || left === right}>
            比较批次
          </button>
        </div>
      </form>
      {query &&
        (comparison.data ? (
          <CompareResult api={api} url={url} data={comparison.data} />
        ) : (
          <Pending {...comparison} />
        ))}
    </>
  )
}

type Page<T> = { items: T[]; next_offset: number | null }

function useHistory<T extends { id: string }>(api: Api, url: string) {
  const first = useResource<Page<T>>(api, url)
  const [extra, setExtra] = useState<Page<T> | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const next = (extra ?? first.data)?.next_offset ?? null
  const items = first.data && [
    ...new Map([...first.data.items, ...(extra?.items ?? [])].map((item) => [item.id, item])).values(),
  ]
  function reload() {
    request.current?.abort()
    setExtra(null)
    setBusy(false)
    setError('')
    first.reload()
  }
  async function more() {
    if (next == null || busy) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      const data = await api<Page<T>>(url + '?offset=' + next, { signal: controller.signal })
      if (!controller.signal.aborted)
        setExtra((prior) => ({
          items: [...(prior?.items ?? []), ...data.items],
          next_offset: data.next_offset,
        }))
    } catch (cause) {
      if (!controller.signal.aborted) setError(requestError(cause))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return { items, first, reload, more, canMore: next != null, busy, error }
}

export default function EvaluationRuns({ api, path }: { api: Api; path: string }) {
  const url = path + '/evaluations'
  const catalog = useResource<{ adapters: Adapter[] }>(api, url + '/catalog')
  const plans = useHistory<Plan>(api, url + '/plans')
  const runs = useHistory<Batch>(api, url + '/runs')
  const [planId, setPlanId] = useState('')
  const [runId, setRunId] = useState('')
  const [notice, setNotice] = useState('')
  const [mode, setMode] = useState<'manual' | 'workflow'>('manual')
  const savedRuns = runs.items
  const active = savedRuns?.find((run) => run.id === runId) ?? savedRuns?.[0]
  const detail = useResource<Run>(api, active ? url + '/runs/' + encodeURIComponent(active.id) : null)
  if (!catalog.data) return <Pending {...catalog} />
  if (!catalog.data.adapters.length) return <div className={v.empty}>当前合同没有可用的评测适配器。</div>
  const navigation = (
    <div role="group" aria-label="评测方式" className={s.modeNav}>
      <button type="button" aria-pressed={mode === 'manual'} onClick={() => setMode('manual')}>
        <ClipboardList size={16} aria-hidden="true" />
        手动评测
      </button>
      <button
        type="button"
        aria-pressed={mode === 'workflow'}
        onClick={() => {
          if (mode !== 'workflow') plans.reload()
          setMode('workflow')
        }}
      >
        <Workflow size={16} aria-hidden="true" />
        自动评测编排
      </button>
    </div>
  )
  const morePlans = plans.canMore && (
    <>
      <button type="button" disabled={plans.busy} onClick={plans.more}>
        加载更多配置
      </button>
      <Failure message={plans.error} />
    </>
  )
  if (mode === 'workflow')
    return (
      <div className={v.stack}>
        {navigation}
        {plans.items ? (
          <EvaluationWorkflows<Comparison>
            api={api}
            url={url + '/workflows'}
            plans={plans.items}
            adapters={catalog.data.adapters}
            morePlans={morePlans}
            renderComparison={(data) => <CompareResult api={api} url={url} data={data} />}
          />
        ) : (
          <Pending {...plans.first} />
        )}
      </div>
    )
  return (
    <div className={v.stack}>
      {navigation}
      {notice && (
        <p className={f.notice} role="status">
          {notice}
        </p>
      )}
      <div className={s.setupGrid}>
        <PlanEditor
          api={api}
          url={url + '/plans'}
          adapters={catalog.data.adapters}
          onSaved={(plan) => {
            plans.reload()
            setPlanId(plan.id)
            setNotice('已保存评测配置。')
          }}
        />
        {plans.items ? (
          <RunEditor
            api={api}
            path={path}
            plans={plans.items}
            adapters={catalog.data.adapters}
            selected={planId}
            onPlan={setPlanId}
            morePlans={morePlans}
            onSaved={(run) => {
              runs.reload()
              setRunId(run.id)
              setNotice('已保存并核对评测批次。')
            }}
          />
        ) : (
          <Pending {...plans.first} />
        )}
      </div>
      {active && savedRuns && (
        <section className={`panel ${v.stack} ${s.surface}`} aria-label="评测批次报告">
          <label className={f.field}>
            <strong>已保存批次</strong>
            <select value={active.id} onChange={(event) => setRunId(event.target.value)}>
              <BatchOptions items={savedRuns} />
            </select>
          </label>
          {runs.canMore && (
            <div>
              <button type="button" disabled={runs.busy} onClick={runs.more}>
                加载更多批次
              </button>
              <Failure message={runs.error} />
            </div>
          )}
          {detail.data ? (
            <RunReport
              run={detail.data}
              plan={plans.items?.find((plan) => plan.id === detail.data?.plan_id)}
            />
          ) : (
            <Pending {...detail} />
          )}
        </section>
      )}
      {savedRuns ? <Compare api={api} url={url} batches={savedRuns} /> : <Pending {...runs.first} />}
    </div>
  )
}
