import { ArrowRight, Check, Flame, Flag, Trophy } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import s from './IntentProgress.module.css'

type Turn = {
  turn: number
  index: number
  customer: boolean
  missing: number | null
  intent: string
}

// Merging turns can leave an unlabelled request after an already labelled one.
// Keep its exact segment for navigation, even when the shared input has a value.
export function turnStarts(rows: { turn: number; speaker: string; intent: string }[]) {
  const turns: Turn[] = []
  rows.forEach((row, index) => {
    let current = turns.at(-1)
    if (!current || current.turn !== row.turn) {
      current = { turn: row.turn, index, customer: false, missing: null, intent: '' }
      turns.push(current)
    }
    if (!current.intent.trim()) current.intent = row.intent
    if (row.speaker !== 'customer') return
    if (!current.customer) current.index = index
    current.customer = true
    if (!row.intent.trim()) current.missing ??= index
  })
  return turns
}

export function intentProgress(turns: Turn[], active: number) {
  const customers = turns.filter((t) => t.customer)
  const pending = customers.filter((t) => t.missing !== null)
  const next = pending.find((t) => t.turn > active) ?? pending[0]
  let run = 0,
    longest = 0
  for (const item of customers) {
    run = item.missing === null ? run + 1 : 0
    longest = Math.max(longest, run)
  }
  return { customers, active, next, done: customers.length - pending.length, longest }
}

type Props = {
  progress: ReturnType<typeof intentProgress>
  jump: (index: number) => void
  status: string
  locked: boolean
  children: ReactNode
}

export default function IntentProgress({ progress, jump, status, locked, children }: Props) {
  const { customers, active, next, done, longest } = progress
  const total = customers.length
  // A loaded draft or history entry shows its badges without replaying the celebration.
  const [initialDone] = useState(done)
  const complete = total > 0 && done === total
  const at = customers.findIndex((t) => t.turn >= active)
  const start = Math.max(0, Math.min((at === -1 ? total : at) - 2, total - 5))
  const award = complete ? '意图已标齐' : longest >= 2 ? '最长连续 ' + longest + ' 轮' : ''
  return (
    <div className={s.dock} data-complete={complete} data-earned={done > initialDone}>
      <div className={s.summary}>
        <div
          className={s.ring}
          role="progressbar"
          aria-label="客户轮次标注进度"
          aria-valuemin={0}
          aria-valuemax={total}
          aria-valuenow={done}
          aria-valuetext={total ? '客户意图已标 ' + done + ' 轮，共 ' + total + ' 轮' : '暂无客户轮次'}
        >
          <svg className={s.dial} viewBox="0 0 44 44" aria-hidden="true">
            <circle cx="22" cy="22" r="20" />
            <circle
              cx="22"
              cy="22"
              r="20"
              pathLength="100"
              strokeDasharray="100"
              strokeDashoffset={total ? 100 - (done * 100) / total : 100}
            />
          </svg>
          {complete ? <Check size={22} strokeWidth={2.7} /> : <Flag size={18} />}
        </div>
        <div>
          <div className={s.count} aria-live="polite" aria-atomic="true">
            {total ? (
              <>
                客户意图 <b key={done}>{done}</b> / {total} 轮
              </>
            ) : (
              '暂无客户轮次'
            )}
          </div>
          <small>{status}</small>
        </div>
      </div>
      {total > 1 && (
        <nav className={s.map} aria-label="客户轮次标注导航">
          {start > 0 && <span aria-hidden="true">…</span>}
          {customers.slice(start, start + 5).map((t) => {
            const marked = t.missing === null
            const label = '第 ' + t.turn + ' 轮 · ' + (marked ? '已标注' : '待标注')
            return (
              <button
                key={t.turn}
                type="button"
                aria-current={t.turn === active ? 'step' : undefined}
                data-marked={marked}
                aria-label={label}
                title={marked ? label + ' · ' + t.intent : label}
                onClick={() => jump(t.missing ?? t.index)}
              >
                {t.turn}
                {marked && <Check size={13} strokeWidth={3} />}
              </button>
            )
          })}
          {start + 5 < total && <span aria-hidden="true">…</span>}
        </nav>
      )}
      {award && (
        <span className={s.award} key={award}>
          {complete ? <Trophy size={15} /> : <Flame size={15} />}
          {award}
        </span>
      )}
      <div className={s.commands}>
        {next && !locked && (
          <button type="button" className={s.next} onClick={() => jump(next.missing ?? next.index)}>
            下一待标轮 <ArrowRight size={15} />
          </button>
        )}
        {children}
      </div>
    </div>
  )
}
