'use client'

import {
  ArrowRight,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  Combine,
  History,
  ListMusic,
  Play,
  Save,
  Scissors,
  Sparkles,
  Tags,
} from 'lucide-react'
import {
  memo,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type Ref,
} from 'react'
import { ApiError, describe } from '../../lib/api'
import type { Api, Session, WorkspaceProps } from '../../lib/types'
import { useRefreshWarning } from '../Shell'
import { Pending, time, useResource } from '../evidence/shared'
import { clock, people, Transport, useCallAudio, usePlayback, Wave, type Call, type Segment } from './Calls'
import IntentProgress, { intentProgress, turnStarts } from './IntentProgress'
import { useMetricSubscriptions } from './MetricSubscriptions'
import s from './Annotate.module.css'

type Props = WorkspaceProps & { projectId: string; version: number; id: string }
type Marked = Segment & { turn: number; intent: string; tags: string[]; related_turns: number[] }
type Labels = {
  call_id: string
  revision: number
  segments: Marked[]
  tags: string[]
  note: string
  history: { revision: number; actor: string; created_at: string }[]
}
type Quality = {
  turns: {
    turn: number
    intent: string
    keywords: string[]
    inherited: number | null
    text: string
    related_turns: number[]
  }[]
}
type Selection = { focus: (ms: number) => void; toggleRange: () => boolean }

function initialSelection(hash: string, rows: Marked[], remembered: number | null) {
  const raw = hash.split('/')[5]
  if (remembered !== null && rows[remembered])
    return { index: remembered, position: rows[remembered].start_ms, warning: '' }
  if (raw === undefined) return { index: 0, position: 0, warning: '' }
  const found = /^[1-9]\d*$/.test(raw) && turnStarts(rows).find((item) => item.turn === Number(raw))
  if (!found)
    return {
      index: 0,
      position: 0,
      warning: '链接中的轮次无效。当前版本共 ' + rows.at(-1)?.turn + ' 轮，请重新选择。',
    }
  return {
    index: found.index,
    position: rows[found.index].start_ms,
    warning: found.customer ? '' : '第 ' + found.turn + ' 轮只有坐席发言，已定位到本轮首段。',
  }
}

function canUseShortcut(event: KeyboardEvent) {
  if (
    event.defaultPrevented ||
    event.isComposing ||
    event.repeat ||
    event.ctrlKey ||
    event.altKey ||
    event.metaKey ||
    event.shiftKey
  )
    return false
  const target = event.target
  if (
    !(target instanceof HTMLElement) ||
    (target !== document.body && !target.closest('[data-voice-annotation]'))
  )
    return false
  if (
    target.isContentEditable ||
    target.closest(
      'input,textarea,select,a,summary,[contenteditable],[role="textbox"],[role="combobox"],[role="slider"],[role="menu"]',
    )
  )
    return false
  if (event.key === ' ' && target.closest('button,[role="button"]')) return false
  return !document.querySelector(
    'dialog[open],[role="dialog"]:not([aria-hidden="true"]),[aria-modal="true"],.nav-shade',
  )
}
type Transcription = { text: string; model: string }
const roles = ['customer', 'agent'] as const

// A prediction may inherit an earlier intent. Check its whole dependency chain
// against the current draft so edits never attach stale suggestions to a different turn.
function matchesPrediction(rows: Marked[], quality: Quality, number: number) {
  const pending = new Set([number])
  const queries = new Map<number, { text: string; links: Set<number> }>()
  for (const row of rows) {
    if (row.turn > number) break
    let info = queries.get(row.turn)
    if (!info) {
      info = { text: '', links: new Set() }
      queries.set(row.turn, info)
    }
    if (row.speaker === 'customer') info.text += row.text
    for (const n of row.related_turns) info.links.add(n)
  }
  const predictions = new Map(quality.turns.map((x) => [x.turn, x]))
  for (const n of pending) {
    const group = queries.get(n)
    const saved = predictions.get(n)
    if (!group || !saved || group.text !== saved.text || saved.related_turns.length !== group.links.size)
      return false
    for (const link of saved.related_turns) {
      if (!group.links.has(link)) return false
      pending.add(link)
    }
  }
  return true
}

function validateTags(tags: string[], name: string) {
  if (tags.length > 20 || tags.some((tag) => Array.from(tag).length > 40))
    return name + '最多 20 个，每个不超过 40 字。'
  if (new Set(tags).size !== tags.length) return name + '不能重复。'
  return ''
}

function validate(doc: Labels, duration: number) {
  const ends = { customer: 0, agent: 0 }
  let count = 0
  for (let i = 0; i < doc.segments.length; i++) {
    const row = doc.segments[i]
    const label = '第 ' + (i + 1) + ' 段'
    if (
      !Number.isInteger(row.start_ms) ||
      !Number.isInteger(row.end_ms) ||
      row.start_ms < 0 ||
      row.start_ms >= row.end_ms ||
      row.end_ms > duration
    )
      return label + '的起止时间无效，请使用录音范围内的整数毫秒。'
    if (i > 0 && row.start_ms < doc.segments[i - 1].start_ms)
      return label + '的开始时间早于上一段，请调整时间。'
    if (row.start_ms < ends[row.speaker])
      return label + '与上一段' + people[row.speaker] + '发言重叠，请核对时间或说话人。'
    ends[row.speaker] = row.end_ms
    const size = Array.from(row.text.trim()).length
    if (!size || size > 4000) return label + '的转写应为 1 到 4,000 字。'
    count += size
    const err = validateTags(row.tags, label + '标签')
    if (err) return err
  }
  if (!ends.customer) return '请至少保留一段客户发言。'
  if (count > 80000) return '整通转写不能超过 80,000 字。'
  return validateTags(doc.tags, '会话标签')
}

// Keep links attached to the same earlier rounds when a boundary is added or removed.
function regroup(rows: Marked[], at: number, separate: boolean) {
  const delta = separate ? 1 : -1
  const pivot = rows[at].turn
  const previous = rows.find((row) => row.turn === pivot - 1 && row.intent)?.intent
  const own = rows.find((row) => row.turn === pivot && row.intent)?.intent
  if (!separate && previous && own && previous !== own)
    throw Error('相邻两轮的人工意图不同，请先核对并统一意图。')
  return rows.map((row, i) => {
    if (i < at) return row
    const turn = row.turn + delta
    const links = row.related_turns.map((n) => (n > pivot || (!separate && n === pivot) ? n + delta : n))
    return { ...row, turn, related_turns: [...new Set(links)].filter((n) => n < turn) }
  })
}

function TagField({
  label,
  values,
  change,
}: {
  label: string
  values: string[]
  change: (v: string[]) => void
}) {
  const [text, setText] = useState(values.join('，'))
  return (
    <label className="field">
      {label}
      <input
        aria-label={label}
        value={text}
        placeholder="用逗号分隔多个标签"
        onChange={(e) => {
          setText(e.target.value)
          change(
            e.target.value
              .split(/[,，、]/)
              .map((x) => x.trim())
              .filter(Boolean),
          )
        }}
      />
    </label>
  )
}

const Lanes = memo(function Lanes({
  rows,
  total,
  index,
  onSelect,
}: {
  rows: Marked[]
  total: number
  index: number
  onSelect: (i: number) => void
}) {
  return (
    <div className={s.lanes}>
      {roles.map((role) => (
        <div className={s.lane} data-role={role} key={role}>
          {rows.map(
            (row, i) =>
              row.speaker === role && (
                <button
                  key={i}
                  type="button"
                  aria-label={'定位第 ' + (i + 1) + ' 段'}
                  aria-current={index === i || undefined}
                  onClick={() => onSelect(i)}
                  title={people[role] + ' · ' + clock(row.start_ms, true) + ' · ' + row.text}
                  style={{
                    left: (100 * row.start_ms) / total + '%',
                    width: Math.max(0, (100 * (row.end_ms - row.start_ms)) / total) + '%',
                  }}
                />
              ),
          )}
        </div>
      ))}
    </div>
  )
})

function Tracks({
  call,
  session,
  rows,
  index,
  onSelect,
  head,
  navigation,
  split,
  merge,
  locked,
}: {
  call: Call
  session: Session
  rows: Marked[]
  index: number
  onSelect: (i: number) => void
  head: Ref<Selection>
  navigation: React.ReactNode
  split: (at: number) => void
  merge: () => void
  locked: boolean
}) {
  const clip = useCallAudio(call.id, session, call.audio_available)
  const total = call.duration_ms
  const p = usePlayback(total)
  const { pause, clear, seek, position } = p
  const row = rows[index]
  const valid = row.start_ms >= 0 && row.end_ms <= total && row.start_ms < row.end_ms
  const maySplit = valid && position > row.start_ms && position < row.end_ms && rows.length < 1000
  const mayMerge = row.speaker === rows[index + 1]?.speaker
  const focus = useCallback(
    (ms: number) => {
      pause()
      clear()
      seek(ms)
    },
    [pause, clear, seek],
  )
  const { playing, playRange } = p
  useImperativeHandle(
    head,
    () => ({
      focus,
      toggleRange() {
        if (!clip.url || !valid) return false
        if (playing) pause()
        else
          playRange(position >= row.start_ms && position < row.end_ms ? position : row.start_ms, row.end_ms)
        return true
      },
    }),
    [focus, clip.url, valid, playing, pause, playRange, position, row.start_ms, row.end_ms],
  )
  return (
    <section
      className={'panel ' + s.player}
      onLoadedMetadataCapture={(e) => {
        const node = e.target
        if (node instanceof HTMLAudioElement && node.paused && position > 0)
          node.currentTime = position / 1000
      }}
    >
      {navigation}
      <div className="spread">
        <div className={s.legend}>
          <b>发言轨道</b>
          <span>客户</span>
          <span>坐席</span>
        </div>
        <label className={s.cursor}>
          播放头（毫秒）
          <input
            type="number"
            aria-label="播放头（毫秒）"
            min={0}
            max={total}
            value={position}
            onChange={(e) => focus(Number(e.target.value))}
          />
        </label>
      </div>
      <div className={s.ruler}>
        {[0, 1, 2, 3, 4].map((n) => (
          <span key={n}>{clock((total * n) / 4, total < 5000)}</span>
        ))}
      </div>
      <div className={s.track}>
        <div className={s.wave} data-empty={!clip.url}>
          {clip.url ? (
            <Wave envelope={clip.envelope} />
          ) : (
            <small>{call.audio_available ? '录音波形' : '仅有转写，可通过时间尺定位和切分'}</small>
          )}
          {valid && (
            <span
              className={s.range}
              style={{
                left: (row.start_ms * 100) / total + '%',
                width: ((row.end_ms - row.start_ms) * 100) / total + '%',
              }}
            />
          )}
          <input
            type="range"
            aria-label="音轨定位"
            aria-valuetext={clock(position, true)}
            min={0}
            max={total}
            step={1}
            value={position}
            onChange={(e) => focus(Number(e.target.value))}
          />
        </div>
        <Lanes rows={rows} total={total} index={index} onSelect={onSelect} />
        <div className={s.needle} style={{ left: (position * 100) / total + '%' }} />
      </div>
      <Transport clip={clip} playback={p}>
        <button disabled={!valid} onClick={() => p.playRange(row.start_ms, row.end_ms)}>
          <Play size={14} />
          播放选段
        </button>
      </Transport>
      <div className={'spread ' + s.operations}>
        <small>
          第 {index + 1} 段　{clock(row.start_ms, true)} – {clock(row.end_ms, true)}
        </small>
        <div className="row">
          <button
            onClick={() => {
              pause()
              clear()
              split(position)
            }}
            disabled={locked || !maySplit}
            title="将播放头移到选中片段内再切分"
          >
            <Scissors size={15} />
            在播放头切分
          </button>
          <button
            onClick={() => {
              pause()
              clear()
              merge()
            }}
            disabled={locked || !mayMerge}
            title="只能合并相邻的同一角色发言"
          >
            <Combine size={15} />
            合并下一段
          </button>
        </div>
      </div>
    </section>
  )
}

function Recognize({
  api,
  path,
  row,
  replace,
}: {
  api: Api
  path: string
  row: Marked
  replace: (text: string) => void
}) {
  const [result, setResult] = useState<Transcription>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const ref = useRef<AbortController | null>(null)
  useEffect(() => () => ref.current?.abort(), [])
  const length = row.end_ms - row.start_ms
  async function recognize() {
    if (busy) return
    setError('')
    setBusy(true)
    setResult(undefined)
    const controller = new AbortController()
    ref.current = controller
    try {
      const answer = await api<Transcription>(path + '/transcribe', {
        method: 'POST',
        body: { start_ms: row.start_ms, end_ms: row.end_ms },
        signal: controller.signal,
      })
      if (!controller.signal.aborted) setResult(answer)
    } catch (err) {
      if (!controller.signal.aborted)
        setError(
          err instanceof ApiError && err.status === 503
            ? '当前服务未配置语音识别模型，可继续人工校对。'
            : describe(err),
        )
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return (
    <div className={s.recognize}>
      <div className="row">
        <button disabled={busy || length <= 0 || length > 30000 || row.start_ms < 0} onClick={recognize}>
          <Sparkles size={14} />
          {busy ? '识别中…' : '识别选段'}
        </button>
        <small>{length > 30000 ? '请将片段切分至 30 秒以内。' : '识别结果需确认后写入'}</small>
      </div>
      {error && (
        <p role="alert" className={s.error}>
          {error}
        </p>
      )}
      {result && (
        <div className={s.offer}>
          <small>识别建议 · {result.model}</small>
          <p>{result.text}</p>
          <button
            onClick={() => {
              replace(result.text)
              setResult(undefined)
            }}
          >
            采用识别结果
          </button>
        </div>
      )}
    </div>
  )
}

function Editor({
  props,
  call,
  path,
  doc,
  locked,
  remembered,
  remember,
  change,
  status,
  saveError,
  children,
}: {
  props: Props
  call: Call
  path: string
  doc: Labels
  locked: boolean
  remembered: number | null
  remember: (index: number) => void
  change: (patch: Partial<Labels>) => void
  status: string
  saveError: string
  children: React.ReactNode
}) {
  const [target] = useState(() => initialSelection(props.hash, doc.segments, remembered))
  const [index, setIndex] = useState(target.index)
  const [warning, setWarning] = useState(target.warning)
  const list = useRef<HTMLDivElement>(null)
  const intentField = useRef<HTMLInputElement>(null)
  const [checked, setChecked] = useState<number[]>([])
  const [error, setError] = useState('')
  const [edit, setEdit] = useState(0)
  const head = useRef<Selection>(null)
  const quality = useResource<Quality>(props.api, path + '/quality?revision=' + doc.revision)
  const rows = doc.segments
  const row = rows[index]
  const turns = useMemo(() => turnStarts(rows), [rows])
  const previous = turns.findLast((x) => x.customer && x.turn < row.turn)
  const next = turns.find((x) => x.customer && x.turn > row.turn)
  const suggestion = quality.data?.turns.find((x) => x.turn === row.turn)
  const stale = quality.data && !matchesPrediction(rows, quality.data, row.turn)
  const current = turns[row.turn - 1]
  const { intent } = current
  const partial = current.missing !== null && !!intent.trim()
  const progress = intentProgress(turns, row.turn)
  const canAdvance = current.customer && !partial && progress.next && progress.next.turn !== row.turn
  const separate = index === 0 || row.turn !== rows[index - 1].turn
  const original = call.segments.filter((x) => x.end_ms > row.start_ms && x.start_ms < row.end_ms)
  const sameSpeaker = original.filter((x) => x.speaker === row.speaker)
  const select = useCallback(
    (i: number) => {
      head.current?.focus(rows[i].start_ms)
      setIndex(i)
      remember(i)
      setWarning('')
      setError('')
    },
    [rows, remember],
  )
  useEffect(() => {
    if (target.position > 0) head.current?.focus(target.position)
  }, [target])
  useEffect(() => {
    const container = list.current
    const entry = container?.querySelector<HTMLElement>('[data-active="true"]')
    if (!entry || !container) return
    const bounds = container.getBoundingClientRect()
    const item = entry.getBoundingClientRect()
    if (item.top < bounds.top || item.bottom > bounds.bottom)
      container.scrollTop += item.top - bounds.top - (bounds.height - item.height) / 2
  }, [index])
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (!['ArrowUp', 'ArrowDown', ' '].includes(event.key) || !canUseShortcut(event)) return
      if (event.key === ' ') {
        if (head.current?.toggleRange()) event.preventDefault()
        return
      }
      const destination = event.key === 'ArrowUp' ? previous : next
      if (destination) {
        event.preventDefault()
        select(destination.index)
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [previous, next, select])
  function jumpToIntent(i: number) {
    select(i)
    if (locked) return
    const input = intentField.current
    if (!input) return
    input.focus({ preventScroll: true })
    const field = input.getBoundingClientRect()
    // Keep the transcript and input steady when both are already in view.
    if (field.top < Math.min(350, window.innerHeight * 0.4) || field.bottom > window.innerHeight - 135)
      input.scrollIntoView({ block: 'center' })
  }
  function update(next: Marked[]) {
    change({ segments: next })
    setError('')
  }
  function patch(data: Partial<Marked>) {
    update(rows.map((r, i) => (i === index ? { ...r, ...data } : r)))
  }
  function setIntent(value: string) {
    update(rows.map((r) => (r.turn === row.turn ? { ...r, intent: value } : r)))
  }
  function rearrange(next: Marked[]) {
    update(next)
    setChecked([])
    setEdit((x) => x + 1)
  }
  function split(at: number) {
    const text = Array.from(row.text.trim())
    const offset = Math.min(
      text.length - 1,
      Math.max(1, Math.round((text.length * (at - row.start_ms)) / (row.end_ms - row.start_ms))),
    )
    const left = text.slice(0, offset).join('').trim()
    const right = text.slice(offset).join('').trim()
    if (!left || !right) {
      setError('切分需要两段有效文本，请先补充人工修订。')
      return
    }
    if (rows[index + 1] && rows[index + 1].start_ms < at) {
      setError('下一段已在播放头之前开始，请选择更早的切分位置。')
      return
    }
    const next = rows.slice()
    next.splice(index, 1, { ...row, end_ms: at, text: left }, { ...row, start_ms: at, text: right })
    rearrange(next)
    props.toast('已按时长分配文字，请逐段核对原话。', 'info')
  }
  function merge() {
    const other = rows[index + 1]
    if (!other || row.speaker !== other.speaker) return
    try {
      const next = other.turn !== row.turn ? regroup(rows, index + 1, false) : rows.slice()
      const merged = next[index + 1]
      const tags = [...new Set([...row.tags, ...merged.tags])]
      const related_turns = [...new Set([...row.related_turns, ...merged.related_turns])]
      if (tags.length > 20 || related_turns.length > 32) throw Error('合并后标签或关联轮次超限，请先精简。')
      const join = /[a-z0-9]$/i.test(row.text) && /^[a-z0-9]/i.test(merged.text) ? ' ' : ''
      const text = row.text + join + merged.text
      if (Array.from(text).length > 4000) throw Error('合并后的正文超过 4,000 字，请先精简。')
      next.splice(index, 2, {
        ...row,
        text,
        end_ms: merged.end_ms,
        tags,
        related_turns,
        intent: row.intent || merged.intent,
      })
      rearrange(next)
    } catch (err) {
      setError(describe(err))
    }
  }
  function setBoundary(value: boolean) {
    try {
      update(regroup(rows, index, value))
    } catch (err) {
      setError(describe(err))
    }
  }
  return (
    <>
      <Tracks
        head={head}
        navigation={
          <>
            <div className={s.turnBar}>
              <nav className={s.turns} aria-label="轮次导航">
                <button
                  type="button"
                  aria-label="上一客户轮"
                  aria-keyshortcuts="ArrowUp"
                  disabled={!previous}
                  onClick={() => previous && select(previous.index)}
                >
                  <ChevronLeft size={14} />
                  上一客户轮
                </button>
                <select
                  aria-label="定位轮次"
                  value={row.turn}
                  onChange={(e) => select(turns[Number(e.target.value) - 1].index)}
                >
                  {turns.map((t) => (
                    <option key={t.turn} value={t.turn}>
                      第 {t.turn} 轮 / 共 {turns.length} 轮
                      {!t.customer ? ' · 仅坐席' : t.missing === null ? ' · 已标' : ' · 待标'}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  aria-label="下一客户轮"
                  aria-keyshortcuts="ArrowDown"
                  disabled={!next}
                  onClick={() => next && select(next.index)}
                >
                  下一客户轮
                  <ChevronRight size={14} />
                </button>
              </nav>
              <small className={s.keys}>
                <kbd>↑</kbd>
                <kbd>↓</kbd>切换客户轮
                {call.audio_available && (
                  <>
                    <kbd>空格</kbd>播放或暂停选段
                  </>
                )}
              </small>
            </div>
            {warning && (
              <p role="alert" className={s.issue}>
                {warning}
              </p>
            )}
          </>
        }
        call={call}
        session={props.session}
        rows={rows}
        index={index}
        onSelect={select}
        split={split}
        merge={merge}
        locked={locked}
      />
      {error && (
        <p className={s.error} role="alert">
          {error}
        </p>
      )}
      <div className={s.columns}>
        <section className={'panel ' + s.list}>
          <div className="spread">
            <h2>
              <ListMusic size={16} />
              片段列表
            </h2>
            <small>
              {rows.length} 段 · {rows.at(-1)?.turn} 轮
            </small>
          </div>
          {!locked && (
            <div className={s.bulk}>
              <span>已选 {checked.length} 段</span>
              {roles.map((role) => (
                <button
                  key={role}
                  disabled={!checked.length}
                  onClick={() => {
                    update(rows.map((x, i) => (checked.includes(i) ? { ...x, speaker: role } : x)))
                    setChecked([])
                  }}
                >
                  批量设为{people[role]}
                </button>
              ))}
            </div>
          )}
          <div className={s.rows} ref={list}>
            {rows.map((item, i) => (
              <div key={i} className={s.entry} data-active={i === index} data-person={item.speaker}>
                {!locked && (
                  <input
                    type="checkbox"
                    aria-label={'选中第 ' + (i + 1) + ' 段'}
                    checked={checked.includes(i)}
                    onChange={(e) =>
                      setChecked(e.target.checked ? [...checked, i] : checked.filter((n) => n !== i))
                    }
                  />
                )}
                <button data-part={i} aria-current={i === index || undefined} onClick={() => select(i)}>
                  <small>
                    <b>{people[item.speaker]}</b> 第 {item.turn} 轮　{clock(item.start_ms, true)}
                    {item.speaker === 'customer' && (
                      <em className={s.mark} data-done={!!item.intent.trim()}>
                        {item.intent.trim() ? (
                          <>
                            <CircleCheck size={13} />
                            {item.intent}
                          </>
                        ) : (
                          '待标'
                        )}
                      </em>
                    )}
                  </small>
                  <span>{item.text || '待补充转写'}</span>
                </button>
              </div>
            ))}
          </div>
        </section>
        <section className={'panel stack ' + s.inspector}>
          <div className="spread">
            <h2>
              第 {index + 1} 段 <small>第 {row.turn} 轮</small>
            </h2>
            <div className="row">
              <button aria-label="上一段" onClick={() => select(index - 1)} disabled={!index}>
                <ChevronLeft size={15} />
              </button>
              <button
                aria-label="下一段"
                onClick={() => select(index + 1)}
                disabled={index === rows.length - 1}
              >
                <ChevronRight size={15} />
              </button>
            </div>
          </div>
          <fieldset className={s.fields} disabled={locked}>
            <div className={s.timing}>
              <label className="field">
                说话人
                <select
                  value={row.speaker}
                  onChange={(e) => patch({ speaker: e.target.value as Segment['speaker'] })}
                >
                  {roles.map((r) => (
                    <option key={r} value={r}>
                      {people[r]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                开始毫秒
                <input
                  type="number"
                  min={0}
                  max={call.duration_ms - 1}
                  value={row.start_ms}
                  onChange={(e) => patch({ start_ms: Number(e.target.value) })}
                />
              </label>
              <label className="field">
                结束毫秒
                <input
                  type="number"
                  min={1}
                  max={call.duration_ms}
                  value={row.end_ms}
                  onChange={(e) => patch({ end_ms: Number(e.target.value) })}
                />
              </label>
            </div>
            <div className={s.original} key={index}>
              <small>ASR 原文 · 导入时转写</small>
              <p>
                {(sameSpeaker.length ? sameSpeaker : original).map((x) => x.text).join(' ') ||
                  '该时段没有原始转写。'}
              </p>
            </div>
            <label className="field">
              人工修订
              <textarea
                rows={3}
                maxLength={4000}
                value={row.text}
                onChange={(e) => patch({ text: e.target.value })}
              />
            </label>
            {call.audio_available && !locked && (
              <Recognize
                api={props.api}
                path={path}
                key={[index, row.start_ms, row.end_ms].join('/')}
                row={row}
                replace={(text) => patch({ text })}
              />
            )}
            <div className={s.offer}>
              <div className="spread">
                <b>
                  <Sparkles size={15} />
                  机器建议
                </b>
                <small>
                  基于{doc.revision ? '修订 ' + doc.revision : '原始转写'} · 第 {row.turn} 轮
                </small>
              </div>
              {quality.error ? (
                <div className="row">
                  <span>{quality.error}</span>
                  <button onClick={quality.reload}>重试建议</button>
                </div>
              ) : !quality.data ? (
                <span>正在读取意图…</span>
              ) : stale ? (
                <span>本轮发言或关联关系已调整，保存后会重新计算建议。</span>
              ) : suggestion?.intent ? (
                <div className="spread">
                  <span>
                    <strong>{suggestion.intent}</strong>　
                    {suggestion.inherited
                      ? '沿用第 ' + suggestion.inherited + ' 轮'
                      : suggestion.keywords.join('、')}
                  </span>
                  {!locked && (
                    <button
                      disabled={intent === suggestion.intent && !partial}
                      onClick={() => setIntent(suggestion.intent)}
                    >
                      <Check size={14} />
                      采用建议
                    </button>
                  )}
                </div>
              ) : (
                <span>该轮暂无建议，可手工填写意图。</span>
              )}
            </div>
            <div className={s.intent}>
              <div className="spread">
                <label htmlFor="voice-intent">人工确认意图</label>
                {!locked && canAdvance ? (
                  <small>
                    <kbd>Enter</kbd> 下一待标轮
                  </small>
                ) : current.customer && current.missing === null ? (
                  <span className={s.mark} data-done="true">
                    <CircleCheck size={14} /> 本轮已标
                  </span>
                ) : null}
              </div>
              <input
                id="voice-intent"
                aria-keyshortcuts={canAdvance && current.missing === null ? 'Enter' : undefined}
                ref={intentField}
                value={intent}
                maxLength={80}
                autoComplete="off"
                placeholder="整轮共用意图，留空表示待确认"
                onChange={(e) => setIntent(e.target.value)}
                onKeyDown={(e) => {
                  if (
                    e.key !== 'Enter' ||
                    e.nativeEvent.isComposing ||
                    e.nativeEvent.keyCode === 229 ||
                    e.repeat ||
                    e.ctrlKey ||
                    e.metaKey ||
                    e.altKey ||
                    e.shiftKey
                  )
                    return
                  if (!canAdvance || current.missing !== null || !progress.next) return
                  e.preventDefault()
                  jumpToIntent(progress.next.missing ?? progress.next.index)
                }}
              />
              {partial && (
                <div className={'spread ' + s.issue}>
                  <span>本轮还有发言未标。意图不同时请拆分轮次。</span>
                  {!locked && <button onClick={() => setIntent(intent)}>将此意图应用到整轮</button>}
                </div>
              )}
            </div>
            <div className={s.pair}>
              <label className="field">
                轮次划分
                <select
                  disabled={index === 0}
                  value={separate ? 'new' : 'same'}
                  onChange={(e) => setBoundary(e.target.value === 'new')}
                >
                  <option value="new">独立开新轮</option>
                  <option value="same">与上一段同轮</option>
                </select>
              </label>
              <TagField
                label="片段标签"
                values={row.tags}
                key={index + '-' + edit}
                change={(tags) => patch({ tags })}
              />
            </div>
            {row.turn > 1 && (
              <div className={s.related}>
                <span>
                  关联前轮 <small>可多选，留空表示独立</small>
                </span>
                <div>
                  {Array.from({ length: row.turn - 1 }, (_, i) => i + 1).map((n) => (
                    <label key={n}>
                      <input
                        type="checkbox"
                        checked={row.related_turns.includes(n)}
                        disabled={row.related_turns.length >= 32 && !row.related_turns.includes(n)}
                        onChange={(e) =>
                          patch({
                            related_turns: e.target.checked
                              ? [...row.related_turns, n]
                              : row.related_turns.filter((x) => x !== n),
                          })
                        }
                      />
                      第 {n} 轮
                    </label>
                  ))}
                </div>
              </div>
            )}
          </fieldset>
        </section>
        <section className="panel stack">
          <h2>
            <Tags size={16} />
            会话标注
          </h2>
          <fieldset disabled={locked} className={s.fields}>
            <TagField label="会话标签" values={doc.tags} change={(tags) => change({ tags })} />
            <label className="field">
              修订说明
              <textarea
                rows={2}
                maxLength={2000}
                value={doc.note}
                placeholder="记录修改原因，供下一位审核人核对"
                onChange={(e) => change({ note: e.target.value })}
              />
            </label>
          </fieldset>
        </section>
      </div>
      <div className={s.actions}>
        {saveError && (
          <p className={s.error} role="alert">
            {saveError}
          </p>
        )}
        <IntentProgress progress={progress} status={status} locked={locked} jump={jumpToIntent}>
          {children}
        </IntentProgress>
      </div>
    </>
  )
}

function Revisions({
  props,
  call,
  initial,
  path,
  reload,
}: {
  props: Props
  call: Call
  initial: Labels
  path: string
  reload: () => void
}) {
  const [latest, setLatest] = useState(initial)
  const [remembered, remember] = useState<number | null>(null)
  const [draft, setDraft] = useState(initial)
  const [view, setView] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const operation = useRef<{ serialized: string; id: string } | null>(null)
  const endpoint = path + '/labels'
  const historical = useResource<Labels>(props.api, view ? endpoint + '?revision=' + view : null)
  const shown = view ? historical.data : draft
  const dirty = draft !== latest
  useRefreshWarning(dirty ? '标注修改尚未保存，刷新将丢弃当前草稿。仍要刷新吗？' : '')
  const subscriptions = useMetricSubscriptions({
    api: props.api,
    projectId: props.projectId,
    version: props.version,
    callId: call.id,
    revision: latest.revision,
    dirty,
    disabled: busy,
  })
  const quality =
    'voice/' +
    encodeURIComponent(props.projectId) +
    '/' +
    props.version +
    '/quality/' +
    encodeURIComponent(props.id)
  useEffect(() => {
    if (!dirty) return
    function guard(e: BeforeUnloadEvent) {
      e.preventDefault()
      e.returnValue = true
    }
    function guardLink(e: MouseEvent) {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.defaultPrevented) return
      const link = e.target instanceof Element && e.target.closest<HTMLAnchorElement>('a[href^="#"]')
      if (
        link &&
        link.target !== '_blank' &&
        link.hash !== location.hash &&
        !confirm('当前修改尚未保存，仍要离开标注页吗？')
      ) {
        e.preventDefault()
        e.stopPropagation()
      }
    }
    window.addEventListener('beforeunload', guard)
    document.addEventListener('click', guardLink, true)
    return () => {
      window.removeEventListener('beforeunload', guard)
      document.removeEventListener('click', guardLink, true)
    }
  }, [dirty])
  function change(patch: Partial<Labels>) {
    if (busy || view) return
    setDraft((current) => ({ ...current, ...patch }))
    setError('')
  }
  async function save() {
    if (busy || view || !dirty) return
    const problem = validate(draft, call.duration_ms)
    if (problem) {
      setError(problem)
      return
    }
    setBusy(true)
    setError('')
    const payload = {
      previous: latest.revision,
      segments: draft.segments,
      tags: draft.tags,
      note: draft.note,
    }
    const serialized = JSON.stringify(payload)
    if (operation.current?.serialized !== serialized)
      operation.current = { serialized, id: crypto.randomUUID() }
    try {
      const answer = await props.api<Labels>(endpoint, {
        method: 'POST',
        body: { ...payload, operation: operation.current.id },
      })
      if (answer.call_id !== call.id) throw Error('保存回执中的通话编号不一致，请重新载入。')
      setLatest(answer)
      setDraft(answer)
      operation.current = null
      setConflict(false)
      props.toast('标注已保存为修订 ' + answer.revision, 'success')
    } catch (err) {
      setError(describe(err))
      setConflict(err instanceof ApiError && err.status === 409)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={s.root} data-voice-annotation="">
      <div className="spread">
        <div className={s.header}>
          <h2>{call.title}</h2>
          <small>
            {call.external_id} · {clock(call.duration_ms, true)}
          </small>
        </div>
        <div className={s.history}>
          <History size={16} />
          <select
            aria-label="修订历史"
            disabled={busy}
            value={view}
            onChange={(e) => setView(e.target.value)}
          >
            <option value="">
              当前标注 · 修订 {latest.revision}
              {dirty ? '（未保存）' : ''}
            </option>
            {latest.history.map((h) => (
              <option key={h.revision} value={h.revision}>
                {h.revision ? '修订 ' + h.revision + ' · ' + h.actor : '原始转写'} · {time(h.created_at)}
              </option>
            ))}
          </select>
          <button
            onClick={() => {
              if (!dirty || confirm('当前修改尚未保存，仍要离开标注页吗？')) props.go(quality)
            }}
            disabled={busy}
          >
            通话质检
            <ArrowRight size={14} />
          </button>
          {subscriptions.trigger}
        </div>
      </div>
      {subscriptions.summary}
      {view && (
        <div className={'spread ' + s.info}>
          <span>
            只读历史版本 · {view === '0' ? '原始转写' : '修订 ' + view}
            {dirty ? '。当前草稿已保留。' : ''}
          </span>
          <button onClick={() => setView('')}>返回当前标注</button>
        </div>
      )}
      {!shown ? (
        <section className="panel">
          <Pending {...historical} />
        </section>
      ) : (
        <Editor
          key={view || 'draft-' + latest.revision}
          props={props}
          call={call}
          path={path}
          doc={shown}
          remembered={view ? null : remembered}
          remember={view ? () => {} : remember}
          locked={!!view || busy}
          change={change}
          status={view ? '只读 · 修订 ' + view : dirty ? '有未保存的修改' : '当前修订 ' + latest.revision}
          saveError={view ? '' : error}
        >
          {!view && (
            <>
              {conflict && (
                <button
                  disabled={busy}
                  onClick={() => {
                    if (confirm('重新载入将丢弃当前未保存修改，继续吗？')) reload()
                  }}
                >
                  重新载入最新版本
                </button>
              )}
              <button
                className="primary"
                disabled={busy || !dirty}
                onClick={save}
                title="保存后保留原始转写和历史版本"
              >
                <Save size={15} />
                {busy ? '保存中…' : '保存标注'}
              </button>
            </>
          )}
        </Editor>
      )}
    </div>
  )
}

export default function Annotate(props: Props) {
  const path = '/api/voice/calls/' + encodeURIComponent(props.id)
  const info = useResource<Call>(props.api, path)
  const labels = useResource<Labels>(props.api, path + '/labels')
  const call = info.data
  if (!call)
    return (
      <section className="panel">
        <Pending {...info} />
      </section>
    )
  if (
    call.id !== props.id ||
    call.project_id !== props.projectId ||
    call.contract_version !== props.version
  ) {
    return (
      <p role="alert" className="err">
        这条通话不属于当前项目或合同版本，请返回项目重新选择。
      </p>
    )
  }
  if (!labels.data)
    return (
      <section className="panel">
        <Pending {...labels} />
      </section>
    )
  if (labels.data.call_id !== call.id || !labels.data.segments.length)
    return (
      <p role="alert" className="err">
        当前通话没有可用的转写片段。
      </p>
    )
  return (
    <Revisions
      key={call.id + props.session.view}
      props={props}
      call={call}
      path={path}
      initial={labels.data}
      reload={labels.reload}
    />
  )
}
