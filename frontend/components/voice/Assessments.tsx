'use client'

import { AudioLines, ClipboardCheck, Download, Plus, Save } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, describe } from '../../lib/api'
import type { Api, Session } from '../../lib/types'
import { Pending, useResource } from '../evidence/shared'
import AssessmentTimeline, { type Bounds, type TimeSpan } from './AssessmentTimeline'
import TauVoice from './TauVoice'
import EvaluationRuns from './EvaluationRuns'
import { clock, encodeAudio, useVoiceAudio } from './Calls'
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
}
type Summary = {
  total: number
  annotated: number
  reviewers: number
  metrics: Record<string, ReportMetric>
  tags: Record<string, number>
}
type Group = Summary & Pick<Sample, 'model' | 'version' | 'locale'>
type Report = Summary & { groups: Group[] }
type Detail = {
  sample: Sample
  annotation: Annotation | null
  metrics: Record<string, SampleMetric>
  interruptions?: Interruption[] | null
}
type Samples = { items: Sample[]; total: number }

const pageSize = 12
const samplePath = (path: string, id: string) => path + '/samples/' + encodeURIComponent(id)

function errorMessage(error: unknown) {
  if (error instanceof ApiError && Array.isArray(error.detail)) {
    const issues = error.detail.map((issue) => issue?.msg).filter((msg) => typeof msg === 'string')
    if (issues.length) return issues.join('；')
  }
  return describe(error)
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

function ImportSample({
  api,
  path,
  scenario,
  spec,
  demo,
  onClose,
  onCreated,
}: {
  api: Api
  path: string
  scenario: string
  spec: Scenario
  demo: boolean
  onClose: () => void
  onCreated: (sample: Sample) => void
}) {
  const [file, setFile] = useState<File>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const id = useRef('')
  const pending = useRef(false)

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current) return
    const form = new FormData(event.currentTarget)
    pending.current = true
    setBusy(true)
    setError('')
    try {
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
      const duration = form.get('duration')
      if (file && file.size > 8 * 1024 * 1024) throw Error('录音大小不能超过 8 MiB。')
      if (file && !form.has('authorized')) throw Error('请先确认录音的使用授权。')
      id.current ||= crypto.randomUUID()
      const result = await api<Sample>(path + '/samples', {
        method: 'POST',
        body: {
          id: id.current,
          scenario,
          title: form.get('title'),
          model: form.get('model'),
          version: form.get('version'),
          locale: form.get('locale'),
          evidence,
          ...(duration && !file ? { duration_ms: Number(duration) } : {}),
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
        <button type="button" onClick={onClose} disabled={busy}>
          取消导入
        </button>
      </div>
      {demo && <p className="wb-callout warn">当前为演示项目，请仅导入测试样本。</p>}
      <fieldset className={s.form} disabled={busy}>
        <div className={s.fields}>
          <label className={s.field}>
            <strong>样本名称</strong>
            <input name="title" maxLength={120} required autoFocus />
          </label>
          <label className={s.field}>
            <strong>模型或 Agent</strong>
            <input name="model" maxLength={100} required />
          </label>
          <label className={s.field}>
            <strong>模型版本</strong>
            <input name="version" maxLength={100} required />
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
            />
          </label>
        </div>
        <div className={v.two}>
          <label className={s.field}>
            <strong>附加 WAV 音频</strong>
            <small>16 位 PCM，8–48 kHz，单声道或双声道，最多 8 MiB 和 5 分钟。</small>
            <input
              type="file"
              accept=".wav,audio/wav"
              onChange={(event) => setFile(event.target.files?.[0])}
            />
          </label>
          {file ? (
            <label className={s.check} key={file.name + file.lastModified}>
              <input type="checkbox" name="authorized" required />
              我已获得该音频在本项目内评测和播放的授权
            </label>
          ) : (
            <label className={s.field}>
              <strong>音频时长（毫秒）</strong>
              <small>选填。附加 WAV 时自动读取时长。</small>
              <input name="duration" type="number" min="1" max="7200000" step="1" />
            </label>
          )}
        </div>
        <div className={v.two}>
          {Object.entries(spec.evidence).map(([key, field]) => (
            <EvidenceInput key={key} name={'evidence-' + key} spec={field} />
          ))}
        </div>
        {error && (
          <p className="err" role="alert">
            {error}
          </p>
        )}
        <div className={v.end}>
          <button className="primary" type="submit">
            <Plus size={16} />
            {busy ? '正在导入…' : '保存样本'}
          </button>
        </div>
      </fieldset>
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
    <dl className={s.evidence}>
      {fields.map(([key, value]) => (
        <div key={key}>
          <dt>{spec.evidence[key]?.label ?? key}</dt>
          <dd>
            <pre>{key === 'transcript' && value === '' ? '已确认没有转写内容' : evidenceValue(value)}</pre>
          </dd>
        </div>
      ))}
    </dl>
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

function ReviewSample({
  api,
  path,
  detail,
  spec,
  session,
  onSaved,
  onReload,
}: {
  api: Api
  path: string
  detail: Detail
  spec: Scenario
  session: Session
  onSaved: () => void
  onReload: () => void
}) {
  const { sample, annotation, metrics, interruptions } = detail
  const [ratings, setRatings] = useState(annotation?.ratings ?? {})
  const [tags, setTags] = useState<DraftTag[]>(() =>
    (annotation?.tags ?? []).map((tag, localId) => ({ ...tag, localId })),
  )
  const [note, setNote] = useState(annotation?.note ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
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
  const duration = sample.duration_ms ?? Math.max(0, ...spans.map((span) => span.end_ms))
  const activeSpan =
    spans.find((span) => span.id === focus) ?? spans.find((span) => span.id === 'turn:' + primary)
  const canAdd = !busy && tags.length < 80 && Object.keys(spec.tags).length > 0
  const existingIntent =
    activeEvent && tags.find((tag) => tag.turn === activeEvent.turn && tag.key.startsWith(intentPrefix))

  function addTag(fields: Partial<Tag> = {}) {
    if (!canAdd) return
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
    setTags((previous) => previous.map((tag) => (tag.localId === localId ? { ...tag, ...values } : tag)))
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    setConflict(false)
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
      await api<Detail>(path + '/annotations', {
        method: 'POST',
        body: {
          previous: annotation?.revision ?? 0,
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
      onSaved()
    } catch (error) {
      setError(errorMessage(error))
      setConflict(error instanceof ApiError && error.status === 409)
    } finally {
      setBusy(false)
      pending.current = false
    }
  }

  const optionalNumber = (raw: string) => (raw === '' ? undefined : Number(raw))
  return (
    <>
      <div>
        <h2>{sample.title}</h2>
        <small>
          {sample.model} · {sample.version} · {sample.locale} · 准则 v{sample.rubric_version}
        </small>
      </div>
      <div className={v.stack} ref={evidencePanel}>
        {duration > 0 && (
          <AssessmentTimeline
            audio={audio}
            duration={duration}
            spans={spans}
            active={activeSpan}
            busy={!canAdd || !hasDuration}
            onInspect={(span) => setFocus(span.id)}
            onAdd={addTag}
          />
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
      </div>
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
      <form className={v.stack} onSubmit={save} aria-label="样本标注">
        <fieldset className={s.form} disabled={busy}>
          <div className={v.spread}>
            <h2>
              <ClipboardCheck />
              我的标注
            </h2>
            <small>{annotation ? '修订 v' + annotation.revision : '待标注'}</small>
          </div>
          <p>按准则填写 1–5 分。证据不足的维度可留空。</p>
          <div className={v.two}>
            {Object.entries(spec.ratings).map(([key, field]) => (
              <label className={s.field} key={key}>
                <strong>{field.label}</strong>
                <small>{field.description}</small>
                <select
                  value={ratings[key] ?? 0}
                  onChange={(event) =>
                    setRatings((prev) => ({ ...prev, [key]: Number(event.target.value) }))
                  }
                >
                  <option value={0}>未评分</option>
                  {[1, 2, 3, 4, 5].map((score) => (
                    <option key={score} value={score}>
                      {score} 分
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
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
                          {Array.from({ length: turnCount }, (_, i) => (
                            <option key={i + 1} value={i + 1}>
                              第 {i + 1} 轮
                            </option>
                          ))}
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
                      onClick={() =>
                        setTags((prev) => prev.filter(({ localId }) => localId !== tag.localId))
                      }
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
            <textarea rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          {error && (
            <div className={v.spread}>
              <p className="err" role="alert">
                {error}
              </p>
              {conflict && (
                <button type="button" onClick={onReload}>
                  读取最新标注
                </button>
              )}
            </div>
          )}
          <div className={v.end}>
            <button className="primary" type="submit">
              <Save size={16} />
              {busy ? '正在保存…' : '保存标注'}
            </button>
          </div>
        </fieldset>
      </form>
    </>
  )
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
                  {metric.source === 'human' ? '人工标注' : '自动算子'} · {key}
                </small>
              </td>
              <td data-title="结果">
                <strong>{metricValue(metric)}</strong>
                {metric.numerator != null && metric.denominator != null && (
                  <small>
                    分子 / 分母 {display(metric.numerator)} / {display(metric.denominator)}
                  </small>
                )}
                {metric.p50 != null && <small>P50 {display(metric.p50, metric.unit)}</small>}
                {metric.p95 != null && <small>P95 {display(metric.p95, metric.unit)}</small>}
                {metric.distribution && (
                  <small>
                    {Object.entries(metric.distribution)
                      .map(([score, count]) => score + ' 分：' + count)
                      .join(' · ')}
                  </small>
                )}
              </td>
              <td data-title="可判样本 / 总计">
                {metric.known} / {metric.total}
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

function ReportView({ data, spec }: { data: Report; spec: Scenario }) {
  const [selected, setSelected] = useState('')
  const groupKey = (group: Group) => JSON.stringify([group.model, group.version, group.locale])
  const group = data.groups.find((item) => groupKey(item) === selected)
  const summary = group ?? data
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
      )}
      {summary.total ? (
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
}: {
  api: Api
  spec: Scenario
  scenario: string
  path: string
  session: Session
  demo: boolean
}) {
  const [offset, setOffset] = useState(0)
  const [importing, setImporting] = useState(false)
  const [selected, setSelected] = useState('')
  const [notice, setNotice] = useState('')
  const samples = useResource<Samples>(
    api,
    path +
      '/samples?' +
      new URLSearchParams({
        scenario,
        limit: String(pageSize),
        offset: String(offset),
      }),
  )
  const report = useResource<Report>(api, path + '/report?' + new URLSearchParams({ scenario }))
  const detail = useResource<Detail>(api, selected ? samplePath(path, selected) : null)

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

  return (
    <div className={v.stack}>
      <div className={v.spread}>
        <div>
          <h2>
            <AudioLines />
            {spec.label}评测
          </h2>
          <small>标注准则 v{spec.version}</small>
        </div>
        <div className="row">
          <button
            onClick={() => download(true)}
            disabled={!report.data}
            title="仅导出场景汇总，省略项目、模型标识及分组"
          >
            <Download size={16} />
            导出外发摘要
          </button>
          <button onClick={() => download(false)} disabled={!report.data}>
            <Download size={16} />
            导出报告
          </button>
          <button
            className="primary"
            onClick={() => {
              setNotice('')
              setImporting(true)
            }}
            disabled={importing}
          >
            <Plus size={16} />
            导入样本
          </button>
        </div>
      </div>
      {notice && (
        <p className={s.notice} role="status">
          {notice}
        </p>
      )}
      {importing && (
        <ImportSample
          {...{ api, path, scenario, spec, demo }}
          onClose={() => setImporting(false)}
          onCreated={(item) => {
            setImporting(false)
            setOffset(0)
            setSelected(item.id)
            setNotice('样本已导入，可以开始标注。')
            refresh()
          }}
        />
      )}
      <section className={'panel ' + v.stack} aria-label="评测样本">
        <h2>评测样本 {samples.data && <small>共 {samples.data.total} 个</small>}</h2>
        {!samples.data ? (
          <Pending {...samples} />
        ) : samples.data.items.length === 0 ? (
          <div className={v.empty}>当前场景还没有样本。</div>
        ) : (
          <>
            <ul className={s.samples}>
              {samples.data.items.map((item) => (
                <li key={item.id} data-selected={selected === item.id}>
                  <div>
                    <strong>{item.title}</strong>
                    <small>
                      {item.model} · {item.version} · {item.locale}
                      {item.audio_available && ' · 有音频'}
                    </small>
                  </div>
                  <small>{item.review_count ?? 0} 人标注</small>
                  <button
                    type="button"
                    aria-pressed={selected === item.id}
                    aria-label={'打开标注：' + item.title}
                    onClick={() => {
                      setSelected(item.id)
                      setNotice('')
                    }}
                  >
                    打开标注
                  </button>
                </li>
              ))}
            </ul>
            {samples.data.total > pageSize && (
              <div className={v.end}>
                <button disabled={offset === 0} onClick={() => setOffset((value) => value - pageSize)}>
                  上一页
                </button>
                <small>
                  第 {Math.floor(offset / pageSize) + 1} 页，共 {Math.ceil(samples.data.total / pageSize)}{' '}
                  页
                </small>
                <button
                  disabled={offset + pageSize >= samples.data.total}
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
        <section className={'panel ' + v.stack} aria-label="标注工作区">
          {!detail.data ? (
            <Pending {...detail} />
          ) : (
            <ReviewSample
              key={selected + '/' + (detail.data.annotation?.revision ?? 0)}
              {...{ api, spec, session }}
              path={samplePath(path, selected)}
              detail={detail.data}
              onReload={detail.reload}
              onSaved={() => {
                setNotice('已保存标注并更新统计。')
                detail.reload()
                refresh()
              }}
            />
          )}
        </section>
      )}
      <section className={'panel ' + v.stack} aria-label="统计分析">
        <h2>统计分析</h2>
        {report.data ? <ReportView data={report.data} spec={spec} /> : <Pending {...report} />}
      </section>
    </div>
  )
}

export default function Assessments({ api, path: contractPath, session, board }: Context) {
  const path = contractPath + '/assessments'
  const catalog = useResource<Catalog>(api, path + '/catalog')
  const [selected, setSelected] = useState('tts')
  if (!catalog.data) return <Pending {...catalog} />
  const scenarios = catalog.data.scenarios
  const tauVoice = catalog.data.benchmarks?.['tau-voice']
  const canCompare = session.user.role === 'fde' && session.user.mode === 'full' && !session.user.is_agent
  const scenario = Object.hasOwn(scenarios, selected) ? selected : Object.keys(scenarios)[0]
  if (!scenario) return <div className={v.empty}>当前合同没有可用的评测场景。</div>
  return (
    <div className={v.stack}>
      <div className={s.scenarios} role="group" aria-label="评测场景">
        {Object.entries(scenarios).map(([key, spec]) => (
          <button key={key} aria-pressed={key === selected} onClick={() => setSelected(key)}>
            {spec.label}
          </button>
        ))}
        {tauVoice && (
          <button aria-pressed={selected === 'tau-voice'} onClick={() => setSelected('tau-voice')}>
            {tauVoice}
          </button>
        )}
        {canCompare && (
          <button
            aria-pressed={selected === 'evaluation-runs'}
            onClick={() => setSelected('evaluation-runs')}
          >
            评测配置与对比
          </button>
        )}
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
        />
      )}
    </div>
  )
}
