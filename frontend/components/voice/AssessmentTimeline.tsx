import { useRef, useState, type PointerEvent } from 'react'
import { AudioLines, Play, Plus } from 'lucide-react'
import { clock, Transport, type useVoiceAudio, usePlayback, Wave } from './Calls'
import { useReviewKeys } from './ReviewRatings'
import v from './Voice.module.css'
import s from './Assessments.module.css'

export type Bounds = { start_ms: number; end_ms: number }
export type TimeSpan = Bounds & { id: string; label: string; kind: 'turn' | 'event' | 'tag' }
type RangeDraft = Partial<Bounds>
type Tag = RangeDraft & { localId: number }

export default function AssessmentTimeline({
  audio,
  duration,
  spans,
  active,
  busy,
  tags,
  activeTag,
  onSelectTag,
  onMark,
  onInspect,
  onAdd,
}: {
  audio: ReturnType<typeof useVoiceAudio>
  duration: number
  spans: TimeSpan[]
  active?: TimeSpan
  busy: boolean
  tags: Tag[]
  activeTag?: Tag
  onSelectTag: (localId?: number) => void
  onMark?: (localId: number, field: keyof Bounds, ms: number) => void
  onInspect: (span: TimeSpan) => void
  onAdd: (bounds: Bounds) => void
}) {
  const [draft, setDraft] = useState<{ anchor?: string; range: RangeDraft } | null>(null)
  const [drag, setDrag] = useState<Bounds | null>(null)
  const timeline = useRef<HTMLElement>(null)
  const pointer = useRef<{ id: number; x: number; start: number }>(null)
  const playback = usePlayback(duration)
  const { clear, seek: seekTo, position: playhead, playRange } = playback
  const range = (draft && draft.anchor === active?.id ? draft.range : active) ?? {}
  const selection = drag ?? range
  const valid =
    range.start_ms != null &&
    range.end_ms != null &&
    range.start_ms >= 0 &&
    range.end_ms <= duration &&
    range.start_ms < range.end_ms
  const pct = (ms: number) => (100 * Math.max(0, Math.min(ms, duration))) / duration
  function position(event: PointerEvent<HTMLDivElement>) {
    const { left, width } = event.currentTarget.getBoundingClientRect()
    return Math.round(duration * Math.max(0, Math.min(1, (event.clientX - left) / Math.max(width, 1))))
  }
  function bounds(start: number, end: number) {
    return { start_ms: Math.min(start, end), end_ms: Math.max(start, end) }
  }
  function seek(ms: number) {
    clear()
    seekTo(ms)
  }
  function choose(next: RangeDraft) {
    setDraft({ anchor: active?.id, range: next })
  }

  function record(event: PointerEvent<HTMLDivElement>) {
    if (!event.isPrimary || event.button !== 0) return
    const at = position(event)
    event.currentTarget.setPointerCapture(event.pointerId)
    pointer.current = { id: event.pointerId, x: event.clientX, start: at }
  }
  function move(event: PointerEvent<HTMLDivElement>) {
    const from = pointer.current
    if (from?.id === event.pointerId && (drag || Math.abs(from.x - event.clientX) >= 4))
      setDrag(bounds(from.start, position(event)))
  }
  function end(event: PointerEvent<HTMLDivElement>) {
    const from = pointer.current
    if (from?.id !== event.pointerId) return
    pointer.current = null
    setDrag(null)
    const at = position(event)
    if ((drag || Math.abs(from.x - event.clientX) >= 4) && from.start !== at) {
      const selected = bounds(from.start, at)
      choose(selected)
      seek(selected.start_ms)
    } else seek(at)
  }
  function cancel(event: PointerEvent<HTMLDivElement>) {
    if (pointer.current?.id !== event.pointerId) return
    pointer.current = null
    setDrag(null)
  }

  const selectedBounds =
    valid && range.start_ms != null && range.end_ms != null
      ? { start_ms: range.start_ms, end_ms: range.end_ms }
      : null
  function replay() {
    if (selectedBounds) playRange(selectedBounds.start_ms, selectedBounds.end_ms)
  }

  useReviewKeys(timeline, (event) => {
    if (!audio.url || pointer.current) return
    if (event.key === ' ') {
      if (!event.repeat) playback.toggle()
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      seek(playhead + (event.key === 'ArrowLeft' ? -2000 : 2000))
    } else if (event.key.toLowerCase() === 'r' && selectedBounds) {
      if (!event.repeat) replay()
    } else return
    event.preventDefault()
  })
  return (
    <section
      ref={timeline}
      data-review-keys=""
      className={s.timeline}
      aria-label="音频时间轴"
      tabIndex={audio.url ? 0 : undefined}
      aria-keyshortcuts={audio.url ? 'Space ArrowLeft ArrowRight R' : undefined}
    >
      <div className={v.spread}>
        <h3>
          <AudioLines size={16} />
          音频时间轴
        </h3>
        <small>
          {clock(playhead, true)} / {clock(duration, true)}
        </small>
      </div>
      <div
        className={s.waveTrack}
        aria-hidden="true"
        data-assessment-wave
        onPointerDown={record}
        onPointerMove={move}
        onPointerUp={end}
        onPointerCancel={cancel}
        onLostPointerCapture={cancel}
      >
        {audio.url && <Wave envelope={audio.envelope} />}
        {spans
          .filter((span) => span.kind !== 'turn' || span.id === active?.id)
          .map((span) => (
            <span
              className={s.timeSpan}
              key={span.id}
              data-kind={span.kind}
              data-active={active?.id === span.id}
              style={{ left: pct(span.start_ms) + '%', width: pct(span.end_ms) - pct(span.start_ms) + '%' }}
            />
          ))}
        {selection.start_ms != null &&
          selection.end_ms != null &&
          selection.start_ms < selection.end_ms && (
            <span
              className={s.timeSelection}
              style={{
                left: pct(selection.start_ms) + '%',
                width: pct(selection.end_ms) - pct(selection.start_ms) + '%',
              }}
            />
          )}
        <span className={s.timeCursor} style={{ left: pct(playhead) + '%' }} />
      </div>
      <div className={s.timelineTicks} aria-hidden="true">
        {[0, 0.25, 0.5, 0.75, 1].map((part) => (
          <small key={part}>{clock(duration * part, duration < 10000)}</small>
        ))}
      </div>
      {(audio.loading || audio.error || audio.url) && (
        <section aria-label="样本音频回放" className={v.stack}>
          {audio.url && (
            <input
              className={s.scrubber}
              type="range"
              min={0}
              max={duration}
              step={1}
              aria-label="回放位置"
              aria-valuetext={clock(playhead, true)}
              value={playhead}
              onChange={(event) => seek(Number(event.target.value))}
            />
          )}
          <Transport clip={audio} playback={playback}>
            {selectedBounds && (
              <button
                type="button"
                aria-pressed={!!playback.loop}
                onClick={() =>
                  playback.loop ? clear() : playRange(selectedBounds.start_ms, selectedBounds.end_ms, true)
                }
              >
                片段循环
              </button>
            )}
          </Transport>
          {audio.url && (
            <small>
              聚焦工作区或时间轴后，按 <kbd>空格</kbd> 播放或暂停，<kbd>←</kbd> / <kbd>→</kbd> 前后跳转 2
              秒，<kbd>R</kbd> 复听选区。
            </small>
          )}
          {tags.length > 0 && (
            <div className={s.markRow}>
              <label className={s.inline}>
                当前标签
                <select
                  value={activeTag?.localId ?? ''}
                  onChange={(event) => {
                    clear()
                    setDraft(null)
                    onSelectTag(event.target.value === '' ? undefined : Number(event.target.value))
                  }}
                >
                  <option value="">未选择</option>
                  {tags.map((tag, index) => (
                    <option key={tag.localId} value={tag.localId}>
                      标签 {index + 1}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                disabled={!activeTag || !audio.url || !onMark}
                onClick={() => activeTag && onMark?.(activeTag.localId, 'start_ms', playhead)}
              >
                起点 = 播放头 {clock(playhead, true)}
              </button>
              <button
                type="button"
                disabled={!activeTag || !audio.url || !onMark}
                onClick={() => activeTag && onMark?.(activeTag.localId, 'end_ms', playhead)}
              >
                终点 = 播放头
              </button>
            </div>
          )}
        </section>
      )}
      <small>点击跳转，拖动选择片段，也可用键盘填写起止毫秒。</small>
      {spans.some((span) => span.kind !== 'turn') && (
        <ul className={s.spanList} aria-label="定时证据">
          {spans
            .filter((span) => span.kind !== 'turn')
            .map((span) => (
              <li key={span.id}>
                <button
                  type="button"
                  aria-pressed={active?.id === span.id}
                  data-kind={span.kind}
                  onClick={() => {
                    setDraft(null)
                    onInspect(span)
                    seek(span.start_ms)
                  }}
                >
                  {span.label}{' '}
                  <small>
                    {clock(span.start_ms, true)}–{clock(span.end_ms, true)}
                  </small>
                </button>
              </li>
            ))}
        </ul>
      )}
      <div className={s.timelineActions}>
        <label className={s.field}>
          <strong>选区起点（毫秒）</strong>
          <input
            type="number"
            min={0}
            max={duration}
            step={1}
            value={range.start_ms ?? ''}
            onChange={(e) =>
              choose({ ...range, start_ms: e.target.value === '' ? undefined : Number(e.target.value) })
            }
          />
        </label>
        <label className={s.field}>
          <strong>选区终点（毫秒）</strong>
          <input
            type="number"
            min={1}
            max={duration}
            step={1}
            value={range.end_ms ?? ''}
            onChange={(e) =>
              choose({ ...range, end_ms: e.target.value === '' ? undefined : Number(e.target.value) })
            }
          />
        </label>
        <button type="button" disabled={!selectedBounds || !audio.url} onClick={replay}>
          <Play size={15} />
          播放选区
        </button>
        <button
          type="button"
          disabled={!selectedBounds || busy}
          onClick={() => {
            if (selectedBounds) onAdd(selectedBounds)
          }}
        >
          <Plus size={15} />
          为选区添加标签
        </button>
      </div>
    </section>
  )
}
