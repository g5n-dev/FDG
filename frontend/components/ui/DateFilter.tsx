import { useId, useRef, useState } from 'react'
import { CalendarDays, ChevronDown, X } from 'lucide-react'
import { DateRangeFields, type DateRange } from './DateRangeFields'
import s from './DateRange.module.css'

type DateFilterProps = {
  value: DateRange
  onApply: (range: DateRange) => void
  disabled: boolean
}

function recent(days: number): DateRange {
  const date = new Date()
  const end = date.toISOString().slice(0, 10)
  date.setUTCDate(date.getUTCDate() - days + 1)
  return [date.toISOString().slice(0, 10), end]
}

export function DateFilter({ value, onApply, disabled }: DateFilterProps) {
  const [draft, setDraft] = useState<DateRange | null>(null)
  const id = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const [from, to] = value
  const label =
    from && to ? (from === to ? from : from + ' 至 ' + to) : from ? from + ' 起' : to ? '截至 ' + to : ''
  const invalid = draft && draft[0] && draft[1] && draft[1] < draft[0]
  function close() {
    setDraft(null)
    trigger.current?.focus({ preventScroll: true })
  }
  function apply(range: DateRange) {
    if (disabled) return
    close()
    if (range[0] !== from || range[1] !== to) onApply(range)
  }
  return (
    <>
      <div className={s.dates}>
        <button
          type="button"
          className={s.trigger + ' fdg-action'}
          ref={trigger}
          aria-controls={draft ? id : undefined}
          aria-expanded={!!draft}
          disabled={disabled}
          aria-label={label ? '入库日期 · ' + label : '入库日期'}
          data-active={!!label}
          title={label ? '入库日期 · ' + label + '（UTC）' : '入库日期（UTC）'}
          onClick={() => setDraft(draft ? null : value)}
        >
          <CalendarDays size={16} aria-hidden />
          <span>{label || '入库日期'}</span>
          <ChevronDown size={15} aria-hidden />
        </button>
        {label && (
          <button
            className={s.clear + ' ghost'}
            type="button"
            disabled={disabled}
            aria-label="清除日期筛选"
            title="清除日期筛选"
            onClick={() => apply(['', ''])}
          >
            <X size={16} aria-hidden />
          </button>
        )}
      </div>
      {draft && (
        <form
          id={id}
          className={s.group + ' ' + s.filter}
          aria-label="按入库日期筛选"
          onSubmit={(event) => {
            event.preventDefault()
            if (!invalid) apply(draft)
          }}
          onKeyDown={(event) => {
            if (event.key === 'Escape' && !event.nativeEvent.isComposing) {
              event.preventDefault()
              close()
            }
          }}
        >
          <div className={s.caption}>
            <div className={s.summary}>
              <CalendarDays size={16} aria-hidden />
              入库日期 <small>UTC · 含首尾两日</small>
            </div>
            <div className={s.shortcuts}>
              {[1, 7, 30].map((days) => (
                <button key={days} type="button" disabled={disabled} onClick={() => setDraft(recent(days))}>
                  {days === 1 ? '今天' : '近 ' + days + ' 天'}
                </button>
              ))}
            </div>
          </div>
          <DateRangeFields
            type="date"
            labels={['入库开始日', '入库结束日']}
            value={draft}
            onChange={setDraft}
            disabled={disabled}
            error={invalid ? '入库结束日不能早于开始日。' : undefined}
          />
          <div className={s.caption}>
            <small>留空的一端不限日期。仅筛选样本和待标队列，统计分析仍按整个场景计算。</small>
            <div className={s.actions}>
              <button type="button" onClick={close}>
                取消
              </button>
              <button type="submit" className="primary" disabled={disabled || !!invalid}>
                应用日期
              </button>
            </div>
          </div>
        </form>
      )}
    </>
  )
}
