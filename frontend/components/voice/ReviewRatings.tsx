import { useEffect, useEffectEvent, useRef, useState, type RefObject } from 'react'
import s from './Assessments.module.css'

// Bind only inside the current review. Native form, media and link keys stay local.
export function useReviewKeys(
  ref: RefObject<HTMLElement | null>,
  handle: (event: KeyboardEvent) => void,
  submit?: () => void,
) {
  const shortcut = useEffectEvent((event: KeyboardEvent) => {
    if (
      event.defaultPrevented ||
      event.isComposing ||
      event.keyCode === 229 ||
      event.altKey ||
      event.shiftKey
    )
      return
    if (event.metaKey || event.ctrlKey) {
      if (submit && event.key === 'Enter' && !event.repeat) {
        event.preventDefault()
        submit()
      }
      return
    }
    if (
      event.target === event.currentTarget ||
      (event.target instanceof HTMLElement && event.target.hasAttribute('data-review-keys'))
    )
      handle(event)
  })
  useEffect(() => {
    const root = ref.current?.closest<HTMLElement>('[data-review-workspace]')
    if (!root) return
    const listener = (event: KeyboardEvent) => shortcut(event)
    root.addEventListener('keydown', listener)
    return () => root.removeEventListener('keydown', listener)
  }, [ref])
}

const scores = [1, 2, 3, 4, 5]
type Props = {
  fields: Record<string, { label: string; description: string }>
  ratings: Record<string, number>
  disabled: boolean
  onRate: (key: string, value: number) => void
  onSubmit: () => void
}

export function ReviewRatings({ fields, ratings, disabled, onRate, onSubmit }: Props) {
  const list = useRef<HTMLDivElement>(null)
  const rows = Object.entries(fields)
  const [cursor, setCursor] = useState(0)
  const count = rows.filter(([key]) => ratings[key] > 0).length
  function advance(index: number, keyboard: boolean) {
    const next = Math.min(rows.length, Math.max(0, index))
    setCursor(next)
    if (keyboard) list.current?.children[next]?.scrollIntoView({ block: 'nearest' })
  }
  useReviewKeys(
    list,
    (event) => {
      if (disabled || event.repeat) return
      if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
        advance(cursor + (event.key === 'ArrowUp' ? -1 : 1), true)
      } else if (/^[0-5]$/.test(event.key) && rows[cursor]) {
        if (event.key !== '0') onRate(rows[cursor][0], Number(event.key))
        advance(cursor + 1, true)
      } else return
      event.preventDefault()
    },
    () => {
      if (!disabled) onSubmit()
    },
  )
  return (
    <div className={s.scoreSheet}>
      <div className={s.scoreHelp}>
        <strong>
          已评 {count} / {rows.length}
        </strong>
        <small>证据不足可留空</small>
      </div>
      <small className={s.keyGuide}>
        聚焦评分区后，<kbd>1–5</kbd> 评分，<kbd>0</kbd> 跳过，<kbd>↑ ↓</kbd> 切换维度。
      </small>
      <div
        ref={list}
        className={s.ratings}
        tabIndex={0}
        data-review-keys=""
        role="group"
        aria-label="快捷评分"
      >
        {rows.map(([key, field], index) => (
          <div className={s.ratingRow} key={key} aria-current={index === cursor ? 'step' : undefined}>
            <div className={s.ratingTitle}>
              <strong>{field.label}</strong>
              <select
                aria-label={field.label + ' 评分'}
                value={ratings[key] ?? 0}
                onChange={(event) => {
                  onRate(key, Number(event.target.value))
                  advance(index + 1, false)
                }}
              >
                <option value={0}>未评分</option>
                {scores.map((score) => (
                  <option key={score} value={score}>
                    {score} 分
                  </option>
                ))}
              </select>
            </div>
            <small>{field.description}</small>
            <div className={s.scoreButtons}>
              {scores.map((score) => (
                <button
                  type="button"
                  tabIndex={-1}
                  key={score}
                  aria-label={field.label + ' ' + score + ' 分'}
                  aria-pressed={ratings[key] === score}
                  onClick={() => {
                    onRate(key, score)
                    advance(index + 1, false)
                    list.current?.focus({ preventScroll: true })
                  }}
                >
                  {score}
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
