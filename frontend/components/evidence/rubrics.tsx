import { PageHeader } from '../ui/PageHeader'
import { Plus, ShieldCheck } from 'lucide-react'
import { useEffect, useState, useRef, type FormEvent } from 'react'
import { reportReturn, ruleGuidance } from '../../../web/case-progress.js'
import { mountPendingComparisons } from '../../../web/compare-surface.js'
import { escapeText, scopedApi } from '../../lib/compatibility'
import type { PageProps } from '../../lib/types'
import { Empty, errorText, methods, Pager, Pending, time, type Rule, useResource } from './shared'
import s from './evidence.module.css'

type Revision = Rule & { field: string; rationale: string; created_at: string }
const notes = {
  exact: '去掉首尾空格后逐字比较，适用于日期、时刻和业务状态。',
  normalize: '去掉首尾空格，按 Unicode NFKC 归一化全半角等形式，并折叠大小写后比较。',
  contains: '实际值中只要出现期望片段即可命中。否定语句也可能命中，不适合核实业务成功。',
}
const keys = Object.keys(methods) as Rule['method'][]

function Publish({
  api,
  toast,
  records,
  close,
}: Pick<PageProps, 'api' | 'toast'> & {
  records: Revision[]
  close: (published: boolean) => void
}) {
  const [field, setField] = useState('')
  const [method, setMethod] = useState<Rule['method']>('exact')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const key = field.trim()
  const recent = records.find((x) => x.field === key)
  const lookup = !recent && records.length >= 100 && key !== ''
  const [settled, setSettled] = useState('')
  useEffect(() => {
    if (!lookup) return
    const timer = setTimeout(() => setSettled(key), 250)
    return () => clearTimeout(timer)
  }, [key, lookup])
  const older = useResource<Revision[]>(
    api,
    lookup && key === settled ? '/api/rubrics?field=' + encodeURIComponent(key) : null,
  )
  const waiting = lookup && !older.data
  const current = recent ?? older.data?.[0]
  const previous = current?.revision ?? 0
  async function publish(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || waiting) return
    const reason = String(new FormData(event.currentTarget).get('rationale')).trim()
    if (!field.trim() || reason.length < 4) {
      setError('请填写字段名和至少 4 个字的变更理由。')
      return
    }
    setError('')
    setBusy(true)
    try {
      const result = await api<{ revision: number }>('/api/rubrics', {
        method: 'POST',
        body: { field: field.trim(), method, previous, rationale: reason },
      })
      toast(field.trim() + ' 的判定规则已发布为 v' + result.revision, 'success')
      close(true)
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className={s.panel} onSubmit={publish}>
      <h2>发布字段判定规则</h2>
      <div className={s.two}>
        <label>
          字段名
          <input
            required
            value={field}
            onChange={(e) => setField(e.target.value)}
            maxLength={60}
            placeholder="例如 时刻"
            list="known-rubrics"
            disabled={busy}
          />
          <datalist id="known-rubrics">
            {Array.from(new Set(records.map((r) => r.field))).map((k) => (
              <option value={k} key={k} />
            ))}
          </datalist>
        </label>
        <label>
          比较方法
          <select
            value={method}
            onChange={(e) => setMethod(e.target.value as Rule['method'])}
            disabled={busy}
          >
            {keys.map((k) => (
              <option value={k} key={k}>
                {methods[k]}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label>
        适用范围和变更理由
        <textarea name="rationale" required minLength={4} maxLength={500} disabled={busy} />
      </label>
      {older.error ? (
        <Pending {...older} />
      ) : waiting ? (
        <small role="status">正在核对已发布版本…</small>
      ) : (
        <p className={s.warning}>
          {field.trim() && '「' + field.trim() + '」v' + previous + ' → v' + (previous + 1) + '。'}
          发布后将影响当前租户所有同名字段的后续评测。{notes[method]}
        </p>
      )}
      {current && (
        <small>
          当前规则为{methods[current.method]}，变更理由为“{current.rationale}”。
        </small>
      )}
      {error && <p role="alert">{error}</p>}
      <div className={s.row}>
        <button type="submit" className="primary" disabled={busy || waiting}>
          {busy ? '发布中…' : '确认发布'}
        </button>
        <button type="button" disabled={busy} onClick={() => close(false)}>
          取消
        </button>
      </div>
    </form>
  )
}

function PendingComparisons({ api }: Pick<PageProps, 'api'>) {
  const host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const controller = new AbortController()
    const root = host.current!
    mountPendingComparisons({ api: scopedApi(api, controller.signal), esc: escapeText }, root)
    return () => {
      controller.abort()
      root.replaceChildren()
    }
  }, [api])
  return <div ref={host} />
}

export function Rubrics({ api, user, toast, hash }: PageProps) {
  const back = user.role === 'fde' && reportReturn(hash)
  const state = useResource<Revision[]>(api, '/api/rubrics')
  const [editing, setEditing] = useState(false)
  const [offset, setOffset] = useState(0)
  const owner = user.role === 'owner'
  const records = state.data
  const size = 15
  return (
    <div className="analysis-workspace">
      <PageHeader
        inGrid
        title="金标规则"
        description="每个字段独立修订。历史报告保留运行时的判定方法和版本。"
        actions={
          <>
            {owner && !editing && (
              <button className="primary" onClick={() => setEditing(true)} disabled={!records}>
                <Plus size={15} />
                发布新版本
              </button>
            )}
            {back && (
              <a className="btn primary" href={back}>
                返回评测报告
              </a>
            )}
            {!owner && !back && (
              <span className="console-hint">
                <ShieldCheck size={14} />
                仅金标负责人可发布
              </span>
            )}
          </>
        }
      />
      {owner && editing && records && (
        <Publish
          api={api}
          toast={toast}
          records={records}
          close={(published) => {
            setEditing(false)
            if (published) {
              setOffset(0)
              state.reload()
            }
          }}
        />
      )}
      <section className={s.panel}>
        <h2>判定方法与适用范围</h2>
        <p className={s.callout}>
          {ruleGuidance}
          {!owner && ' 仅金标负责人可发布规则。'}
        </p>
        <dl className="rule-methods">
          {keys.map((k) => (
            <div key={k}>
              <dt>{methods[k]}</dt>
              <dd>{notes[k]}</dd>
            </div>
          ))}
        </dl>
      </section>
      <section className={s.panel}>
        <div className={s.spread}>
          <h2>规则修订记录</h2>
          <small>最近 100 条</small>
        </div>
        {!records ? (
          <Pending {...state} />
        ) : records.length ? (
          <>
            <div className={s.table}>
              <table className={s.registry}>
                <thead>
                  <tr>
                    <th>字段</th>
                    <th>版本</th>
                    <th>比较方法</th>
                    <th>变更理由</th>
                    <th>发布时间</th>
                  </tr>
                </thead>
                <tbody>
                  {records.slice(offset, offset + size).map((r) => (
                    <tr key={r.field + ':' + r.revision}>
                      <td>{r.field}</td>
                      <td>v{r.revision}</td>
                      <td data-name="比较方法">{methods[r.method]}</td>
                      <td data-name="变更理由">{r.rationale}</td>
                      <td data-name="发布时间">{time(r.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager offset={offset} size={size} more={offset + size < records.length} change={setOffset} />
          </>
        ) : (
          <Empty title="所有字段沿用默认判定方法" />
        )}
      </section>
      {owner && user.tenant === 'jc' && user.mode === 'full' && (
        <PendingComparisons key={records?.[0]?.created_at} api={api} />
      )}
    </div>
  )
}
