import { useId } from 'react'
import s from './DateRange.module.css'

export type DateRange = [string, string]

type RangeProps = {
  type: 'date' | 'month'
  labels: readonly [string, string]
  names?: readonly [string, string]
  value: readonly [string, string]
  onChange: (range: DateRange) => void
  min?: string
  max?: string
  required?: boolean
  disabled?: boolean
  error?: string
}

// Keep calendar values as strings. Each view owns its time zone and validation.
export function DateRangeFields({
  type,
  labels,
  names,
  value,
  onChange,
  min,
  max,
  required,
  disabled,
  error,
}: RangeProps) {
  const description = useId()
  return (
    <div className={s.fields}>
      <div className={s.pair}>
        {labels.map((label, index) => (
          <label key={label} className="field">
            {label}
            <input
              type={type}
              name={names?.[index]}
              value={value[index]}
              onChange={(event) => {
                const next: DateRange = [value[0], value[1]]
                next[index] = event.target.value
                onChange(next)
              }}
              min={min ?? (type === 'date' ? '0001-01-01' : undefined)}
              max={max ?? (type === 'date' ? '9999-12-31' : undefined)}
              required={required}
              disabled={disabled}
              placeholder={type === 'month' ? 'YYYY-MM' : 'YYYY-MM-DD'}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? description : undefined}
            />
          </label>
        ))}
      </div>
      {error && (
        <p className={s.error} role="alert" id={description}>
          {error}
        </p>
      )}
    </div>
  )
}
