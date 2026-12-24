import { ArrowRightLeft, Minus, Plus } from 'lucide-react'
import s from './RevisionDiff.module.css'

// An absent side denotes an addition or removal. The caller supplies display-safe text.
export type RevisionChange = {
  id: string
  label: string
  before?: string
  after?: string
}

export function RevisionDiff({
  changes,
  beforeLabel,
  afterLabel,
}: {
  changes: RevisionChange[]
  beforeLabel: string
  afterLabel: string
}) {
  if (!changes.length) return null
  return (
    <ol className={s.changes} role="list" aria-label="修订差异">
      {changes.map(({ id, label, before, after }) => {
        const added = before == null
        const removed = after == null
        const Icon = added ? Plus : removed ? Minus : ArrowRightLeft
        return (
          <li key={id}>
            <div className={s.heading}>
              <strong>{label}</strong>
              <span data-change={added ? 'add' : removed ? 'remove' : 'edit'}>
                <Icon size={14} aria-hidden />
                {added ? '新增' : removed ? '移除' : '修改'}
              </span>
            </div>
            <dl className={s.values}>
              <div>
                <dt>{beforeLabel}</dt>
                <dd>{added ? '（无）' : <del>{before}</del>}</dd>
              </div>
              <div>
                <dt>{afterLabel}</dt>
                <dd>{removed ? '（无）' : <ins>{after}</ins>}</dd>
              </div>
            </dl>
          </li>
        )
      })}
    </ol>
  )
}
