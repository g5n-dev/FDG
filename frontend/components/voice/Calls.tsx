'use client'

import {
  ArrowRight,
  AudioLines,
  CheckCircle2,
  CircleAlert,
  ClipboardPaste,
  Clock3,
  FileJson,
  FileText,
  Headphones,
  ListPlus,
  Pause,
  Play,
  Plus,
  Repeat1,
  RotateCcw,
  RotateCw,
  Search,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import type { PageProps, Session } from '../../lib/types'
import { describe } from '../../lib/api'
import { Pending, samplePath, useResource } from '../evidence/shared'
import s from './Calls.module.css'

type Speaker = 'customer' | 'agent'
export type Segment = { speaker: Speaker; start_ms: number; end_ms: number; text: string }
export type Call = {
  id: string
  project_id: string
  contract_version: number
  external_id: string
  title: string
  started_at: string
  duration_ms: number
  segments: Segment[]
  resolved: boolean | null
  transferred: boolean | null
  receipt: string
  audio_available: boolean
  response_ms: number | null
  silence_ms: number
  interruptions: number
  sample_id: string
}
type BaseProps = Pick<PageProps, 'api' | 'go'>
type ImportProps = BaseProps & { projectId: string; version: number; mode: Session['user']['mode'] }
type DetailProps = BaseProps & { id: string; session: Session; projectId: string; version: number }
type AsrDraft = { model: string; segments: Omit<Segment, 'speaker'>[] }
type DraftLine = { speaker: Speaker | ''; start: string; end: string; text: string }
type Draft = {
  title: string
  external: string
  start: string
  duration: string
  resolved: string
  transferred: string
  receipt: string
  lines: DraftLine[]
}
type Attachment = { name: string; file: Blob; duration: number }
export const people = { customer: '客户', agent: '坐席' }
const wavLimit = 8 * 1024 * 1024
const jsonLimit = 12 * 1024 * 1024
const initial: Draft = {
  external: '',
  title: '',
  start: '',
  duration: '',
  resolved: '',
  transferred: '',
  receipt: '',
  lines: [],
}

export function clock(ms: number, precise = false) {
  const part = Math.max(0, Math.round(ms))
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    pad(Math.floor(part / 60000)) +
    ':' +
    pad(Math.floor(part / 1000) % 60) +
    (precise ? '.' + String(part % 1000).padStart(3, '0') : '')
  )
}
function seconds(ms: number) {
  return Number((ms / 1000).toFixed(3)) + ' 秒'
}
function localDate(iso: string) {
  const when = new Date(iso)
  if (!Number.isFinite(+when) || !/(?:Z|[+-]\d\d:\d\d)$/i.test(iso)) {
    throw Error('接通时间须为带时区的 ISO 时间。')
  }
  return new Date(+when - when.getTimezoneOffset() * 60000).toISOString().slice(0, -1)
}
function example(): Draft {
  return {
    external: 'CALL-' + crypto.randomUUID().slice(0, 8).toUpperCase(),
    title: '预约改期后的状态核对',
    start: localDate('2026-12-19T10:00:00+08:00'),
    duration: '16',
    resolved: '',
    transferred: 'false',
    receipt: '',
    lines: [
      { speaker: 'customer', start: '0.4', end: '3', text: '我刚把预约改到周日了，已经生效了吗？' },
      { speaker: 'agent', start: '3.6', end: '6.8', text: '我看到了改期申请，系统还没有返回确认结果。' },
      { speaker: 'customer', start: '7.2', end: '9.4', text: '那原来周六的预约还在吗？' },
      {
        speaker: 'agent',
        start: '10.2',
        end: '15.5',
        text: '我会再核对原预约和改期结果。请以最终确认通知为准。',
      },
    ],
  }
}

// Seconds are editable, while the contract stores exact integer milliseconds.
function millis(value: string) {
  if (!/^\d+(?:\.\d{1,3})?$/.test(value)) return NaN
  return Math.round(Number(value) * 1000)
}
function toSeconds(token: string) {
  const parts = token.split(':')
  const value = parts.reduce((total, part) => total * 60 + Number(part), 0)
  if (parts.slice(1).some((v) => Number(v) >= 60) || !Number.isFinite(value))
    throw Error('时间格式不正确。')
  return String(Math.round(value * 1000) / 1000)
}
function parseRows(raw: string): DraftLine[] {
  const lines = raw
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean)
  if (!lines.length || lines.length > 1000) throw Error('请粘贴 1 至 1,000 行转写。')
  return lines.map((line, i) => {
    const match = line.match(
      /^\[?((?:\d+:){0,2}\d+(?:\.\d{1,3})?)[\s,，|–—-]+((?:\d+:){0,2}\d+(?:\.\d{1,3})?)\]?[\s,，|]+(客户|用户|坐席|客服|customer|agent)[\s:：,，|]+(.+)$/i,
    )
    if (!match) throw Error('第 ' + (i + 1) + ' 行格式有误，请依次填写起点、终点、说话人和正文。')
    const [, start, end, speaker, text] = match
    return {
      speaker: /^(客户|用户|customer)$/i.test(speaker) ? 'customer' : 'agent',
      start: toSeconds(start),
      end: toSeconds(end),
      text: text.trim(),
    }
  })
}
function readSegments(raw: unknown): DraftLine[] {
  if (!Array.isArray(raw) || !raw.length || raw.length > 1000)
    throw Error('segments 需要包含 1 至 1,000 条转写。')
  return raw.map((row, i) => {
    if (
      !row ||
      !['customer', 'agent'].includes(row.speaker) ||
      typeof row.text !== 'string' ||
      !Number.isInteger(row.start_ms) ||
      !Number.isInteger(row.end_ms)
    ) {
      throw Error('请核对第 ' + (i + 1) + ' 句的 speaker、start_ms、end_ms 和 text。')
    }
    return {
      speaker: row.speaker,
      start: String(row.start_ms / 1000),
      end: String(row.end_ms / 1000),
      text: row.text,
    }
  })
}

function checked(lines: DraftLine[], duration: number): Segment[] {
  if (!lines.length || lines.length > 1000) throw Error('请提供 1 至 1,000 句转写。')
  let length = 0
  const sorted = lines
    .map((line, index) => {
      if (!line.speaker) throw Error('请核对第 ' + (index + 1) + ' 句的说话人。')
      const start_ms = millis(line.start),
        end_ms = millis(line.end),
        text = line.text.trim()
      if (!(start_ms >= 0 && start_ms < end_ms && end_ms <= duration)) {
        throw Error('第 ' + (index + 1) + ' 句时间有误，请核对起止顺序、通话总时长及毫秒精度。')
      }
      const n = Array.from(text).length
      if (!n || n > 4000) throw Error('第 ' + (index + 1) + ' 句需要 1 至 4,000 个字。')
      length += n
      return { segment: { speaker: line.speaker, start_ms, end_ms, text }, index }
    })
    .sort((a, b) => a.segment.start_ms - b.segment.start_ms)
  if (length > 80000) throw Error('单次通话的转写总长度不能超过 80,000 字。')
  const last = { customer: 0, agent: 0 }
  for (const { segment, index } of sorted) {
    if (segment.start_ms < last[segment.speaker])
      throw Error('第 ' + (index + 1) + ' 句与同一说话人的其他发言重叠。')
    last[segment.speaker] = segment.end_ms
  }
  if (!last.customer) throw Error('需要至少一句客户发言。')
  return sorted.map((item) => item.segment)
}

// Read the PCM samples directly. No microphone, remote codec or synthetic waveform.
export function inspectWave(bytes: ArrayBuffer, peaks = false) {
  if (!bytes.byteLength || bytes.byteLength > wavLimit) throw Error('录音不能为空或超过 8 MiB。')
  const data = new DataView(bytes)
  function tag(at: number) {
    return String.fromCharCode(...new Uint8Array(bytes, at, 4))
  }
  const invalid = '请使用 16 位 PCM WAV，1 或 2 声道，采样率 8–48 kHz。'
  if (
    data.byteLength < 44 ||
    tag(0) !== 'RIFF' ||
    tag(8) !== 'WAVE' ||
    data.getUint32(4, true) !== data.byteLength - 8
  )
    throw Error(invalid)
  let start = 0,
    bytesUsed = 0,
    channels = 0,
    sampleRate = 0
  for (let pos = 12, count = 0; pos < data.byteLength;) {
    if (++count > 256 || pos + 8 > data.byteLength) throw Error(invalid)
    const label = tag(pos)
    const length = data.getUint32(pos + 4, true)
    const chunk = pos + 8
    if (chunk + length + (length % 2) > data.byteLength) throw Error('录音文件不完整。')
    if (label === 'fmt ') {
      if (length < 16 || channels || data.getUint16(chunk + 14, true) !== 16) throw Error(invalid)
      const codec = data.getUint16(chunk, true)
      // Extensible WAV can carry several codecs. Accept only its 16-bit PCM subtype.
      const pcm =
        codec === 0xfffe &&
        length >= 40 &&
        data.getUint16(chunk + 16, true) === 22 &&
        data.getUint16(chunk + 18, true) === 16 &&
        [1, 0, 0, 0, 0, 0, 16, 0, 128, 0, 0, 170, 0, 56, 155, 113].every(
          (v, i) => data.getUint8(chunk + 24 + i) === v,
        )
      if (codec !== 1 && !pcm) throw Error(invalid)
      channels = data.getUint16(chunk + 2, true)
      sampleRate = data.getUint32(chunk + 4, true)
      if (
        ![1, 2].includes(channels) ||
        data.getUint16(chunk + 12, true) !== 2 * channels ||
        data.getUint32(chunk + 8, true) !== 2 * channels * sampleRate
      )
        throw Error(invalid)
    }
    if (label === 'data') {
      if (start || !channels) throw Error(invalid)
      start = chunk
      bytesUsed = length
    }
    pos = chunk + length + (length % 2)
  }
  if (
    !start ||
    !bytesUsed ||
    ![1, 2].includes(channels) ||
    sampleRate < 8000 ||
    sampleRate > 48000 ||
    bytesUsed % (2 * channels)
  )
    throw Error(invalid)
  const duration = Math.round((1000 * bytesUsed) / (sampleRate * 2 * channels))
  if (bytesUsed > 300 * sampleRate * 2 * channels) throw Error('携带录音的通话不能超过 300 秒。')
  const envelope = new Array<number>(peaks ? 4096 : 0).fill(0)
  if (peaks) {
    for (let offset = 0; offset < bytesUsed; offset += 2) {
      const bin = Math.floor((offset * envelope.length) / bytesUsed)
      envelope[bin] = Math.max(envelope[bin], Math.abs(data.getInt16(start + offset, true)) / 32768)
    }
  }
  return { duration, envelope }
}
export async function attachment(file: Blob, name: string): Promise<Attachment> {
  if (file.size > wavLimit) throw Error('录音大小不能超过 8 MiB。')
  const { duration } = inspectWave(await file.arrayBuffer())
  return { name, file, duration }
}
export function encodeAudio(file: Blob) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(Error('未能读取录音，请重新选择文件。'))
    reader.onload = () => resolve(String(reader.result).split(',')[1])
    reader.readAsDataURL(file)
  })
}
async function fromJson(raw: string, prior: Draft) {
  let value
  try {
    value = JSON.parse(raw)
  } catch {
    throw Error('JSON 格式错误，请检查引号、逗号和括号。')
  }
  if (Array.isArray(value))
    return { draft: { ...prior, lines: readSegments(value) }, audio: null, partial: true }
  if (!value || typeof value !== 'object') throw Error('请提供一条通话对象或转写数组。')
  const lines = readSegments(value.segments)
  for (const key of ['title', 'external_id', 'receipt', 'started_at', 'audio_wav']) {
    if (value[key] != null && typeof value[key] !== 'string') throw Error(key + ' 必须为字符串。')
  }
  for (const key of ['resolved', 'transferred']) {
    if (value[key] != null && typeof value[key] !== 'boolean')
      throw Error(key + ' 只能为 true、false 或 null。')
  }
  if (value.duration_ms != null && !Number.isInteger(value.duration_ms))
    throw Error('duration_ms 需要填写整数毫秒。')
  let audio: Attachment | null = null
  if (value.audio_wav) {
    let binary
    try {
      binary = atob(value.audio_wav)
    } catch {
      throw Error('audio_wav 请填写不含前缀的 Base64 录音。')
    }
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; ++i) bytes[i] = binary.charCodeAt(i)
    audio = await attachment(new Blob([bytes], { type: 'audio/wav' }), 'JSON 中的 WAV 录音')
  }
  const draft: Draft = {
    title: value.title ?? '',
    external: value.external_id ?? '',
    start: value.started_at ? localDate(value.started_at) : '',
    duration:
      value.duration_ms != null
        ? String(value.duration_ms / 1000)
        : audio
          ? String(audio.duration / 1000)
          : '',
    receipt: value.receipt ?? '',
    lines,
    resolved: String(value.resolved ?? ''),
    transferred: String(value.transferred ?? ''),
  }
  return { draft, audio, partial: false }
}

const Timeline = memo(function Timeline({ segments, duration }: { segments: Segment[]; duration: number }) {
  return (
    <div className={s.timeline} aria-label="双方发言分布">
      {(['customer', 'agent'] as const).map((person) => (
        <div className={s.lane} key={person} data-person={person}>
          <span>{people[person]}</span>
          <div>
            {segments
              .filter((x) => x.speaker === person)
              .map((x, i) => (
                <i
                  key={i}
                  title={
                    clock(x.start_ms, true) + ' – ' + clock(x.end_ms, true) + '　' + x.text.slice(0, 60)
                  }
                  style={{
                    left: (100 * x.start_ms) / duration + '%',
                    width: (100 * (x.end_ms - x.start_ms)) / duration + '%',
                  }}
                />
              ))}
          </div>
        </div>
      ))}
    </div>
  )
})

function Editor({ rows, change }: { rows: DraftLine[]; change: (lines: DraftLine[]) => void }) {
  const [start, setStart] = useState(0)
  const size = 20
  const first = start < rows.length ? start : Math.max(0, start - size)
  function patch(index: number, values: Partial<DraftLine>) {
    const next = [...rows]
    next[index] = { ...rows[index], ...values }
    change(next)
  }
  function add() {
    const prior = rows.at(-1)
    change([
      ...rows,
      {
        speaker: prior?.speaker === 'customer' ? 'agent' : 'customer',
        start: prior?.end || '0',
        end: '',
        text: '',
      },
    ])
    setStart(Math.floor(rows.length / size) * size)
  }
  return (
    <>
      {!rows.length && (
        <div className={s.blank}>
          <FileText size={26} />
          <b>还没有转写内容</b>
          <p>可粘贴多行记录，或逐句录入说话人、时间与原话。</p>
        </div>
      )}
      {rows.length > 0 && (
        <div className={s.editor}>
          {rows.slice(first, first + size).map((line, n) => {
            const i = first + n
            const prefix = '第 ' + (i + 1) + ' 句'
            return (
              <div key={i} className={s.editRow}>
                <span>#{i + 1}</span>
                <select
                  aria-label={prefix + '说话人'}
                  value={line.speaker}
                  data-unassigned={!line.speaker}
                  onChange={(e) => patch(i, { speaker: e.target.value as Speaker })}
                >
                  {!line.speaker && <option value="">待选择</option>}
                  <option value="customer">客户</option>
                  <option value="agent">坐席</option>
                </select>
                <input
                  type="number"
                  step="0.001"
                  min="0"
                  max="7200"
                  aria-label={prefix + '开始秒数'}
                  placeholder="开始秒"
                  value={line.start}
                  onChange={(e) => patch(i, { start: e.target.value })}
                />
                <input
                  type="number"
                  step="0.001"
                  min="0.001"
                  max="7200"
                  aria-label={prefix + '结束秒数'}
                  placeholder="结束秒"
                  value={line.end}
                  onChange={(e) => patch(i, { end: e.target.value })}
                />
                <button
                  type="button"
                  className="ghost"
                  aria-label={'删除' + prefix}
                  onClick={() => change(rows.filter((_, idx) => idx !== i))}
                >
                  <Trash2 size={15} />
                </button>
                <textarea
                  rows={2}
                  aria-label={prefix + '转写文本'}
                  value={line.text}
                  placeholder="输入原话"
                  maxLength={4000}
                  onChange={(e) => patch(i, { text: e.target.value })}
                />
              </div>
            )
          })}
        </div>
      )}
      <div className="spread">
        <button type="button" onClick={add} disabled={rows.length >= 1000}>
          <Plus size={15} />
          添加一句
        </button>
        {rows.length > size && (
          <div className="row">
            <button type="button" disabled={first === 0} onClick={() => setStart(first - size)}>
              上一页
            </button>
            <small>
              {first + 1}–{Math.min(rows.length, first + size)} / {rows.length}
            </small>
            <button
              type="button"
              disabled={first + size >= rows.length}
              onClick={() => setStart(first + size)}
            >
              下一页
            </button>
          </div>
        )}
      </div>
    </>
  )
}

function Preview({ lines, duration }: { lines: DraftLine[]; duration: number }) {
  let segments: Segment[]
  try {
    if (!(duration > 0 && duration <= 7200000)) throw Error('请先填写有效的通话总时长。')
    segments = checked(lines, duration)
  } catch (error) {
    return (
      <p className={s.warning} role="alert">
        {describe(error)}
      </p>
    )
  }
  return (
    <>
      <Timeline segments={segments} duration={duration} />
      <div className={s.transcript}>
        {segments.map((x, i) => (
          <div className={s.speech} key={i} data-person={x.speaker}>
            <b>{people[x.speaker]}</b>
            <div>
              <small>
                {clock(x.start_ms, true)} – {clock(x.end_ms, true)}
              </small>
              <p>{x.text}</p>
            </div>
          </div>
        ))}
      </div>
    </>
  )
}

export function ImportCall({ api, go, projectId, version, mode }: ImportProps) {
  const [draft, setDraft] = useState<Draft>(initial)
  const [tab, setTab] = useState<'edit' | 'paste' | 'preview'>('edit')
  const [pasted, setPasted] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [audio, setAudio] = useState<Attachment | null>(null)
  const [authorized, setAuthorized] = useState(false)
  const [suggestion, setSuggestion] = useState<AsrDraft>()
  const [generating, setGenerating] = useState(false)
  const [editorId, resetEditor] = useState(0)
  const request = useRef<AbortController | null>(null)
  const preview = useRef<HTMLAudioElement>(null)
  const missing = draft.lines.filter((x) => !x.speaker).length
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    const player = preview.current
    if (!audio || !authorized || !player) return
    const url = URL.createObjectURL(audio.file)
    player.src = url
    return () => {
      player.pause()
      player.removeAttribute('src')
      URL.revokeObjectURL(url)
    }
  }, [audio, authorized])
  const [notice, setNotice] = useState('')
  const io = mode === 'io'
  const change = (patch: Partial<Draft>) => {
    setDraft((old) => ({ ...old, ...patch }))
    setError('')
    setNotice('')
  }
  function replace(next: Draft, clip: Attachment | null, message: string) {
    if (io && (next.resolved || next.receipt.trim())) {
      throw Error('当前租户只允许导入对话。请清除 JSON 中的解决状态与业务回执。')
    }
    change(next)
    setSuggestion(undefined)
    resetEditor((n) => n + 1)
    setAudio(clip)
    setAuthorized(false)
    setTab('edit')
    setPasted('')
    setNotice(message)
  }
  async function loadFile(file: File, kind: 'audio' | 'json') {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (kind === 'audio') {
        const clip = await attachment(file, file.name)
        setSuggestion(undefined)
        setAudio(clip)
        setAuthorized(false)
        change({ duration: String(clip.duration / 1000) })
        setNotice('已按录音同步时长。请核对转写时间。')
      } else {
        if (file.size > jsonLimit) throw Error('JSON 文件超过 12 MiB，请拆分通话后导入。')
        await loadText(await file.text())
      }
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy(false)
    }
  }
  async function loadText(text: string) {
    const { draft: next, audio: clip, partial } = await fromJson(text, draft)
    replace(next, partial ? audio : clip, '已载入 ' + next.lines.length + ' 句转写。请核对后提交。')
  }
  async function parse() {
    setBusy(true)
    setError('')
    try {
      const raw = pasted.trim()
      if (raw.startsWith('{') || /^\[\s*[{\]]/.test(raw)) await loadText(raw)
      else {
        const lines = parseRows(raw)
        change({ lines })
        setTab('edit')
        setPasted('')
        setNotice('已载入 ' + lines.length + ' 句转写。')
      }
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy(false)
    }
  }
  async function generateDraft() {
    if (!authorized || !audio || busy || request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setGenerating(true)
    setError('')
    setNotice('')
    try {
      const audio_wav = await encodeAudio(audio.file)
      if (controller.signal.aborted) return
      const result = await api<AsrDraft>(
        '/api/voice/projects/' +
          encodeURIComponent(projectId) +
          '/contracts/' +
          version +
          '/transcribe-draft',
        {
          method: 'POST',
          signal: controller.signal,
          body: { audio_authorized: true, audio_wav, duration_ms: audio.duration },
        },
      )
      if (controller.signal.aborted) return
      if (!Array.isArray(result.segments) || !result.segments.length)
        throw Error('没有识别到语音，请检查录音或手工录入。')
      if (
        result.segments.length > 1000 ||
        result.segments.some(
          (x) =>
            !x ||
            !Number.isInteger(x.start_ms) ||
            !Number.isInteger(x.end_ms) ||
            x.start_ms < 0 ||
            x.start_ms >= x.end_ms ||
            x.end_ms > audio.duration ||
            typeof x.text !== 'string' ||
            !x.text.trim(),
        )
      )
        throw Error('识别结果的时间或文本无效，请检查录音后重试。')
      setSuggestion(result)
    } catch (err) {
      if (!controller.signal.aborted) setError(describe(err))
    } finally {
      request.current = null
      setGenerating(false)
      setBusy(false)
    }
  }
  function adoptDraft() {
    if (!suggestion || !authorized || !audio || busy) return
    const lines = suggestion.segments.map(({ start_ms, end_ms, text }): DraftLine => ({
      start: String(start_ms / 1000),
      end: String(end_ms / 1000),
      text,
      speaker: '',
    }))
    change({ lines, duration: String(audio.duration / 1000) })
    setTab('edit')
    resetEditor((n) => n + 1)
    setSuggestion(undefined)
    setNotice('已填入 ' + lines.length + ' 句草稿。请试听录音，逐句核对说话人、时间和正文。')
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || tab === 'paste' || missing || suggestion) return
    const form = event.currentTarget
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const duration = millis(draft.duration)
      if (!draft.title.trim() || !draft.external.trim()) throw Error('请填写通话标题和原始通话编号。')
      if (!(duration > 0 && duration <= 7200000))
        throw Error('通话时长应大于 0 秒，最长 7,200 秒，最多保留三位小数。')
      const segments = checked(draft.lines, duration)
      const receipt = draft.receipt.trim()
      if (draft.resolved && !receipt) throw Error('请提供可核验的业务回执，或将解决状态设为未知。')
      if (audio && !authorized) throw Error('请确认录音授权后再导入，或移除录音。')
      if (audio && Math.abs(audio.duration - duration) > 50)
        throw Error('通话时长与录音相差超过 50 毫秒，请重新核对。')
      const body = {
        project_id: projectId,
        contract_version: version,
        external_id: draft.external.trim(),
        title: draft.title.trim(),
        started_at: new Date(draft.start).toISOString(),
        duration_ms: duration,
        segments,
        resolved: draft.resolved ? draft.resolved === 'true' : null,
        transferred: draft.transferred ? draft.transferred === 'true' : null,
        receipt,
        ...(audio ? { audio_authorized: true, audio_wav: await encodeAudio(audio.file) } : {}),
      }
      if (!form.isConnected) return
      if (new Blob([JSON.stringify(body)]).size > jsonLimit)
        throw Error('请求超过 12 MiB，请压缩录音或只导入转写。')
      const result = await api<{ id: string }>('/api/voice/calls', { method: 'POST', body })
      if (form.isConnected)
        go(
          'voice/' +
            encodeURIComponent(projectId) +
            '/' +
            version +
            '/call/' +
            encodeURIComponent(result.id),
        )
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy(false)
    }
  }
  const controls = (
    <div className="row">
      <button type="button" onClick={() => replace(example(), null, '已填入示例转写，未附录音。')}>
        <FileText size={15} />
        填入示例
      </button>
      <label className={s.file}>
        <FileJson size={15} />
        导入 JSON
        <input
          type="file"
          aria-label="导入 JSON"
          accept=".json,application/json"
          onChange={(e) => {
            const item = e.currentTarget.files?.[0]
            e.currentTarget.value = ''
            if (item) void loadFile(item, 'json')
          }}
        />
      </label>
    </div>
  )
  return (
    <form className={s.root} onSubmit={submit} aria-busy={busy}>
      <fieldset className={s.fields} disabled={busy}>
        <section className="panel stack">
          <div className="spread">
            <h2>通话信息</h2>
            {controls}
          </div>
          <div className={s.metaGrid}>
            <label className="field">
              原始通话编号
              <input
                required
                maxLength={120}
                value={draft.external}
                placeholder="来源系统中的唯一编号"
                onChange={(e) => change({ external: e.target.value })}
              />
            </label>
            <label className="field">
              通话标题
              <input
                required
                maxLength={120}
                value={draft.title}
                placeholder="简述客户诉求"
                onChange={(e) => change({ title: e.target.value })}
              />
            </label>
            <label className="field">
              接通时间 · 本地时区
              <input
                required
                type="datetime-local"
                step="0.001"
                value={draft.start}
                onChange={(e) => change({ start: e.target.value })}
              />
            </label>
            <label className="field">
              通话时长（秒）
              <input
                type="number"
                required
                min="0.001"
                max="7200"
                step="0.001"
                placeholder="含首尾静默"
                value={draft.duration}
                onChange={(e) => change({ duration: e.target.value })}
              />
            </label>
          </div>
        </section>
        {notice && (
          <p className={s.notice} role="status">
            <CheckCircle2 size={15} />
            {notice}
          </p>
        )}
        <div className={s.columns}>
          <section className="panel stack">
            <div className="spread">
              <h2>
                分句转写 <small>{draft.lines.length} 句</small>
              </h2>
              <div className={s.tabs}>
                <button type="button" aria-pressed={tab === 'edit'} onClick={() => setTab('edit')}>
                  <ListPlus size={14} />
                  编辑
                </button>
                <button type="button" aria-pressed={tab === 'paste'} onClick={() => setTab('paste')}>
                  <ClipboardPaste size={14} />
                  粘贴转写
                </button>
                <button type="button" aria-pressed={tab === 'preview'} onClick={() => setTab('preview')}>
                  预览
                </button>
              </div>
            </div>
            {tab === 'edit' && (
              <>
                <small>按秒填写起止时间。客户与坐席可同时说话，同一人发言不能重叠。</small>
                {missing > 0 && (
                  <p className={s.warning} role="status">
                    还有 {missing} 句待选择说话人。请按录音逐一确认客户或坐席。
                  </p>
                )}
                <Editor key={editorId} rows={draft.lines} change={(lines) => change({ lines })} />
              </>
            )}
            {tab === 'preview' && <Preview lines={draft.lines} duration={millis(draft.duration)} />}
            {tab === 'paste' && (
              <>
                <label className="field">
                  每行填写起始秒、结束秒、说话人和原话
                  <textarea
                    rows={9}
                    value={pasted}
                    onChange={(e) => setPasted(e.target.value)}
                    placeholder={'0.2 2.5 客户 我想核对预约。\n3.1 5.2 坐席 好的，我来查询。'}
                  />
                </label>
                <small>也支持分秒时间、JSON 转写数组或完整通话对象。解析会替换已有内容。</small>
                <div>
                  <button type="button" className="primary" onClick={parse} disabled={!pasted.trim()}>
                    解析并替换
                  </button>
                </div>
              </>
            )}
          </section>
          <div className="stack">
            <section className="panel stack">
              <div className="spread">
                <h2>通话录音</h2>
                <small>可选</small>
              </div>
              {audio ? (
                <>
                  <div className={s.attachment}>
                    <AudioLines size={17} />
                    <div>
                      <b>{audio.name}</b>
                      <small>
                        {seconds(audio.duration)} · {(audio.file.size / 1048576).toFixed(2)} MiB
                      </small>
                    </div>
                    <button
                      type="button"
                      className="ghost"
                      aria-label="移除录音"
                      onClick={() => {
                        setAudio(null)
                        setSuggestion(undefined)
                        setAuthorized(false)
                        setError('')
                        setNotice('')
                      }}
                    >
                      <X size={16} />
                    </button>
                  </div>
                  <label className={s.consent}>
                    <input
                      type="checkbox"
                      checked={authorized}
                      onChange={(e) => {
                        setAuthorized(e.target.checked)
                        if (!e.target.checked) setSuggestion(undefined)
                        setError('')
                      }}
                    />
                    我已取得录音上传、保存和回放授权
                  </label>
                  {authorized && (
                    <audio
                      className={s.localAudio}
                      controls
                      aria-label="试听待导入录音"
                      ref={preview}
                      preload="metadata"
                    />
                  )}
                  {!suggestion ? (
                    <div className={s.draftTools}>
                      <button type="button" disabled={!authorized || busy} onClick={generateDraft}>
                        <Sparkles size={15} />
                        {generating ? '正在识别录音…' : '生成 ASR 草稿'}
                      </button>
                      <small>
                        {generating
                          ? '识别可能需要一些时间，请留在当前页。'
                          : '授权后可上传录音生成分句建议。现有转写会保留到你确认采用。'}
                      </small>
                    </div>
                  ) : (
                    <section className={s.draftPreview} aria-label="ASR 草稿预览">
                      <div className="spread">
                        <b>ASR 草稿 · {suggestion.segments.length} 句</b>
                        <small>{suggestion.model}</small>
                      </div>
                      <ol>
                        {suggestion.segments.map((part, i) => (
                          <li key={i}>
                            <button
                              type="button"
                              aria-label={'试听草稿第 ' + (i + 1) + ' 句'}
                              onClick={() => {
                                const node = preview.current
                                if (!node) return
                                node.currentTime = part.start_ms / 1000
                                node.play().catch(() => setError('无法试听录音，请检查浏览器播放权限。'))
                              }}
                            >
                              <Play size={12} />
                              {clock(part.start_ms, true)} – {clock(part.end_ms, true)}
                            </button>
                            <p>{part.text}</p>
                          </li>
                        ))}
                      </ol>
                      <small>
                        {draft.lines.length ? '采用将替换当前 ' + draft.lines.length + ' 句转写。' : ''}
                        模型未区分说话人，请逐句选择角色。
                      </small>
                      <button type="button" className="primary" onClick={adoptDraft}>
                        采用草稿并核对说话人
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setSuggestion(undefined)
                          setError('')
                        }}
                      >
                        丢弃草稿
                      </button>
                    </section>
                  )}
                </>
              ) : (
                <>
                  <label className={s.upload}>
                    <Upload size={18} />
                    选择 WAV 录音
                    <input
                      type="file"
                      aria-label="选择 WAV 录音"
                      accept=".wav,audio/wav"
                      onChange={(e) => {
                        const item = e.currentTarget.files?.[0]
                        e.currentTarget.value = ''
                        if (item) void loadFile(item, 'audio')
                      }}
                    />
                  </label>
                  <small>
                    16 位 PCM，单声道或双声道，8–48 kHz。最长 300 秒，最大 8 MiB。请先完成脱敏。
                  </small>
                </>
              )}
            </section>
            <section className="panel stack">
              <h2>业务结果</h2>
              <div className={s.pair}>
                <label className="field">
                  解决状态
                  <select
                    value={draft.resolved}
                    disabled={io}
                    onChange={(e) => change({ resolved: e.target.value })}
                  >
                    <option value="">未知</option>
                    {!io && (
                      <>
                        <option value="true">已解决</option>
                        <option value="false">未解决</option>
                      </>
                    )}
                  </select>
                </label>
                <label className="field">
                  转接情况
                  <select
                    value={draft.transferred}
                    onChange={(e) => change({ transferred: e.target.value })}
                  >
                    <option value="">未知</option>
                    <option value="true">已转接</option>
                    <option value="false">未转接</option>
                  </select>
                </label>
              </div>
              {!io && (
                <label className="field">
                  业务回执
                  <textarea
                    rows={3}
                    maxLength={500}
                    value={draft.receipt}
                    onChange={(e) => change({ receipt: e.target.value })}
                    placeholder="回执编号与可核验的处理结果"
                  />
                </label>
              )}
              <small>
                {io
                  ? '仅输入输出租户无法核验解决状态。'
                  : '没有业务回执时，请保留“未知”。转接情况单独记录。'}
              </small>
            </section>
          </div>
        </div>
        <div className={s.footer}>
          {error && (
            <p role="alert" className={s.error}>
              <CircleAlert size={16} />
              {error}
            </p>
          )}
          <div className="spread">
            <small>
              {suggestion
                ? '请先采用或丢弃 ASR 草稿。'
                : missing
                  ? '还有 ' + missing + ' 句待确认说话人。'
                  : tab === 'paste'
                    ? '请先解析粘贴的内容。'
                    : '提交后将关联当前项目的合同 v' + version + ' 和业务样本。'}
            </small>
            <button
              className="primary"
              type="submit"
              disabled={busy || tab === 'paste' || missing > 0 || !!suggestion}
            >
              {busy ? '处理中…' : '导入通话'}
              <ArrowRight size={16} />
            </button>
          </div>
        </div>
      </fieldset>
    </form>
  )
}

type Clip = { url: string; duration: number; envelope: number[]; error: string }
const emptyAudio: Clip = { url: '', duration: 0, envelope: [], error: '' }

async function recording(path: string, session: Session, signal: AbortSignal) {
  const headers = new Headers({ 'X-Tenant': session.user.tenant, 'X-CSRF-Token': session.csrf })
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await fetch(path, {
      signal,
      headers,
      cache: 'no-store',
      credentials: 'same-origin',
      redirect: 'error',
    })
    if (!response.ok) {
      await response.body?.cancel()
      throw Error(response.status === 401 ? '登录已过期，请重新登录。' : '录音不可用或无权访问。')
    }
    if (!session.view || response.headers.get('X-FDG-View') !== session.view) {
      await response.body?.cancel()
      headers.set('Cache-Control', 'no-cache')
      continue
    }
    if (Number(response.headers.get('Content-Length')) > wavLimit) {
      await response.body?.cancel()
      throw Error('录音超过本地回放限制。')
    }
    return response.arrayBuffer()
  }
  throw Error('录音与当前工作区不匹配，请刷新后重试。')
}

export function useCallAudio(id: string, session: Session, enabled: boolean) {
  return useVoiceAudio('/api/voice/calls/' + encodeURIComponent(id) + '/audio', session, enabled)
}

export function useVoiceAudio(path: string, session: Session, enabled: boolean) {
  const [attempt, setAttempt] = useState(0)
  const [current, setCurrent] = useState<Clip & { key: string }>()
  const key = JSON.stringify([session.user.tenant, session.view, path, attempt])
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    let url = ''
    recording(path, session, controller.signal)
      .then((bytes) => {
        if (controller.signal.aborted) return
        const { duration, envelope } = inspectWave(bytes, true)
        url = URL.createObjectURL(new Blob([bytes], { type: 'audio/wav' }))
        setCurrent({ key, url, duration, envelope, error: '' })
      })
      .catch((err) => {
        if (!controller.signal.aborted) setCurrent({ ...emptyAudio, key, error: describe(err) })
      })
    return () => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [enabled, key, path, session])
  const ready = enabled && current?.key === key ? current : null
  return { ...(ready ?? emptyAudio), loading: enabled && !ready, reload: () => setAttempt((x) => x + 1) }
}

type Region = { start: number; end: number; repeat: boolean }
export function usePlayback(duration: number) {
  const ref = useRef<HTMLAudioElement>(null)
  const part = useRef<Region | null>(null)
  const [position, setPosition] = useState(0)
  const [speed, setSpeed] = useState(1)
  const [playing, setPlaying] = useState(false)
  const [loop, setLoop] = useState<Region | null>(null)
  const [error, setError] = useState('')

  const seek = useCallback(
    (ms: number) => {
      const at = Math.min(duration, Math.max(0, Math.round(ms)))
      const audio = ref.current
      if (audio) audio.currentTime = at / 1000
      setPosition(at)
    },
    [duration],
  )
  const clear = useCallback(() => {
    part.current = null
    setLoop(null)
  }, [])
  const play = useCallback(() => {
    const node = ref.current
    if (!node) return
    setError('')
    node.play().catch((err) => {
      if (node.isConnected && err.name !== 'AbortError')
        setError('无法播放录音，请检查音频格式或浏览器权限。')
    })
  }, [])
  const playRange = useCallback(
    (start: number, end: number, repeat = false) => {
      const region = { start, end, repeat }
      part.current = region
      setLoop(repeat ? region : null)
      seek(start)
      play()
    },
    [seek, play],
  )
  const sync = useCallback(() => {
    const node = ref.current
    if (!node) return
    const ms = Math.round(node.currentTime * 1000)
    const segment = part.current
    if (segment && (ms >= segment.end || node.ended)) {
      if (segment.repeat) {
        seek(segment.start)
        if (node.paused) play()
      } else {
        node.pause()
        clear()
        seek(segment.end)
      }
    } else setPosition(ms)
  }, [seek, play, clear])
  useEffect(() => {
    if (!playing) return
    let handle = 0
    const tick = () => {
      sync()
      handle = requestAnimationFrame(tick)
    }
    handle = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(handle)
  }, [playing, sync])
  function toggle() {
    if (playing) ref.current?.pause()
    else {
      if (position >= duration) seek(0)
      play()
    }
  }
  function rate(value: number) {
    setSpeed(value)
    if (ref.current) ref.current.playbackRate = value
  }
  const attach = useCallback((node: HTMLAudioElement | null) => {
    if (!node) ref.current?.pause()
    ref.current = node
  }, [])
  const pause = useCallback(() => ref.current?.pause(), [])
  return {
    attach,
    position,
    seek,
    clear,
    loop,
    playing,
    setPlaying,
    toggle,
    playRange,
    sync,
    rate,
    speed,
    error,
    setError,
    pause,
  }
}

export const Wave = memo(function Wave({ envelope }: { envelope: number[] }) {
  const path = useMemo(() => {
    const segments: string[] = []
    for (let i = 0; i < 384; ++i) {
      const samples = envelope.slice(
        Math.floor((i * envelope.length) / 384),
        Math.floor(((i + 1) * envelope.length) / 384),
      )
      const half = Math.max(0.4, Math.max(0, ...samples) * 48)
      segments.push('M' + (i * 2 + 1) + ' ' + (50 - half).toFixed(2) + 'v' + (half * 2).toFixed(2))
    }
    return segments.join(' ')
  }, [envelope])
  return (
    <svg viewBox="0 0 768 100" preserveAspectRatio="none" className={s.wave} aria-hidden="true">
      <path d={path} stroke="currentColor" strokeWidth="1.35" fill="none" />
    </svg>
  )
})

export function Transport({
  clip,
  playback,
  children,
}: {
  clip: ReturnType<typeof useCallAudio>
  playback: ReturnType<typeof usePlayback>
  children?: React.ReactNode
}) {
  const { attach, clear, seek, position, setPlaying, sync, setError, playing, toggle, speed, rate, error } =
    playback
  if (clip.loading) return <small role="status">正在读取授权录音…</small>
  if (clip.error)
    return (
      <div className="row">
        <p className={s.error} role="alert">
          {clip.error}
        </p>
        <button type="button" onClick={clip.reload}>
          重试加载录音
        </button>
      </div>
    )
  if (!clip.url) return null
  function skip(ms: number) {
    clear()
    seek(position + ms)
  }
  return (
    <>
      <audio
        ref={attach}
        src={clip.url}
        preload="auto"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={sync}
        onTimeUpdate={sync}
        onError={() => setError('浏览器无法解码这段 WAV 录音。')}
      />
      <div className={s.transport}>
        <div className={s.controls}>
          <button type="button" className="ghost" aria-label="后退 5 秒" onClick={() => skip(-5000)}>
            <RotateCcw size={16} />
          </button>
          <button
            type="button"
            className={'primary ' + s.play}
            aria-label={playing ? '暂停' : '播放'}
            onClick={toggle}
          >
            {playing ? <Pause size={16} fill="currentColor" /> : <Play size={16} fill="currentColor" />}
          </button>
          <button type="button" className="ghost" aria-label="前进 5 秒" onClick={() => skip(5000)}>
            <RotateCw size={16} />
          </button>
          <span>
            {clock(position)} <small>/ {clock(clip.duration)}</small>
          </span>
        </div>
        <div className={s.speeds}>
          {children}
          <select value={speed} aria-label="播放倍速" onChange={(e) => rate(Number(e.target.value))}>
            {[0.5, 0.75, 1, 1.25, 1.5, 2].map((x) => (
              <option key={x} value={x}>
                {x}×
              </option>
            ))}
          </select>
        </div>
      </div>
      {error && (
        <p role="alert" className={s.error}>
          {error}
        </p>
      )}
    </>
  )
}

const Transcript = memo(function Transcript({
  rows,
  active,
  select,
  hasAudio,
}: {
  rows: Segment[]
  active: string
  select: (index: number) => void
  hasAudio: boolean
}) {
  const [query, setQuery] = useState('')
  const [follow, setFollow] = useState(true)
  const container = useRef<HTMLDivElement>(null)
  const index = active.split(',').filter(Boolean).map(Number)
  const last = index.at(-1)
  useEffect(() => {
    const root = container.current
    if (!root || !follow || last === undefined || query) return
    const node = root.querySelector<HTMLElement>('[data-segment="' + last + '"]')
    if (!node) return
    if (
      node.offsetTop < root.scrollTop ||
      node.offsetTop + node.offsetHeight > root.scrollTop + root.clientHeight
    ) {
      root.scrollTop = Math.max(0, node.offsetTop - root.clientHeight / 3)
    }
  }, [last, follow, query])
  const shown = rows
    .map((row, i) => ({ row, i }))
    .filter(({ row }) => row.text.toLowerCase().includes(query.trim().toLowerCase()))
  return (
    <section className="panel stack">
      <div className="spread">
        <h2>
          分句转写{' '}
          <small>
            {query ? shown.length + ' / ' : ''}
            {rows.length} 句
          </small>
        </h2>
        <div className="row">
          {hasAudio && (
            <label className={s.consent}>
              <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
              跟随播放
            </label>
          )}
          <label className={s.search}>
            <Search size={15} />
            <input
              type="search"
              aria-label="搜索转写"
              value={query}
              placeholder="搜索原话"
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>
        </div>
      </div>
      <div className={s.transcript} ref={container}>
        {shown.map(({ row, i }) => (
          <button
            className={s.speech}
            key={i}
            data-segment={i}
            data-person={row.speaker}
            aria-current={index.includes(i) || undefined}
            onClick={() => select(i)}
          >
            <b>{people[row.speaker]}</b>
            <span>
              <small>
                {clock(row.start_ms, true)} – {clock(row.end_ms, true)}
              </small>
              <span>{row.text}</span>
            </span>
          </button>
        ))}
        {!shown.length && <p className="empty">没有匹配的原话</p>}
      </div>
    </section>
  )
})

function Playback({ call, session }: { call: Call; session: Session }) {
  const clip = useCallAudio(call.id, session, call.audio_available)
  const p = usePlayback(clip.duration || call.duration_ms)
  const position = p.position
  const current: number[] = []
  call.segments.forEach((row, i) => {
    if (row.start_ms <= position && row.end_ms > position) current.push(i)
  })
  const [selected, setSelected] = useState<number | null>(null)
  const currentIndex = selected != null && current.includes(selected) ? selected : current.at(-1)
  const nearest = currentIndex ?? call.segments.findIndex((row) => row.start_ms >= position)
  const chosen = call.segments[nearest >= 0 ? nearest : call.segments.length - 1]
  const { seek, clear, playRange, loop } = p
  const select = useCallback(
    (i: number) => {
      const line = call.segments[i]
      setSelected(i)
      if (loop) playRange(line.start_ms, line.end_ms, true)
      else {
        clear()
        seek(line.start_ms)
      }
    },
    [loop, clear, seek, playRange, call.segments],
  )
  const percentage = Math.min(100, (position * 100) / call.duration_ms)
  return (
    <div className="stack">
      <section className="panel stack">
        <div className="spread">
          <h2>
            <Headphones size={17} />
            {call.audio_available ? '录音回放' : '发言时间轴'}
          </h2>
          <small>{clip.url ? '点击时间轴或转写定位' : clock(call.duration_ms, true)}</small>
        </div>
        {clip.url && (
          <div className={s.scrubber}>
            <Wave envelope={clip.envelope} />
            <div className={s.played} style={{ width: percentage + '%' }} />
            <input
              type="range"
              min={0}
              max={clip.duration}
              step={1}
              aria-label="回放位置"
              aria-valuetext={clock(position, true)}
              value={position}
              onChange={(e) => {
                clear()
                seek(Number(e.target.value))
              }}
            />
          </div>
        )}
        <Timeline segments={call.segments} duration={call.duration_ms} />
        {!call.audio_available && <p className={s.notice}>仅有转写，未附录音。时间轴来自分句起止记录。</p>}
        <Transport clip={clip} playback={p}>
          {chosen && (
            <button
              type="button"
              aria-pressed={!!loop}
              onClick={() => (loop ? clear() : playRange(chosen.start_ms, chosen.end_ms, true))}
            >
              <Repeat1 size={15} />
              单句循环
            </button>
          )}
        </Transport>
      </section>
      <Transcript rows={call.segments} active={current.join(',')} select={select} hasAudio={!!clip.url} />
    </div>
  )
}

export function CallDetail({ api, go, session, id, projectId, version }: DetailProps) {
  const state = useResource<Call>(api, '/api/voice/calls/' + encodeURIComponent(id))
  const call = state.data
  if (!call)
    return (
      <section className="panel">
        <Pending {...state} />
      </section>
    )
  if (call.id !== id || call.project_id !== projectId || call.contract_version !== version) {
    return (
      <p role="alert" className="err">
        这条通话不属于当前项目或合同版本，请返回项目重新选择。
      </p>
    )
  }
  const base = 'voice/' + encodeURIComponent(projectId) + '/' + version
  const suffix = '/' + encodeURIComponent(id)
  const known = session.user.mode === 'full' && !!call.receipt && call.resolved !== null
  return (
    <div className={s.root}>
      <header className={s.title}>
        <div>
          <h2>{call.title}</h2>
          <small>
            {call.external_id}　·　{new Date(call.started_at).toLocaleString('zh-CN', { hour12: false })}
          </small>
        </div>
        <div className="row">
          <button type="button" onClick={() => go(base + '/quality' + suffix)}>
            通话质检
          </button>
          <button type="button" className="primary" onClick={() => go(base + '/annotate' + suffix)}>
            <AudioLines size={16} />
            音轨标注
          </button>
        </div>
      </header>
      <div className={s.columns}>
        <Playback key={call.id + session.view} call={call} session={session} />
        <aside className="stack">
          <section className="panel stack">
            <h2>
              <Clock3 size={16} />
              通话指标
            </h2>
            <dl className={s.metrics}>
              <div>
                <dt>通话时长</dt>
                <dd>{seconds(call.duration_ms)}</dd>
              </div>
              <div>
                <dt>首次响应</dt>
                <dd>{call.response_ms == null ? '无响应' : seconds(call.response_ms)}</dd>
              </div>
              <div>
                <dt>最长静默</dt>
                <dd>{seconds(call.silence_ms)}</dd>
              </div>
              <div>
                <dt>坐席抢话</dt>
                <dd>{call.interruptions} 次</dd>
              </div>
            </dl>
            <details className={s.help}>
              <summary>指标如何计算</summary>
              <p>
                首次响应从客户首句结束算至坐席回应，重叠计 0
                秒。最长静默含通话首尾。客户仍在说话时坐席开始发言，记为一次抢话。
              </p>
            </details>
          </section>
          <section className="panel stack">
            <h2>业务结果</h2>
            <dl className={s.outcome}>
              <dt>解决状态</dt>
              <dd>
                <span className={'badge ' + (known ? (call.resolved ? 'good' : 'warn') : 'gray')}>
                  {known ? (call.resolved ? '已解决' : '未解决') : '未知'}
                </span>
              </dd>
              <dt>转接情况</dt>
              <dd>{call.transferred == null ? '未知' : call.transferred ? '已转接' : '未转接'}</dd>
            </dl>
            {session.user.mode === 'full' && call.receipt ? (
              <div className={s.receipt}>
                <small>业务回执</small>
                <p>{call.receipt}</p>
              </div>
            ) : (
              <p className="muted">缺少业务回执，无法从通话内容确认是否解决。</p>
            )}
            <div className={s.links}>
              <a href={samplePath(call.sample_id)}>
                查看关联样本 <ArrowRight size={14} />
              </a>
              <a href={'#cases/new/' + encodeURIComponent(call.sample_id)}>
                新建问题单 <ArrowRight size={14} />
              </a>
            </div>
          </section>
        </aside>
      </div>
    </div>
  )
}
