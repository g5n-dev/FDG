import { useRef, useState, type PointerEvent } from 'react'
import { AudioLines, Play, Plus } from 'lucide-react'
import { clock, type useVoiceAudio, usePlayback, Wave } from './Calls'
import v from './Voice.module.css'
import s from './Assessments.module.css'

export type Bounds = { start_ms: number; end_ms: number }
export type TimeSpan = Bounds & { id: string; label: string; kind: 'turn' | 'event' | 'tag' }
type RangeDraft = { start_ms?: number; end_ms?: number }

export default function AssessmentTimeline({
  audio,
  duration,
  spans,
  active,
  busy,
  onInspect,
  onAdd,
}: {
  audio: ReturnType<typeof useVoiceAudio>
  duration: number
  spans: TimeSpan[]
  active?: TimeSpan
  busy: boolean
  onInspect: (span: TimeSpan) => void
  onAdd: (bounds: Bounds) => void
}) {
  const [draft, setDraft] = useState<{ anchor?: string; range: RangeDraft } | null>(null)
  const [drag, setDrag] = useState<Bounds | null>(null)
  const pointer = useRef<{ id: number; x: number; start: number }>(null)
  const {
    attach,
    clear,
    seek: seekTo,
    position: playhead,
    setPlaying,
    sync,
    setError,
    error,
    playRange,
  } = usePlayback(duration)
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
  return (
    <section className={s.timeline} aria-label="音频时间轴">
      <div className={v.spread}>
        <h3>
          <AudioLines size={16} />
          音频时间轴
        </h3>
        <small>
          {clock(playhead, true)} / {clock(duration, true)}
        </small>
      </div>
      {audio.url && (
        <audio
          ref={attach}
          className={s.player}
          controls
          src={audio.url}
          aria-label="样本音频"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onEnded={sync}
          onTimeUpdate={sync}
          onError={() => setError('浏览器无法解码这段 WAV 录音。')}
        />
      )}
      {audio.loading && <small role="status">正在加载样本音频…</small>}
      {audio.error && (
        <div className={v.spread}>
          <p className="err" role="alert">
            {audio.error}
          </p>
          <button type="button" onClick={audio.reload}>
            重试音频
          </button>
        </div>
      )}
      {error && (
        <p className="err" role="alert">
          {error}
        </p>
      )}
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
        <button
          type="button"
          disabled={!selectedBounds || !audio.url}
          onClick={() => {
            if (selectedBounds) playRange(selectedBounds.start_ms, selectedBounds.end_ms)
          }}
        >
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
