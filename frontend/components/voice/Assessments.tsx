'use client'

import {
  ArrowRight,
  AudioLines,
  LoaderCircle,
  ChartNoAxesCombined,
  ClipboardCheck,
  Download,
  FlaskConical,
  Headset,
  MessagesSquare,
  Plus,
  Save,
  Search,
  ShieldCheck,
  Upload,
  X,
} from 'lucide-react'
import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, describe } from '../../lib/api'
import type { Api, Session } from '../../lib/types'
import { Pending, useResource } from '../evidence/shared'
import { RevisionDiff, type RevisionChange } from '../ui/RevisionDiff'
import AssessmentTimeline, { type Bounds, type TimeSpan } from './AssessmentTimeline'
import { useRefreshWarning } from '../Shell'
import { metricDirection } from '../../lib/metric-direction'
import { MetricDelta, useDeltaFilter } from '../ui/MetricDelta'
import { DateFilter } from '../ui/DateFilter'
import type { DateRange } from '../ui/DateRangeFields'
import { ReviewProgress } from './ReviewProgress'
import { ReviewRatings } from './ReviewRatings'
import TauVoice from './TauVoice'
import EvaluationRuns from './EvaluationRuns'
import { attachment, clock, encodeAudio, useVoiceAudio } from './Calls'
import { display, type Context } from './model'
import v from './Voice.module.css'
import s from './Assessments.module.css'

type Definition = { label: string; description: string }
type EvidenceField = Definition & {
  kind: 'text' | 'number' | 'boolean' | 'text_list' | 'object_list'
  example?: unknown
  minimum?: number
  maximum?: number
}
type Scenario = {
  version: number
  label: string
  ratings: Record<string, Definition>
  evidence: Record<string, EvidenceField>
  tags: Record<string, string>
  interruption_intents?: Record<string, string>
}
type Catalog = { scenarios: Record<string, Scenario>; benchmarks?: Record<string, string> }
type Sample = {
  id: string
  scenario: string
  title: string
  model: string
  version: string
  locale: string
  rubric_version: number
  evidence: Record<string, unknown>
  duration_ms: number | null
  audio_available: boolean
  review_count: number
  my_revision?: number | null
  collection?: { dataset: { name: string; version: string; case_namespace?: string }; case_id: string }
}
type Tag = Partial<Bounds> & { key: string; turn?: number; related_turn?: number; note?: string }
type Turn = Partial<Bounds> & { role: string; text: string }
type Interruption = Bounds & {
  kind: string
  turn: number
  related_turn: number
  stop_delay_ms?: number | null
}
type Annotation = { revision: number; ratings: Record<string, number>; tags: Tag[]; note: string }
type Metric = Definition & {
  unit: string
  source: 'human' | 'automatic'
  scope?: 'sample' | 'cohort'
  value: number | null
  numerator: number | null
  denominator: number | null
}
type SampleMetric = Metric & { status: 'known' | 'missing' | 'error' | 'undefined'; reason?: string | null }
type ReportMetric = Metric & {
  known: number
  total: number
  missing: number
  errors: number
  undefined: number
  coverage: number | null
  distribution?: Record<string, number> | null
  p50?: number | null
  p95?: number | null
  p99?: number | null
  n_values?: number | null
  percentile_caution?: boolean
  status?: string
  reason?: string | null
}
type Summary = {
  total: number
  annotated: number
  reviewers: number
  metrics: Record<string, ReportMetric>
  tags: Record<string, number>
}
type SampleMeta = Pick<Sample, 'model' | 'version' | 'locale'>
type Group = Summary & SampleMeta
type Report = Summary & { groups: Group[] }
type Compare = {
  left: Group
  right: Group
  paired: Record<string, { left: number; right: number; count: number }>
  overlap: { common: number; common_keys: string[]; only_left: string[]; only_right: string[] }
}
type Detail = {
  sample: Sample
  annotation: Annotation | null
  metrics: Record<string, SampleMetric>
  interruptions?: Interruption[] | null
}
type Samples = { items: Sample[]; total: number }
type BatchResult = {
  operation: string
  total: number
  created: number
  items: { id: string; created: boolean }[]
}

const pageSize = 12
const caseKeyPattern = String.raw`[A-Za-z0-9][A-Za-z0-9_.:\/\-]{0,119}`
const samplePath = (path: string, id: string) => path + '/samples/' + encodeURIComponent(id)

function errorMessage(error: unknown) {
  if (error instanceof ApiError && Array.isArray(error.detail)) {
    const issues = error.detail.map((issue) => issue?.msg).filter((msg) => typeof msg === 'string')
    if (issues.length) return issues.join('；')
  }
  if (
    error instanceof ApiError &&
    error.detail &&
    typeof error.detail === 'object' &&
    'errors' in error.detail &&
    Array.isArray((error.detail as { errors: unknown }).errors)
  ) {
    const rows = (error.detail as { errors: { index: number; id: string; detail: string }[] }).errors
    return rows.map((row) => `第 ${row.index + 1} 条（${row.id}）：${row.detail}`).join('；')
  }
  return describe(error)
}

type ConflictInfo = { latest_revision: number; latest: Annotation | null }

function latestFrom(error: unknown): ConflictInfo | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null
  const detail = error.detail as Partial<ConflictInfo> | null
  if (!detail || typeof detail !== 'object' || typeof detail.latest_revision !== 'number') return null
  return { latest_revision: detail.latest_revision, latest: detail.latest ?? null }
}

function tagSummary(tag: Tag | undefined, spec: Scenario) {
  if (!tag) return undefined
  const parts = [spec.tags[tag.key] ?? tag.key]
  if (tag.turn != null) parts.push(`第 ${tag.turn} 轮`)
  if (tag.related_turn != null) parts.push(`关联第 ${tag.related_turn} 轮`)
  if (tag.start_ms != null || tag.end_ms != null)
    parts.push(`${tag.start_ms ?? '…'}–${tag.end_ms ?? '…'} ms`)
  return parts.join(' · ')
}

function ConflictResolution({
  draft,
  latest,
  latestRevision,
  spec,
  onAdopt,
}: {
  draft: { ratings: Record<string, number>; tags: DraftTag[]; note: string }
  latest: Annotation | null
  latestRevision: number
  spec: Scenario
  onAdopt: () => void
}) {
  const changes: RevisionChange[] = []
  const serverRatings = latest?.ratings ?? {}
  for (const key of new Set([...Object.keys(serverRatings), ...Object.keys(draft.ratings)])) {
    const before = serverRatings[key]
    const after = draft.ratings[key]
    if ((before ?? 0) === (after ?? 0)) continue
    changes.push({
      id: 'rating:' + key,
      label: spec.ratings[key]?.label ?? key,
      before: before ? before + ' 分' : undefined,
      after: after ? after + ' 分' : undefined,
    })
  }
  // Tags have no stable server id. Compare displayed positions, never the local draft ids.
  const serverTags = latest?.tags ?? []
  const noteChanged = draft.note !== (latest?.note ?? '')
  const onlyTags = !changes.length && !noteChanged
  const changedNotes: number[] = []
  if (serverTags.length !== draft.tags.length)
    changes.push({
      id: 'count',
      label: '标签数量',
      before: String(serverTags.length),
      after: String(draft.tags.length),
    })
  for (let i = 0; i < Math.max(serverTags.length, draft.tags.length); i++) {
    const before = tagSummary(serverTags[i], spec)
    const after = tagSummary(draft.tags[i], spec)
    if (before !== after) changes.push({ id: 'tag:' + i, label: '标签 ' + (i + 1), before, after })
    if ((serverTags[i]?.note ?? '') !== (draft.tags[i]?.note ?? '')) changedNotes.push(i + 1)
  }
  return (
    <div className={s.conflict} role="group" aria-label="修订冲突">
      <strong>服务器上已有 v{latestRevision}，当前草稿基于旧版本。</strong>
      {onlyTags && (
        <p>
          {changes.length || changedNotes.length
            ? '评分与说明一致，仅标签内容不同。'
            : '草稿与最新版内容一致。'}
        </p>
      )}
      <RevisionDiff changes={changes} beforeLabel={'最新版 v' + latestRevision} afterLabel="我的草稿" />
      {noteChanged && <small>标注说明有差异，内容已隐藏。</small>}
      {!!changedNotes.length && (
        <small>标签 {changedNotes.join('、')} 的证据说明有差异，内容已隐藏。</small>
      )}
      <div className="row">
        <button type="button" onClick={onAdopt}>
          以最新版为基线保留我的草稿
        </button>
        <small>
          采用后再次点击「保存标注」将提交为 v{latestRevision + 1}，不会覆盖 v{latestRevision}。
        </small>
      </div>
    </div>
  )
}

function metricValue(metric: Metric) {
  return metric.value == null ? '不可计算' : display(metric.value, metric.unit)
}

function evidenceValue(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'boolean') return value ? '是' : '否'
  return JSON.stringify(value, null, 2) ?? '未采集'
}

function EvidenceInput({ name, spec }: { name: string; spec: EvidenceField }) {
  const example = spec.example === undefined ? undefined : JSON.stringify(spec.example, null, 2)
  const [emptyTranscript, setEmptyTranscript] = useState(false)
  return (
    <div className={s.field}>
      <label className={s.field}>
        <strong>{spec.label}</strong>
        <small>{spec.description}</small>
        {spec.kind === 'number' ? (
          <input
            name={name}
            type="number"
            min={spec.minimum ?? 0}
            max={spec.maximum ?? 7200000}
            step="any"
          />
        ) : spec.kind === 'boolean' ? (
          <select name={name} defaultValue="">
            <option value="">未采集</option>
            <option value="true">是</option>
            <option value="false">否</option>
          </select>
        ) : (
          <>
            {spec.kind.endsWith('_list') && (
              <small>填写 JSON 数组。已确认没有条目时填写 []，缺证时留空。</small>
            )}
            <textarea
              name={name}
              rows={spec.kind === 'object_list' ? 3 : 2}
              placeholder={example}
              spellCheck={spec.kind === 'text'}
              disabled={emptyTranscript}
            />
          </>
        )}
      </label>
      {name === 'evidence-transcript' && (
        <label className={s.check}>
          <input
            name="empty-transcript"
            type="checkbox"
            checked={emptyTranscript}
            onChange={(e) => setEmptyTranscript(e.target.checked)}
          />
          已确认没有转写内容
        </label>
      )}
    </div>
  )
}

function readEvidence(form: FormData, spec: Scenario) {
  const evidence: Record<string, unknown> = form.has('empty-transcript') ? { transcript: '' } : {}
  for (const [key, field] of Object.entries(spec.evidence)) {
    const raw = String(form.get('evidence-' + key) ?? '').trim()
    if (!raw) continue
    if (field.kind === 'text') {
      evidence[key] = raw
    } else {
      try {
        evidence[key] = JSON.parse(raw)
      } catch {
        throw Error('请检查「' + field.label + '」的输入格式。')
      }
      if (field.kind.endsWith('_list') && !Array.isArray(evidence[key]))
        throw Error('「' + field.label + '」须填写 JSON 数组。')
    }
  }
  return evidence
}

function ImportSample({
  api,
  path,
  scenario,
  spec,
  demo,
  lastMeta,
  onClose,
  onCreated,
}: {
  api: Api
  path: string
  scenario: string
  spec: Scenario
  demo: boolean
  lastMeta?: SampleMeta
  onClose: () => void
  onCreated: (sample: Sample) => void
}) {
  const [file, setFile] = useState<File>()
  const [clipDuration, setClipDuration] = useState<number>()
  const [fileError, setFileError] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [batchText, setBatchText] = useState('')
  const [batchMode, setBatchMode] = useState(false)
  const [batchResult, setBatchResult] = useState<BatchResult>()
  const batchOperation = useRef<{ text: string; operation: string } | null>(null)
  const id = useRef('')
  const pending = useRef(false)

  async function pickFile(next: File | undefined) {
    setFileError('')
    setClipDuration(undefined)
    setFile(next)
    if (!next) return
    try {
      const clip = await attachment(next, next.name)
      setClipDuration(clip.duration)
    } catch (err) {
      setFile(undefined)
      setFileError(describe(err))
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current) return
    const form = new FormData(event.currentTarget)
    pending.current = true
    setBusy(true)
    setError('')
    try {
      if (batchMode) {
        let parsed: unknown
        try {
          parsed = JSON.parse(batchText)
        } catch {
          throw Error('批量内容须为 JSON 数组，每项是一条样本。')
        }
        if (!Array.isArray(parsed) || !parsed.length) throw Error('批量内容须为非空 JSON 数组。')
        const samples = parsed.map((item, index) => {
          if (!item || typeof item !== 'object') throw Error(`第 ${index + 1} 条不是样本对象。`)
          const row = item as Record<string, unknown>
          return {
            id: String(row.id ?? ''),
            scenario,
            title: String(row.title ?? ''),
            model: String(row.model ?? lastMeta?.model ?? ''),
            version: String(row.version ?? lastMeta?.version ?? ''),
            locale: String(row.locale ?? lastMeta?.locale ?? ''),
            evidence: (row.evidence ?? {}) as Record<string, unknown>,
            ...(row.collection != null ? { collection: row.collection } : {}),
            ...(row.duration_ms != null ? { duration_ms: Number(row.duration_ms) } : {}),
          }
        })
        if (batchOperation.current?.text !== batchText) {
          batchOperation.current = { text: batchText, operation: 'batch-' + crypto.randomUUID() }
        }
        const { operation } = batchOperation.current
        const result = await api<BatchResult>(path + '/samples/batch', {
          method: 'POST',
          body: { operation, samples },
        })
        setBatchResult(result)
        return
      }
      const evidence = readEvidence(form, spec)
      const duration = form.get('duration')
      const datasetName = String(form.get('collection-name') ?? '').trim()
      const datasetVersion = String(form.get('collection-version') ?? '').trim()
      const caseNamespace = String(form.get('collection-namespace') ?? '').trim()
      const caseId = String(form.get('collection-case') ?? '').trim()
      const archived = datasetName || datasetVersion || caseNamespace || caseId
      if (archived && !(datasetName && datasetVersion && caseId))
        throw Error('归档时请填写数据集名称、数据集版本和任务标识。')
      if (file && !form.has('authorized')) throw Error('请先确认录音的使用授权。')
      id.current ||= crypto.randomUUID()
      const meta = {
        model: String(form.get('model') ?? ''),
        version: String(form.get('version') ?? ''),
        locale: String(form.get('locale') ?? ''),
      }
      const result = await api<Sample>(path + '/samples', {
        method: 'POST',
        body: {
          id: id.current,
          scenario,
          title: form.get('title'),
          ...meta,
          evidence,
          ...(archived
            ? {
                collection: {
                  dataset: {
                    name: datasetName,
                    version: datasetVersion,
                    ...(caseNamespace ? { case_namespace: caseNamespace } : {}),
                  },
                  case_id: caseId,
                },
              }
            : {}),
          ...(!file && duration ? { duration_ms: Number(duration) } : {}),
          ...(file ? { audio_b64: await encodeAudio(file), audio_authorized: true } : {}),
        },
      })
      onCreated(result)
    } catch (error) {
      setError(errorMessage(error))
    } finally {
      pending.current = false
      setBusy(false)
    }
  }

  return (
    <form className={'panel ' + v.stack} onSubmit={save} aria-label="导入评测样本">
      <div className={v.spread}>
        <h2>导入{spec.label}样本</h2>
        <div className="row">
          <button
            type="button"
            aria-pressed={batchMode}
            onClick={() => {
              setBatchMode(!batchMode)
              setError('')
              setBatchResult(undefined)
            }}
            disabled={busy}
          >
            <Upload size={15} />
            {batchMode ? '单条导入' : '批量导入'}
          </button>
          <button type="button" onClick={onClose} disabled={busy}>
            取消导入
          </button>
        </div>
      </div>
      {demo && <p className="wb-callout warn">当前为演示项目，请仅导入测试样本。</p>}
      <p className="wb-callout">
        请先完成脱敏。手机号与邮箱会在保存时自动掩码；编号请使用不含个人信息的业务标识。
      </p>
      {batchResult ? (
        <div className={v.stack} role="status">
          <p>
            批次已导入：共 {batchResult.total} 条，新增 {batchResult.created} 条，其余为幂等复用。
          </p>
          <div className={v.end}>
            <button
              className="primary"
              type="button"
              onClick={() => {
                setBatchResult(undefined)
                setBatchText('')
                onClose()
              }}
            >
              完成
            </button>
          </div>
        </div>
      ) : (
        <fieldset className={s.form} disabled={busy}>
          {batchMode ? (
            <label className={s.field}>
              <strong>批量样本（JSON 数组）</strong>
              <small>
                每项含 id、title、model、version、locale、evidence，可选 duration_ms 和 collection。
                model/version/locale
                缺省沿用上一条单条导入的取值。同批编号不可重复；任一条无效则整批不导入并逐条报错。
              </small>
              <textarea
                rows={8}
                value={batchText}
                onChange={(e) => setBatchText(e.target.value)}
                placeholder={
                  '[\n  {"id":"case-01","title":"样本一","model":"A","version":"v1","locale":"zh-CN","evidence":{}}\n]'
                }
                required
              />
            </label>
          ) : (
            <>
              <div className={s.fields}>
                <label className={s.field}>
                  <strong>样本名称</strong>
                  <input name="title" maxLength={120} required autoFocus />
                </label>
                <label className={s.field}>
                  <strong>模型或 Agent</strong>
                  <input name="model" maxLength={100} required defaultValue={lastMeta?.model} />
                </label>
                <label className={s.field}>
                  <strong>模型版本</strong>
                  <input name="version" maxLength={100} required defaultValue={lastMeta?.version} />
                </label>
                <label className={s.field}>
                  <strong>语言或地区</strong>
                  <input
                    name="locale"
                    minLength={2}
                    maxLength={35}
                    pattern="[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
                    placeholder="zh-CN"
                    required
                    defaultValue={lastMeta?.locale}
                  />
                </label>
              </div>
              <details className={s.details}>
                <summary>归档到评测数据集</summary>
                <small>选填。自动编排按数据集取数，可用相同任务标识对齐不同模型的结果。</small>
                <div className={s.fields}>
                  <label className={s.field}>
                    <strong>数据集名称</strong>
                    <input name="collection-name" maxLength={100} />
                  </label>
                  <label className={s.field}>
                    <strong>数据集版本</strong>
                    <input name="collection-version" maxLength={100} />
                  </label>
                  <label className={s.field}>
                    <strong>任务命名空间</strong>
                    <input name="collection-namespace" maxLength={120} pattern={caseKeyPattern} />
                  </label>
                  <label className={s.field}>
                    <strong>任务标识</strong>
                    <input name="collection-case" maxLength={120} pattern={caseKeyPattern} />
                  </label>
                </div>
              </details>
              <div className={`${v.two} ${s.inputPair}`}>
                <label className={s.field}>
                  <strong>附加 WAV 音频</strong>
                  <small>16 位 PCM，8–48 kHz，单声道或双声道，最多 8 MiB 和 5 分钟。选择后立即预检。</small>
                  <input
                    type="file"
                    accept=".wav,audio/wav"
                    onChange={(event) => pickFile(event.target.files?.[0])}
                  />
                </label>
                {file ? (
                  <div className={s.field}>
                    <label className={s.check} key={file.name + file.lastModified}>
                      <input type="checkbox" name="authorized" required />
                      我已获得该音频在本项目内评测和播放的授权
                    </label>
                    <div className={v.spread}>
                      <small>
                        {file.name}
                        {clipDuration != null && ' · ' + clock(clipDuration, true)}
                      </small>
                      <button type="button" onClick={() => pickFile(undefined)}>
                        <X size={14} />
                        移除音频
                      </button>
                    </div>
                  </div>
                ) : (
                  <label className={s.field}>
                    <strong>音频时长（毫秒）</strong>
                    <small>选填。附加 WAV 时自动读取时长。</small>
                    <input name="duration" type="number" min="1" max="7200000" step="1" />
                  </label>
                )}
              </div>
              {fileError && (
                <p className="err" role="alert">
                  {fileError}
                </p>
              )}
              <div className={`${v.two} ${s.inputPair}`}>
                {Object.entries(spec.evidence).map(([key, field]) => (
                  <EvidenceInput key={key} name={'evidence-' + key} spec={field} />
                ))}
              </div>
            </>
          )}
          {error && (
            <p className="err" role="alert">
              {error}
            </p>
          )}
          <div className={v.end}>
            <button className="primary" type="submit">
              <Plus size={16} />
              {busy ? '正在导入…' : batchMode ? '导入批次' : '保存样本'}
            </button>
          </div>
        </fieldset>
      )}
    </form>
  )
}

const turnRoles: Record<string, string> = {
  user: '用户',
  assistant: 'Agent',
  agent: 'Agent',
  customer: '客户',
  tool: '工具',
  system: '系统',
}

function ConversationEvidence({
  turns,
  primary,
  related,
  busy,
  onFocus,
  onAdd,
}: {
  turns: Turn[]
  primary?: number
  related?: number
  busy: boolean
  onFocus: (turn: number) => void
  onAdd: (turn: number) => void
}) {
  const list = useRef<HTMLOListElement>(null)
  useEffect(() => {
    const container = list.current
    const row = primary && container?.querySelector<HTMLElement>('[data-turn="' + primary + '"]')
    if (!row || !container) return
    if (
      row.offsetTop < container.scrollTop ||
      row.offsetTop + row.offsetHeight > container.scrollTop + container.clientHeight
    )
      container.scrollTop = Math.max(0, row.offsetTop - container.clientHeight / 3)
  }, [primary])

  return (
    <section className={s.conversationPanel} aria-label="对话证据">
      <div className={v.spread}>
        <h3>对话轮次</h3>
        <small>{turns.length} 轮</small>
      </div>
      <ol className={s.conversation} ref={list} aria-label="按轮次查看证据">
        {turns.map((turn, index) => {
          const number = index + 1
          const label = '第 ' + number + ' 轮 · ' + (turnRoles[turn.role] ?? turn.role)
          return (
            <li
              key={number}
              data-turn={number}
              data-active={primary === number}
              data-related={related === number}
            >
              <button
                type="button"
                aria-pressed={primary === number}
                aria-label={'选择' + label}
                onClick={() => onFocus(number)}
              >
                {label}
                {related === number && <small>关联轮次</small>}
              </button>
              {turn.start_ms != null && turn.end_ms != null && (
                <small className={s.turnTiming}>
                  {clock(turn.start_ms, true)}–{clock(turn.end_ms, true)}
                </small>
              )}
              <p>{turn.text}</p>
            </li>
          )
        })}
      </ol>
      {primary != null && (
        <div className={v.spread + ' ' + s.turnActions} data-related={related != null}>
          <small>
            已选择第 {primary} 轮{related != null && ' · 关联第 ' + related + ' 轮'}
          </small>
          <button type="button" disabled={busy} onClick={() => onAdd(primary)}>
            <Plus size={15} />
            为第 {primary} 轮添加标签
          </button>
        </div>
      )}
    </section>
  )
}

function SampleEvidence({ sample, spec }: { sample: Sample; spec: Scenario }) {
  const fields = Object.entries(sample.evidence).filter(([key]) => key !== 'turns')
  if (!fields.length) return !Array.isArray(sample.evidence.turns) && <p>暂无结构化证据。</p>
  return (
    <details className={s.details}>
      <summary>
        结构化证据 <small>{fields.length} 项</small>
      </summary>
      <dl className={s.evidence}>
        {fields.map(([key, value]) => (
          <div key={key}>
            <dt>{spec.evidence[key]?.label ?? key}</dt>
            <dd>
              <pre>
                {key === 'transcript' && value === '' ? '已确认没有转写内容' : evidenceValue(value)}
              </pre>
            </dd>
          </div>
        ))}
      </dl>
    </details>
  )
}

function timeSpan(id: string, label: string, kind: TimeSpan['kind'], bounds: Partial<Bounds>): TimeSpan[] {
  const { start_ms, end_ms } = bounds
  return start_ms != null && end_ms != null && start_ms < end_ms
    ? [{ id, label, kind, start_ms, end_ms }]
    : []
}

type DraftTag = Tag & { localId: number }

const intentPrefix = 'interruption_intent_'

function InterruptionIntent({
  options,
  existing,
  disabled,
  onApply,
}: {
  options: Record<string, string>
  existing?: string
  disabled: boolean
  onApply: (key: string) => void
}) {
  const [intent, setIntent] = useState(existing?.slice(intentPrefix.length) ?? '')
  return (
    <div className={v.spread}>
      <label className={s.inline}>
        打断意图
        <select
          aria-label="打断意图"
          value={intent}
          disabled={disabled}
          onChange={(e) => setIntent(e.target.value)}
        >
          <option value="">选择意图</option>
          {Object.entries(options).map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <button
        type="button"
        disabled={disabled || !intent || existing === intentPrefix + intent}
        onClick={() => onApply(intentPrefix + intent)}
      >
        <Plus size={15} />
        {existing ? '更新打断意图' : '为打断添加意图标注'}
      </button>
    </div>
  )
}

type ReviewState = 'clean' | 'dirty' | 'saving' | 'savingNext' | 'advancing'
const writing = (state: ReviewState) => state === 'saving' || state === 'savingNext'
const leaveReview = '标注修改尚未保存，仍要离开当前样本吗？'

function ReviewSample({
  api,
  path,
  detail,
  spec,
  session,
  baselineRevision,
  state,
  onState,
  queueStatus,
  onSaved,
  onRebase,
}: {
  api: Api
  path: string
  detail: Detail
  spec: Scenario
  session: Session
  // Revision the draft is based on; advances after a save or an explicit re-base.
  baselineRevision: number
  state: ReviewState
  onState: (state: ReviewState) => void
  queueStatus: string
  onSaved: (next: Detail, advance: boolean) => void
  onRebase: (latest: Annotation | null) => void
}) {
  const { sample, annotation, metrics, interruptions } = detail
  const [ratings, setRatings] = useState(annotation?.ratings ?? {})
  const [tags, setTags] = useState<DraftTag[]>(() =>
    (annotation?.tags ?? []).map((tag, localId) => ({ ...tag, localId })),
  )
  const [note, setNote] = useState(annotation?.note ?? '')
  const busy = writing(state) || state === 'advancing'
  const goingNext = state === 'savingNext' || state === 'advancing'
  const nextButton = useRef<HTMLButtonElement>(null)
  const form = useRef<HTMLFormElement>(null)
  const [error, setError] = useState('')
  // On 409 the server returns the reviewer's latest revision and content.
  // Keep the local draft; the user compares and either re-bases onto it or re-submits.
  const [conflict, setConflict] = useState<{ latest_revision: number; latest: Annotation | null } | null>(
    null,
  )
  function markDirty() {
    onState('dirty')
    if (!conflict) setError('')
  }
  const pending = useRef(false)
  const nextTag = useRef(tags.length)
  const [focus, setFocus] = useState('')
  const evidencePanel = useRef<HTMLDivElement>(null)
  const audio = useVoiceAudio(path + '/audio', session, sample.audio_available)
  const turns = Array.isArray(sample.evidence.turns) ? (sample.evidence.turns as Turn[]) : []
  const turnCount = turns.length
  const hasDuration = sample.duration_ms != null && sample.duration_ms > 0
  const events = interruptions ?? []
  const activeTag = tags.find((tag) => focus === 'tag:' + tag.localId)
  const activeEvent = events.find(
    (event, index) =>
      focus === 'event:' + index ||
      (activeTag?.turn === event.turn && activeTag.related_turn === event.related_turn),
  )
  const activeTurn = turns.findIndex((_, index) => focus === 'turn:' + (index + 1))
  const primary = activeTag?.turn ?? activeEvent?.turn ?? (activeTurn >= 0 ? activeTurn + 1 : undefined)
  const related = activeTag?.related_turn ?? activeEvent?.related_turn
  const spans = [
    ...turns.flatMap((turn, index) =>
      timeSpan('turn:' + (index + 1), '第 ' + (index + 1) + ' 轮', 'turn', turn),
    ),
    ...events.flatMap((event, index) =>
      timeSpan('event:' + index, spec.tags[event.kind] ?? event.kind, 'event', event),
    ),
    ...tags.flatMap((tag) => timeSpan('tag:' + tag.localId, spec.tags[tag.key] ?? tag.key, 'tag', tag)),
  ]
  const duration = audio.duration || sample.duration_ms || Math.max(0, ...spans.map((span) => span.end_ms))
  const activeSpan =
    spans.find((span) => span.id === focus) ?? spans.find((span) => span.id === 'turn:' + primary)
  const canAdd = !busy && tags.length < 80 && Object.keys(spec.tags).length > 0
  const existingIntent =
    activeEvent && tags.find((tag) => tag.turn === activeEvent.turn && tag.key.startsWith(intentPrefix))

  function addTag(fields: Partial<Tag> = {}) {
    if (!canAdd) return
    markDirty()
    const localId = nextTag.current++
    setTags((prev) => [...prev, { localId, key: Object.keys(spec.tags)[0], ...fields }])
    if (fields.turn != null || fields.start_ms != null) setFocus('tag:' + localId)
  }

  function addEvent(event: Interruption, key: string) {
    if (key.startsWith(intentPrefix) && existingIntent) {
      editTag(existingIntent.localId, { key })
      setFocus('tag:' + existingIntent.localId)
      return
    }
    const includeTiming = sample.duration_ms != null && event.end_ms <= sample.duration_ms
    addTag({
      key,
      turn: event.turn,
      related_turn: event.related_turn,
      ...(includeTiming ? { start_ms: event.start_ms, end_ms: event.end_ms } : {}),
    })
  }

  function editTag(localId: number, values: Partial<Tag>) {
    markDirty()
    setTags((previous) => previous.map((tag) => (tag.localId === localId ? { ...tag, ...values } : tag)))
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current || busy || conflict) return
    const advance = (event.nativeEvent as SubmitEvent).submitter === nextButton.current
    // Re-entering the queue after a successful save never creates an extra revision.
    if (annotation && state === 'clean' && advance) {
      onSaved(detail, true)
      return
    }
    pending.current = true
    onState(advance ? 'savingNext' : 'saving')
    setError('')
    setConflict(null)
    try {
      const values = Object.fromEntries(Object.entries(ratings).filter(([, score]) => score > 0))
      if (!Object.keys(values).length && !tags.length && !note.trim())
        throw Error('请填写至少一个评分、标签或标注说明。')
      for (const tag of tags) {
        if (
          (tag.start_ms == null) !== (tag.end_ms == null) ||
          (tag.start_ms != null && tag.end_ms != null && tag.start_ms >= tag.end_ms)
        )
          throw Error('片段标签须填写起止时间，且结束时间须晚于开始时间。')
      }
      const next = await api<Detail>(path + '/annotations', {
        method: 'POST',
        body: {
          previous: baselineRevision,
          ratings: values,
          tags: tags.map(({ key, start_ms, end_ms, turn, related_turn, note }) => ({
            key,
            start_ms,
            end_ms,
            turn,
            related_turn,
            note,
          })),
          note,
        },
      })
      // Keep the draft and playback position: update in place instead of remounting.
      if (!form.current) return
      if (next.sample.id !== sample.id || !next.annotation)
        throw Error('保存回执与当前样本不一致，请重新核对。')
      onSaved(next, advance)
    } catch (error) {
      if (!form.current) return
      onState(state)
      setError(errorMessage(error))
      setConflict(latestFrom(error))
      requestAnimationFrame(() =>
        form.current?.querySelector('[role="alert"]')?.scrollIntoView({ block: 'center' }),
      )
    } finally {
      pending.current = false
    }
  }

  const optionalNumber = (raw: string) => (raw === '' ? undefined : Number(raw))
  const timeline = duration > 0 && (
    <AssessmentTimeline
      audio={audio}
      duration={duration}
      spans={spans}
      active={activeSpan}
      busy={!canAdd || !hasDuration}
      tags={tags}
      activeTag={activeTag}
      onSelectTag={(id) => setFocus(id == null ? '' : 'tag:' + id)}
      onMark={busy ? undefined : (id, field, ms) => editTag(id, { [field]: ms })}
      onInspect={(span) => setFocus(span.id)}
      onAdd={addTag}
    />
  )
  return (
    <>
      <div className={s.reviewEvidence} ref={evidencePanel}>
        {sample.scenario === 'tts' && (
          <div className={s.prompt}>
            {['reference_text', 'transcript', 'target_style'].map((key) => {
              const value = sample.evidence[key]
              return (
                typeof value === 'string' &&
                value && (
                  <div key={key}>
                    <small>{spec.evidence[key]?.label ?? key}</small>
                    <p>{value}</p>
                  </div>
                )
              )
            })}
            {!sample.audio_available && <small>没有可播放的音频，听评维度可留空。</small>}
          </div>
        )}
        {timeline && !sample.audio_available && sample.scenario === 'tts' && !spans.length ? (
          <details className={s.details}>
            <summary>手动标记时间片段</summary>
            {timeline}
          </details>
        ) : (
          timeline
        )}
        {turns.length > 0 && (
          <ConversationEvidence
            turns={turns}
            primary={primary}
            related={related}
            busy={!canAdd}
            onFocus={(turn) => setFocus('turn:' + turn)}
            onAdd={(turn) => addTag({ turn, related_turn: related })}
          />
        )}
        {activeEvent && (
          <div className={v.stack + ' ' + s.turnActions} data-related="true">
            <div className={v.spread}>
              <p>
                <strong>{spec.tags[activeEvent.kind]}</strong> · 第 {activeEvent.turn} 轮与第{' '}
                {activeEvent.related_turn} 轮
                {activeEvent.stop_delay_ms != null && ' · 让话延迟 ' + activeEvent.stop_delay_ms + ' ms'}
              </p>
              <button
                type="button"
                disabled={!canAdd}
                onClick={() => addEvent(activeEvent, activeEvent.kind)}
              >
                <Plus size={15} />
                {activeEvent.kind === 'speech_overlap' ? '为重叠添加标签' : '为打断添加标签'}
              </button>
            </div>
            {spec.interruption_intents && activeEvent.kind !== 'speech_overlap' && (
              <InterruptionIntent
                key={activeEvent.turn + '/' + (existingIntent?.key ?? '')}
                options={spec.interruption_intents}
                existing={existingIntent?.key}
                disabled={busy || (!canAdd && !existingIntent)}
                onApply={(key) => addEvent(activeEvent, key)}
              />
            )}
          </div>
        )}
        <SampleEvidence sample={sample} spec={spec} />
        <details className={s.details}>
          <summary>样本指标</summary>
          <dl className={s.sampleMetrics}>
            {Object.entries(metrics).map(([key, metric]) => (
              <div key={key}>
                <dt>{metric.label}</dt>
                <dd>
                  <strong>{metricValue(metric)}</strong>
                  {metric.reason && <small>{metric.reason}</small>}
                </dd>
              </div>
            ))}
          </dl>
        </details>
      </div>
      <form ref={form} className={s.reviewForm} onSubmit={save} aria-label="样本标注">
        <fieldset className={s.form} disabled={busy}>
          <div className={v.spread}>
            <h2>
              <ClipboardCheck />
              我的标注
            </h2>
            <small className={s.reviewStatus} data-saved={!!annotation}>
              {state === 'dirty' ? '未保存' : annotation ? '修订 v' + annotation.revision : '待标注'}
            </small>
          </div>
          <ReviewRatings
            fields={spec.ratings}
            ratings={ratings}
            disabled={busy}
            onRate={(key, score) => {
              markDirty()
              setRatings((previous) => ({ ...previous, [key]: score }))
            }}
            onSubmit={() => {
              if (!conflict && nextButton.current) form.current?.requestSubmit(nextButton.current)
            }}
          />
          {!!Object.keys(spec.tags).length && (
            <div className={s.tagList}>
              <div className={v.spread}>
                <h3>问题与证据标签</h3>
                <button type="button" disabled={!canAdd} onClick={() => addTag()}>
                  <Plus size={15} />
                  添加标签
                </button>
              </div>
              {tags.map((tag, index) => (
                <fieldset className={s.tag} key={tag.localId} data-active={focus === 'tag:' + tag.localId}>
                  <legend>标签 {index + 1}</legend>
                  <div className={s.fields}>
                    <label className={s.field}>
                      <strong>问题类型</strong>
                      <select
                        value={tag.key}
                        onChange={(e) => editTag(tag.localId, { key: e.target.value })}
                      >
                        {Object.entries(spec.tags).map(([key, label]) => (
                          <option key={key} value={key}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </label>
                    {turnCount > 0 && (
                      <label className={s.field}>
                        <strong>对话轮次</strong>
                        <select
                          aria-label="对话轮次"
                          value={tag.turn ?? ''}
                          onChange={(e) => {
                            const turn = optionalNumber(e.target.value)
                            editTag(tag.localId, {
                              turn,
                              related_turn:
                                turn && turn !== tag.related_turn ? tag.related_turn : undefined,
                            })
                          }}
                        >
                          <option value="">未定位轮次</option>
                          {Array.from({ length: turnCount }, (_, i) => {
                            const turn = (sample.evidence.turns as { text: string }[])[i]
                            const preview = turn.text.length > 18 ? turn.text.slice(0, 18) + '…' : turn.text
                            return (
                              <option key={i + 1} value={i + 1}>
                                第 {i + 1} 轮 · {preview}
                              </option>
                            )
                          })}
                        </select>
                      </label>
                    )}
                    {tag.turn != null && turnCount > 1 && (
                      <label className={s.field}>
                        <strong>关联轮次</strong>
                        <select
                          aria-label="关联轮次"
                          value={tag.related_turn ?? ''}
                          onChange={(e) =>
                            editTag(tag.localId, { related_turn: optionalNumber(e.target.value) })
                          }
                        >
                          <option value="">未关联轮次</option>
                          {turns
                            .map((_, index) => index + 1)
                            .filter((turn) => turn !== tag.turn)
                            .map((turn) => (
                              <option value={turn} key={turn}>
                                第 {turn} 轮
                              </option>
                            ))}
                        </select>
                      </label>
                    )}
                    {hasDuration && (
                      <>
                        <label className={s.field}>
                          <strong>开始（毫秒）</strong>
                          <input
                            type="number"
                            min={0}
                            max={sample.duration_ms ?? undefined}
                            step={1}
                            value={tag.start_ms ?? ''}
                            onChange={(e) =>
                              editTag(tag.localId, { start_ms: optionalNumber(e.target.value) })
                            }
                          />
                        </label>
                        <label className={s.field}>
                          <strong>结束（毫秒）</strong>
                          <input
                            type="number"
                            min={1}
                            max={sample.duration_ms ?? undefined}
                            step={1}
                            value={tag.end_ms ?? ''}
                            onChange={(e) =>
                              editTag(tag.localId, { end_ms: optionalNumber(e.target.value) })
                            }
                          />
                        </label>
                      </>
                    )}
                  </div>
                  <label className={s.field}>
                    <strong>证据说明</strong>
                    <input
                      maxLength={1000}
                      value={tag.note ?? ''}
                      onChange={(e) => editTag(tag.localId, { note: e.target.value })}
                    />
                  </label>
                  <div className={v.spread}>
                    {tag.start_ms != null || tag.turn != null ? (
                      <button
                        type="button"
                        onClick={() => {
                          setFocus('tag:' + tag.localId)
                          evidencePanel.current?.scrollIntoView({ block: 'nearest' })
                        }}
                      >
                        查看证据
                      </button>
                    ) : (
                      <span />
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        markDirty()
                        setTags((prev) => prev.filter(({ localId }) => localId !== tag.localId))
                      }}
                    >
                      移除标签
                    </button>
                  </div>
                </fieldset>
              ))}
            </div>
          )}
          <label className={s.field}>
            <strong>本次标注说明</strong>
            <small>请勿填写个人联系方式，手机号与邮箱会自动掩码。</small>
            <textarea
              rows={3}
              maxLength={2000}
              value={note}
              onChange={(e) => {
                markDirty()
                setNote(e.target.value)
              }}
            />
          </label>
          {error && (
            <div className={v.stack}>
              <p className="err" role="alert">
                {error}
              </p>
              {conflict && (
                <ConflictResolution
                  draft={{ ratings, tags, note }}
                  latest={conflict.latest}
                  latestRevision={conflict.latest_revision}
                  spec={spec}
                  onAdopt={() => {
                    // The 409 body returns the latest content without its revision;
                    // attach it so the next save is based on v{latest}, not v0.
                    onRebase(
                      conflict.latest ? { ...conflict.latest, revision: conflict.latest_revision } : null,
                    )
                    setError('')
                    setConflict(null)
                  }}
                />
              )}
            </div>
          )}
          <div className={s.saveBar}>
            <div className={s.saveActions}>
              <button
                className="fdg-action"
                type="submit"
                disabled={!!conflict}
                aria-busy={state === 'saving'}
              >
                {state === 'saving' ? (
                  <LoaderCircle className="spin" size={15} aria-hidden />
                ) : (
                  <Save size={15} aria-hidden />
                )}
                {state === 'saving' ? '保存中…' : '保存标注'}
              </button>
              <button
                className="primary fdg-action"
                type="submit"
                ref={nextButton}
                disabled={!!conflict}
                aria-busy={goingNext}
                aria-keyshortcuts="Control+Enter Meta+Enter"
              >
                {state === 'savingNext'
                  ? '正在保存…'
                  : state === 'advancing'
                    ? '读取待标…'
                    : annotation && state === 'clean'
                      ? '下一条待标'
                      : '保存并下一条'}
                {goingNext ? (
                  <LoaderCircle className="spin" size={15} aria-hidden />
                ) : (
                  <ArrowRight size={15} aria-hidden />
                )}
              </button>
            </div>
            <small role="status">{queueStatus || 'Ctrl / ⌘ + Enter · 继续当前筛选下我未标注的样本'}</small>
          </div>
        </fieldset>
      </form>
    </>
  )
}

function statusBadge(metric: ReportMetric) {
  if (metric.errors > 0) return <span className="badge bad">算子异常 {metric.errors}</span>
  if (metric.value == null && metric.undefined > 0) return <span className="badge warn">零分母</span>
  if (metric.value == null) return <span className="badge warn">待补证</span>
  return null
}

function CoverageTable({ metrics }: { metrics: Summary['metrics'] }) {
  return (
    <div className="table-wrap">
      <table className={v.table}>
        <thead>
          <tr>
            <th scope="col">指标与口径</th>
            <th scope="col">结果</th>
            <th scope="col">可判样本 / 总计</th>
            <th scope="col">缺证 / 异常 / 零分母</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(metrics).map(([key, metric]) => (
            <tr key={key}>
              <td>
                <strong>{metric.label}</strong>
                <small>{metric.description}</small>
                <small>
                  {metric.source === 'human' ? '人工标注' : '自动算子'}
                  {metric.scope === 'cohort' && ' · 组级'} · {key}
                </small>
              </td>
              <td data-title="结果">
                <strong>{metricValue(metric)}</strong> {statusBadge(metric)}
                {metric.numerator != null && metric.denominator != null && (
                  <small>
                    分子 / 分母 {display(metric.numerator)} / {display(metric.denominator)}
                  </small>
                )}
                {metric.p50 != null && <small>P50 {display(metric.p50, metric.unit)}</small>}
                {metric.p95 != null && <small>P95 {display(metric.p95, metric.unit)}</small>}
                {metric.p99 != null && <small>P99 {display(metric.p99, metric.unit)}</small>}
                {metric.percentile_caution && (
                  <small>分位数样本不足 20，P95/P99 接近最大值，仅供诊断。</small>
                )}
                {metric.distribution && (
                  <small>
                    {Object.entries(metric.distribution)
                      .map(([score, count]) => score + ' 分：' + count)
                      .join(' · ')}
                  </small>
                )}
              </td>
              <td data-title="可判样本 / 总计">
                {metric.scope === 'cohort' ? '组级统计' : metric.known + ' / ' + metric.total}
                {metric.coverage != null && <small>覆盖 {display(metric.coverage, '%')}</small>}
              </td>
              <td data-title="缺证 / 异常 / 零分母">
                {metric.missing} / {metric.errors} / {metric.undefined}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function CompareView({ data }: { data: Compare }) {
  const keys = Object.keys(data.left.metrics).filter((key) => key in data.right.metrics)
  const { visible, toolbar } = useDeltaFilter(keys, (key) => {
    const pair = data.paired[key]
    return pair ? [pair.left, pair.right] : [null, null]
  })
  return (
    <div className={v.stack}>
      <p role="status">
        共同输入 {data.overlap.common} 个 · 仅基线 {data.overlap.only_left.length} · 仅候选{' '}
        {data.overlap.only_right.length}。两侧显示各组全量结果。Δ 只比较同语种、两侧各有一条且都可判的输入。
        没有可比输入或指标为组级统计时显示“—”。方向仅描述该指标的变化，不表示统计显著性。
      </p>
      {toolbar}
      <div className="table-wrap">
        <table className={v.table + ' ' + s.comparison} aria-label="场景配对对比">
          <thead>
            <tr>
              <th scope="col">指标</th>
              <th scope="col">
                基线 {data.left.model} · {data.left.version}
              </th>
              <th scope="col">
                候选 {data.right.model} · {data.right.version}
              </th>
              <th scope="col">Δ（候选 − 基线）</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((key) => {
              const left = data.left.metrics[key]
              const right = data.right.metrics[key]
              const paired = data.paired[key]
              return (
                <tr key={key}>
                  <td>
                    <strong>{left.label}</strong>
                    <small>{key}</small>
                  </td>
                  <td data-title="基线">
                    <div>
                      {metricValue(left)}
                      {left.scope !== 'cohort' && (
                        <small>
                          可判 {left.known}/{left.total}
                        </small>
                      )}
                    </div>
                  </td>
                  <td data-title="候选">
                    <div>
                      {metricValue(right)}
                      {right.scope !== 'cohort' && (
                        <small>
                          可判 {right.known}/{right.total}
                        </small>
                      )}
                    </div>
                  </td>
                  <td>
                    {paired ? (
                      <>
                        <MetricDelta
                          baseline={paired.left}
                          candidate={paired.right}
                          unit={left.unit}
                          direction={metricDirection(key)}
                          upperBound={left.unit === '分' && left.source === 'human' ? 5 : undefined}
                        />
                        <small>
                          配对 {paired.count} 个 · {display(paired.left, left.unit)} →{' '}
                          {display(paired.right, right.unit)}
                        </small>
                      </>
                    ) : (
                      <small>— {left.scope === 'cohort' ? '组级统计' : '无可判配对'}</small>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function ReportView({
  data,
  spec,
  api,
  path,
  scenario,
}: {
  data: Report
  spec: Scenario
  api: Api
  path: string
  scenario: string
}) {
  const [selected, setSelected] = useState('')
  const [left, setLeft] = useState('')
  const [right, setRight] = useState('')
  const groupKey = (group: Group) => JSON.stringify([group.model, group.version, group.locale])
  const group = data.groups.find((item) => groupKey(item) === selected)
  const summary = group ?? data
  const baseline = data.groups.find((item) => groupKey(item) === left)
  const candidate = data.groups.find((item) => groupKey(item) === right)
  const sameLocale = baseline?.locale === candidate?.locale
  const comparing = baseline && candidate && sameLocale && left !== right
  const compare = useResource<Compare>(
    api,
    comparing
      ? path +
          '/compare?' +
          new URLSearchParams({
            scenario,
            left_model: baseline.model,
            left_version: baseline.version,
            right_model: candidate.model,
            right_version: candidate.version,
            locale: baseline.locale,
          })
      : null,
  )
  return (
    <>
      <div className={s.totals} aria-label="评测覆盖">
        <div>
          <small>样本</small>
          <strong>{summary.total}</strong>
        </div>
        <div>
          <small>已标注样本</small>
          <strong>{summary.annotated}</strong>
        </div>
        <div>
          <small>参与标注人数</small>
          <strong>{summary.reviewers}</strong>
        </div>
      </div>
      {data.groups.length > 0 && (
        <div className={s.compareRow}>
          <label className={s.inline}>
            模型 / 版本 / 语言
            <select value={group ? selected : ''} onChange={(e) => setSelected(e.target.value)}>
              <option value="">全部样本</option>
              {data.groups.map((group) => (
                <option value={groupKey(group)} key={groupKey(group)}>
                  {group.model} · {group.version} · {group.locale}
                </option>
              ))}
            </select>
          </label>
          {data.groups.length > 1 && (
            <>
              <label className={s.inline}>
                基线
                <select value={left} onChange={(e) => setLeft(e.target.value)} aria-label="对比基线">
                  <option value="">不对比</option>
                  {data.groups.map((group) => (
                    <option value={groupKey(group)} key={groupKey(group)}>
                      {group.model} · {group.version} · {group.locale}
                    </option>
                  ))}
                </select>
              </label>
              <label className={s.inline}>
                候选
                <select value={right} onChange={(e) => setRight(e.target.value)} aria-label="对比候选">
                  <option value="">未选择</option>
                  {data.groups.map((group) => (
                    <option value={groupKey(group)} key={groupKey(group)}>
                      {group.model} · {group.version} · {group.locale}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
        </div>
      )}
      {baseline && candidate && !sameLocale && (
        <p className="wb-callout warn" role="status">
          请为基线和候选选择相同的语言或地区。
        </p>
      )}
      {comparing ? (
        compare.data ? (
          <CompareView data={compare.data} />
        ) : (
          <Pending {...compare} />
        )
      ) : summary.total ? (
        <>
          <CoverageTable metrics={summary.metrics} />
          {Object.keys(summary.tags).length > 0 && (
            <div className={s.tags}>
              <h3>问题标签覆盖</h3>
              <ul>
                {Object.entries(summary.tags).map(([key, count]) => (
                  <li key={key}>
                    {spec.tags[key] ?? key} <b>{count}</b> 个样本
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      ) : (
        <div className={v.empty}>导入样本后可查看指标和覆盖情况。</div>
      )}
    </>
  )
}

function AssessmentScene({
  api,
  spec,
  scenario,
  path,
  session,
  demo,
  initialSample,
  onRoute,
}: {
  api: Api
  spec: Scenario
  scenario: string
  path: string
  session: Session
  demo: boolean
  initialSample: string
  onRoute: (scenario: string, sample: string) => void
}) {
  const [offset, setOffset] = useState(0)
  const [importing, setImporting] = useState(false)
  const [lastMeta, setLastMeta] = useState<SampleMeta>()
  const [selected, setSelected] = useState(initialSample)
  const [notice, setNotice] = useState('')
  const [query, setQuery] = useState('')
  const [dates, setDates] = useState<DateRange>(['', ''])
  const [modelFilter, setModelFilter] = useState('')
  const [scope, setScope] = useState<'all' | 'mine' | 'pending'>('all')
  const [review, setReview] = useState<ReviewState>('clean')
  const [target, setTarget] = useState(5)
  const [round, setRound] = useState<{ count: number; goal: number } | null>(null)
  const [queueStatus, setQueueStatus] = useState('')
  const locked = review === 'advancing' || writing(review)
  const dirty = review === 'dirty' || writing(review)
  useRefreshWarning(dirty ? leaveReview : '')
  const [savedDetail, setSavedDetail] = useState<Detail>()
  const detailResource = useResource<Detail>(api, selected ? samplePath(path, selected) : null)
  const fetched = detailResource.data?.sample.id === selected ? detailResource.data : undefined
  const detail = savedDetail?.sample.id === selected ? savedDetail : fetched
  const workspace = useRef<HTMLElement>(null)
  const focusRequest = useRef<{ id: string; continuous: boolean } | null>(null)
  const samples = useResource<Samples>(
    api,
    path +
      '/samples?' +
      new URLSearchParams({
        scenario,
        limit: String(pageSize),
        offset: String(offset),
        ...(query ? { q: query } : {}),
        ...(dates[0] ? { created_from: dates[0] } : {}),
        ...(dates[1] ? { created_to: dates[1] } : {}),
        ...(modelFilter ? { model: modelFilter } : {}),
        ...(scope === 'mine' ? { mine: 'true' } : scope === 'pending' ? { pending: 'true' } : {}),
      }),
  )
  const report = useResource<Report>(
    api,
    path + '/report?' + new URLSearchParams({ scenario, include_manifest: 'true' }),
  )

  useEffect(() => {
    if (!dirty) return
    const guard = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = true
    }
    function guardLink(event: MouseEvent) {
      if (
        event.defaultPrevented ||
        event.button !== 0 ||
        event.ctrlKey ||
        event.metaKey ||
        event.shiftKey ||
        event.altKey
      )
        return
      const target =
        event.target instanceof Element &&
        event.target.closest('a[href^="#"], [data-assessment-tabs] button')
      if (
        !target ||
        (target instanceof HTMLAnchorElement &&
          (target.target === '_blank' || target.hash === location.hash))
      )
        return
      if (locked || !window.confirm(leaveReview)) {
        event.preventDefault()
        event.stopPropagation()
      }
    }
    window.addEventListener('beforeunload', guard)
    document.addEventListener('click', guardLink, true)
    return () => {
      window.removeEventListener('beforeunload', guard)
      document.removeEventListener('click', guardLink, true)
    }
  }, [dirty, locked])

  // Wait for the actual review controls to mount before handing the keyboard
  // over. A frame scheduled at request time can run before React commits.
  function focusWorkspace(continuous: boolean) {
    const panel = workspace.current
    if (!panel) return
    panel.focus({ preventScroll: true })
    panel.scrollIntoView({
      behavior: continuous || matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
      block: 'start',
    })
  }
  useLayoutEffect(() => {
    const request = focusRequest.current
    if (!request || request.id !== detail?.sample.id) return
    focusRequest.current = null
    focusWorkspace(request.continuous)
  }, [detail])

  function openSample(id: string, continuous = false) {
    if (id !== selected) {
      setReview('clean')
      setSavedDetail(undefined)
      setQueueStatus('')
    }
    setSelected(id)
    setNotice('')
    onRoute(scenario, id)
    if (id === selected && detail) focusWorkspace(continuous)
    else focusRequest.current = { id, continuous }
  }

  function resetRound() {
    setRound(null)
    setOffset(0)
    setQueueStatus('')
    setNotice('')
  }

  function startQueue() {
    setReview('advancing')
    setScope('pending')
    setOffset(0)
    setQueueStatus('')
    samples.reload()
  }

  // Consume only the fresh, reviewer-scoped list. Reloading page zero also
  // fills the gap left by the saved item when the queue spans several pages.
  const advanceQueue = useEffectEvent((page: Samples | undefined) => {
    const next = page?.items[0]
    if (page && next && next.my_revision == null) {
      setRound((current) =>
        current?.count === 0 ? { count: 0, goal: Math.min(target, page.total) } : current,
      )
      openSample(next.id, true)
      setReview('clean')
      return
    }
    const message = page && !next ? '当前筛选下已无待标样本。' : '待标队列读取失败，请重试。'
    setReview('clean')
    setQueueStatus(message)
    if (!selected || !detail) setNotice(message)
    else if (page && !next && round && round.count === round.goal) focusWorkspace(true)
    setRound((current) => (current?.count ? current : null))
  })
  useEffect(() => {
    if (review !== 'advancing' || (!samples.data && !samples.error)) return
    const frame = requestAnimationFrame(() => advanceQueue(samples.data))
    return () => cancelAnimationFrame(frame)
  }, [review, samples.data, samples.error])

  function download(summaryOnly: boolean) {
    if (!report.data) return
    const { total, annotated, metrics, tags } = report.data
    const output = summaryOnly
      ? { scenario, rubric_version: spec.version, total, annotated, metrics, tags }
      : report.data
    const blob = new Blob([JSON.stringify(output, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = 'fdg-assessment-' + scenario + (summaryOnly ? '-summary' : '') + '.json'
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 500)
  }

  function refresh() {
    samples.reload()
    report.reload()
  }

  const models = [...new Set((report.data?.groups ?? []).map((item) => item.model))]
  return (
    <div className={v.stack}>
      <header className={s.sceneHead}>
        <div className={s.sceneIdentity}>
          <span className={s.sceneSymbol} aria-hidden="true">
            <AudioLines size={25} />
          </span>
          <div>
            <small>标注准则 v{spec.version}</small>
            <h2>{spec.label}评测</h2>
          </div>
        </div>
        {report.data && report.data.total > 0 && (
          <div className={s.sceneProgress}>
            <div>
              <span>标注进度</span>
              <strong>
                {report.data.annotated} <span>/ {report.data.total}</span>
              </strong>
            </div>
            <progress aria-label="标注进度" value={report.data.annotated} max={report.data.total} />
          </div>
        )}
        <div className={s.sceneActions}>
          <button
            className="primary"
            onClick={() => {
              setNotice('')
              setRound(null)
              setImporting(true)
            }}
            disabled={importing || locked || dirty}
          >
            <Plus size={16} />
            导入样本
          </button>
          <button
            onClick={() => download(true)}
            disabled={!report.data}
            title="仅导出场景汇总，省略项目、模型标识及分组"
          >
            <Download size={16} aria-hidden="true" />
            导出外发摘要
          </button>
          <button onClick={() => download(false)} disabled={!report.data}>
            <Download size={16} aria-hidden="true" />
            导出报告
          </button>
        </div>
      </header>
      {notice && (
        <p className={s.notice} role="status">
          {notice}
        </p>
      )}
      {importing && (
        <ImportSample
          {...{ api, path, scenario, spec, demo, lastMeta }}
          onClose={() => {
            setImporting(false)
            refresh()
          }}
          onCreated={(item) => {
            setLastMeta({ model: item.model, version: item.version, locale: item.locale })
            setImporting(false)
            setOffset(0)
            setNotice('样本已导入，可以开始标注。')
            refresh()
            if (!dirty && !locked) openSample(item.id)
          }}
        />
      )}
      <section className={'panel ' + v.stack + ' ' + s.library} aria-label="评测样本">
        <div className={s.libraryToolbar}>
          <h2>评测样本 {samples.data && <small className={s.count}>共 {samples.data.total} 个</small>}</h2>
          <div className={s.roundControls}>
            {round ? (
              <button
                type="button"
                className="fdg-action"
                disabled={locked}
                onClick={() => {
                  resetRound()
                  setScope('all')
                }}
              >
                结束本轮
              </button>
            ) : (
              <>
                <select
                  aria-label="每轮标注目标"
                  value={target}
                  disabled={locked}
                  onChange={(event) => setTarget(Number(event.target.value))}
                >
                  {[5, 10, 20].map((goal) => (
                    <option key={goal} value={goal}>
                      {goal} 条 / 轮
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="primary fdg-action"
                  disabled={locked || importing || dirty}
                  onClick={() => {
                    setRound({ count: 0, goal: target })
                    startQueue()
                  }}
                >
                  开始连续标注 <ArrowRight size={15} aria-hidden />
                </button>
              </>
            )}
          </div>
          <div className={s.libraryFilters}>
            <label className={s.search}>
              <Search size={15} />
              <input
                type="search"
                aria-label="搜索样本"
                disabled={locked}
                placeholder="搜索编号或名称"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value)
                  resetRound()
                }}
              />
            </label>
            <select
              aria-label="按模型过滤"
              disabled={locked}
              value={modelFilter}
              onChange={(e) => {
                setModelFilter(e.target.value)
                resetRound()
              }}
            >
              <option value="">全部模型</option>
              {models.map((model) => (
                <option key={model} value={model}>
                  {model}
                </option>
              ))}
            </select>
            <label className={s.check}>
              <input
                type="checkbox"
                disabled={locked}
                checked={scope === 'mine'}
                onChange={(e) => {
                  setScope(e.target.checked ? 'mine' : 'all')
                  resetRound()
                }}
              />
              只看我已标注
            </label>
            <label className={s.check}>
              <input
                type="checkbox"
                disabled={locked}
                checked={scope === 'pending'}
                onChange={(e) => {
                  setScope(e.target.checked ? 'pending' : 'all')
                  resetRound()
                }}
              />
              只看我待标
            </label>
            <DateFilter
              value={dates}
              disabled={locked}
              onApply={(range) => {
                setDates(range)
                resetRound()
              }}
            />
          </div>
        </div>
        {!samples.data ? (
          <Pending {...samples} />
        ) : samples.data.items.length === 0 ? (
          <div className={v.empty}>
            {query || modelFilter || dates.some(Boolean) || scope !== 'all'
              ? '没有匹配的样本，请调整过滤条件。'
              : '当前场景还没有样本。'}
          </div>
        ) : (
          <>
            <ul className={s.samples}>
              {samples.data.items.map((item) => (
                <li key={item.id} data-selected={selected === item.id}>
                  <div className={s.sampleIdentity}>
                    <strong>{item.title}</strong>
                    <small>
                      {item.model} · {item.version} · {item.locale}
                      {item.audio_available && ' · 有音频'}
                    </small>
                  </div>
                  <small className={s.sampleReview}>
                    {item.review_count ?? 0} 人标注
                    {item.my_revision != null && (
                      <span className="badge good">我已标注 v{item.my_revision}</span>
                    )}
                  </small>
                  <button
                    type="button"
                    aria-pressed={selected === item.id}
                    aria-label={'打开标注：' + item.title}
                    disabled={locked}
                    onClick={() => {
                      if (item.id === selected || !dirty || window.confirm(leaveReview)) openSample(item.id)
                    }}
                  >
                    打开标注
                  </button>
                </li>
              ))}
            </ul>
            {samples.data.total > pageSize && (
              <div className={v.end}>
                <button
                  disabled={locked || offset === 0}
                  onClick={() => setOffset((value) => value - pageSize)}
                >
                  上一页
                </button>
                <small>
                  第 {Math.floor(offset / pageSize) + 1} 页，共 {Math.ceil(samples.data.total / pageSize)}{' '}
                  页
                </small>
                <button
                  disabled={locked || offset + pageSize >= samples.data.total}
                  onClick={() => setOffset((value) => value + pageSize)}
                >
                  下一页
                </button>
              </div>
            )}
          </>
        )}
      </section>
      {selected && (
        <section
          className={'panel ' + v.stack + ' ' + s.reviewPanel}
          aria-label="标注工作区"
          data-review-workspace=""
          data-ready={!!detail}
          ref={workspace}
          tabIndex={0}
        >
          <header className={s.reviewHead}>
            {detail && (
              <div>
                <h2>{detail.sample.title}</h2>
                <small>
                  {detail.sample.model} · {detail.sample.version} · {detail.sample.locale} · 准则 v
                  {detail.sample.rubric_version}
                </small>
              </div>
            )}
            {round && <ReviewProgress {...round} />}
          </header>
          {!detail ? (
            <Pending error={detailResource.error} reload={detailResource.reload} />
          ) : (
            <ReviewSample
              key={detail.sample.id}
              {...{ api, spec, session }}
              path={samplePath(path, selected)}
              detail={detail}
              baselineRevision={detail.annotation?.revision ?? 0}
              onRebase={(latest) =>
                // Re-base on the server's latest revision; the local draft stays untouched.
                setSavedDetail({ ...detail, annotation: latest })
              }
              state={review}
              onState={(state) => {
                setReview(state)
                setNotice('')
                setQueueStatus('')
              }}
              queueStatus={queueStatus}
              onSaved={(next, advance) => {
                // Only the first server-confirmed annotation counts. Edits,
                // conflicts and continuing without a write earn no progress.
                if (!detail.annotation && next.annotation?.revision === 1) {
                  const remaining = samples.data?.total ?? target
                  setRound((current) => {
                    if (!current) return null
                    if (current.count === current.goal)
                      return { count: 1, goal: Math.min(target, Math.max(1, remaining)) }
                    return { ...current, count: current.count + 1 }
                  })
                }
                setSavedDetail(next)
                if (advance) startQueue()
                else {
                  setReview('clean')
                  setNotice('已保存标注并更新统计。')
                  samples.reload()
                }
                report.reload()
              }}
            />
          )}
        </section>
      )}
      <section className={'panel ' + v.stack + ' ' + s.analytics} aria-label="统计分析">
        <h2>
          <ChartNoAxesCombined aria-hidden="true" /> 统计分析
        </h2>
        {report.data ? (
          <ReportView data={report.data} spec={spec} api={api} path={path} scenario={scenario} />
        ) : (
          <Pending {...report} />
        )}
      </section>
    </div>
  )
}

const sceneIcons = {
  tts: AudioLines,
  service: Headset,
  qa: ShieldCheck,
  coaching: MessagesSquare,
}

export default function Assessments({ api, path: contractPath, session, board, link, hash, go }: Context) {
  const path = contractPath + '/assessments'
  const catalog = useResource<Catalog>(api, path + '/catalog')
  // Scenario and sample live in the URL: #voice/<p>/<v>/assessments/<scenario>/<sample>,
  // so refresh and shared links restore the exact view. Switching scenario goes
  // through go() to reset list state; picking a sample only pins the address bar
  // with replaceState so the list, filters and scroll position survive.
  const segments = hash.split('/')
  const routeScenario = segments[4] ?? ''
  const routeSample = segments[5] ?? ''
  const pin = (nextScenario: string, sample: string) => {
    const base = link + '/assessments/' + nextScenario
    const next = base + (sample ? '/' + encodeURIComponent(sample) : '')
    if (location.hash !== next) history.replaceState(history.state, '', next)
  }
  if (!catalog.data) return <Pending {...catalog} />
  const scenarios = catalog.data.scenarios
  const tauVoice = catalog.data.benchmarks?.['tau-voice']
  const canCompare = session.user.role === 'fde' && session.user.mode === 'full' && !session.user.is_agent
  const scenario = Object.hasOwn(scenarios, routeScenario) ? routeScenario : Object.keys(scenarios)[0]
  const selected =
    (tauVoice && routeScenario === 'tau-voice') || (canCompare && routeScenario === 'evaluation-runs')
      ? routeScenario
      : scenario
  const select = (next: string) => go(link.slice(1) + '/assessments/' + next)
  if (!scenario) return <div className={v.empty}>当前合同没有可用的评测场景。</div>
  return (
    <div className={v.stack + ' ' + s.workbench}>
      <div className={s.sceneNav} data-assessment-tabs="" role="group" aria-label="评测场景">
        <div className={s.sceneTabs}>
          {Object.entries(scenarios).map(([key, spec]) => {
            const Icon = sceneIcons[key as keyof typeof sceneIcons] ?? AudioLines
            return (
              <button key={key} aria-pressed={key === selected} onClick={() => select(key)}>
                <Icon size={16} aria-hidden="true" />
                {spec.label}
              </button>
            )
          })}
        </div>
        <div className={s.evalTabs}>
          {tauVoice && (
            <button aria-pressed={selected === 'tau-voice'} onClick={() => select('tau-voice')}>
              <FlaskConical size={16} aria-hidden="true" />
              {tauVoice}
            </button>
          )}
          {canCompare && (
            <button aria-pressed={selected === 'evaluation-runs'} onClick={() => select('evaluation-runs')}>
              <ChartNoAxesCombined size={16} aria-hidden="true" />
              评测配置与对比
            </button>
          )}
        </div>
      </div>
      {tauVoice && selected === 'tau-voice' ? (
        <TauVoice key={path} api={api} path={path + '/benchmarks/tau-voice'} />
      ) : canCompare && selected === 'evaluation-runs' ? (
        <EvaluationRuns key={path} api={api} path={path} />
      ) : (
        <AssessmentScene
          key={path + '/' + scenario}
          {...{ api, scenario, path, session }}
          spec={scenarios[scenario]}
          demo={board.contract.demo}
          initialSample={routeScenario === scenario ? routeSample : ''}
          onRoute={pin}
        />
      )}
    </div>
  )
}
