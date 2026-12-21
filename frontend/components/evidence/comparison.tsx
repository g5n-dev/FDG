import { GitCompareArrows, RotateCcw, Save } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ApiError } from '../../lib/api'
import type { PageProps } from '../../lib/types'
import {
  Empty,
  errorText,
  Pager,
  Pending,
  roles,
  time,
  useResource,
  type Detail,
  type Message,
  type Sample,
} from './shared'
import s from './evidence.module.css'

type Anchor = [number, number]
type Plan = { anchors: Anchor[]; stop: number | null }
type Row = {
  a: Message | null
  b: Message | null
  type: 'insert' | 'omit' | 'changed' | 'same'
  comparable: boolean
}
type Alignment = {
  source_revision: number
  basis: string
  rows: Row[]
  a: Message[]
  b: Message[]
  version: number
  history: { revision: number; created_at: string }[]
}
type Draft = { result: Alignment; plan: Plan }
type Pair = { source: string; other: string | null }
type RevisionNotice = { onRevision: (revision: number) => void }
type Props = Pick<PageProps, 'api' | 'toast'> & Pair & RevisionNotice
const labels = { insert: '新增', omit: '缺少', changed: '变异', same: '一致' }
const emptyPlan: Plan = { anchors: [], stop: null }
const pageSize = 40

function Transcript({ message }: { message: Message | null }) {
  if (!message) return <span className={s.muted}>无对应消息</span>
  return (
    <div>
      <small>
        第 {message.turn} 轮 · {roles[message.role]}
      </small>
      <p>{message.text}</p>
    </div>
  )
}

function Rows({
  rows,
  plan,
  only,
  adjust,
  busy,
}: {
  rows: Row[]
  plan: Plan
  only: boolean
  adjust?: (plan: Plan) => void
  busy?: boolean
}) {
  const [offset, setOffset] = useState(0)
  const visible = rows
    .map((row, index) => ({ row, index }))
    .filter(({ row }) => !only || row.type !== 'same')
  const first = offset < visible.length ? offset : 0
  return (
    <>
      <div className={s.spread}>
        <small>
          {rows.length} 个对齐位置 · {rows.filter((x) => x.type !== 'same').length} 处变动 ·{' '}
          {rows.filter((x) => x.comparable).length} 处可比
        </small>
        {plan.stop !== null && (
          <div className={s.row}>
            <span className={s.warn}>自第 {plan.stop + 1} 行起停止横评</span>
            {adjust && (
              <button className="ghost" disabled={busy} onClick={() => adjust({ ...plan, stop: null })}>
                恢复横评
              </button>
            )}
          </div>
        )}
      </div>
      {!visible.length ? (
        <Empty title="当前筛选下没有差异" />
      ) : (
        <div className={s.comparison}>
          <div className={s.compareHead}>
            <span>变化</span>
            <span>A · 参照</span>
            <span>B · 当前</span>
            <span>可比范围</span>
          </div>
          {visible.slice(first, first + pageSize).map(({ row, index }) => (
            <div className={s.compareRow} data-kind={row.type} key={index}>
              <div>
                <small>#{index + 1}</small>
                <span className={row.type === 'same' ? s.quiet : s.warn}>{labels[row.type]}</span>
              </div>
              <Transcript message={row.a} />
              <Transcript message={row.b} />
              <div>
                <small>{row.comparable ? '可比' : '不可比'}</small>
                {adjust && (
                  <button
                    className="ghost"
                    disabled={busy}
                    onClick={() => adjust({ ...plan, stop: plan.stop === index ? null : index })}
                  >
                    {plan.stop === index ? '恢复横评' : '设为目标变化点'}
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
      <Pager offset={first} size={pageSize} change={setOffset} more={first + pageSize < visible.length} />
    </>
  )
}

function History({
  api,
  source,
  other,
  revision,
  only,
}: Pick<Props, 'api' | 'source' | 'other'> & { revision: number; only: boolean }) {
  const params = new URLSearchParams({ source })
  if (other) params.set('other', other)
  const state = useResource<{ rows: Row[]; plan: Plan; stale: boolean }>(
    api,
    '/api/comparison/' + revision + '?' + params,
  )
  return state.data ? (
    <>
      {state.data.stale && <p role="status">原文或来源已变化，或旧版未绑定来源。仅展示历史对齐。</p>}
      <Rows key={String(only)} {...state.data} only={only} />
    </>
  ) : (
    <Pending {...state} />
  )
}

function Anchors({ draft, adjust, busy }: { draft: Draft; adjust: (plan: Plan) => void; busy: boolean }) {
  const [opened, setOpened] = useState(false)
  const { plan, result } = draft
  return (
    <details className={s.disclosure} onToggle={(event) => setOpened(event.currentTarget.open)}>
      <summary>手工调整消息对齐 · 已固定 {plan.anchors.length} 个锚点</summary>
      {opened && (
        <form
          className={s.stack}
          onSubmit={(event) => {
            event.preventDefault()
            const data = new FormData(event.currentTarget)
            adjust({
              anchors: [...plan.anchors, [Number(data.get('a')), Number(data.get('b'))]],
              stop: null,
            })
          }}
        >
          <small>按先后顺序固定相同角色的消息。修改锚点会清除目标变化点，需再次核对可比范围。</small>
          <div className={s.two}>
            {(['a', 'b'] as const).map((key) => (
              <label key={key}>
                {key === 'a' ? '参照消息' : '当前消息'}
                <select name={key} required disabled={busy}>
                  {result[key].map((m, i) => (
                    <option key={i} value={i}>
                      第 {m.turn} 轮 · {roles[m.role]} · {m.text.slice(0, 42)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <div className={s.row}>
            <button type="submit" disabled={busy || plan.anchors.length >= 128}>
              <GitCompareArrows size={15} />
              固定此对齐
            </button>
            <button
              type="button"
              disabled={busy || !plan.anchors.length}
              onClick={() => adjust({ anchors: plan.anchors.slice(0, -1), stop: null })}
            >
              <RotateCcw size={15} />
              撤销最近锚点
            </button>
          </div>
          {plan.anchors.map(([a, b]) => (
            <small key={a + '-' + b}>
              A 的第 {a + 1} 条消息 ↔ B 的第 {b + 1} 条消息
            </small>
          ))}
        </form>
      )}
    </details>
  )
}

function AlignmentEditor({ api, toast, source, other, onRevision }: Props) {
  const [attempt, retry] = useState(0)
  const [draft, setDraft] = useState<Draft>()
  const [only, setOnly] = useState(false)
  const [revision, setRevision] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    api<Alignment>('/api/comparison', { method: 'POST', body: { source, other }, signal }).then(
      (result) => {
        if (!signal.aborted) {
          onRevision(result.source_revision)
          setDraft({ result, plan: emptyPlan })
        }
      },
      (err) => {
        if (!signal.aborted) setError(errorText(err))
      },
    )
    return () => controller.abort()
  }, [api, source, other, attempt, onRevision])

  async function update(plan: Plan, save = false) {
    if (!draft || busy) return
    setBusy(true)
    setError('')
    try {
      const previous = draft.result.version
      const result = await api<Alignment>('/api/comparison', {
        method: 'POST',
        body: { ...plan, source, other, save, previous, basis: draft.result.basis },
      })
      if (!save && previous !== result.version) {
        setConflict(true)
        throw Error('另一位用户刚保存了新版本，请重新核对后再调整。')
      }
      setDraft({ result, plan })
      if (save) toast('已保存对齐 v' + result.version, 'success')
    } catch (err) {
      if (err instanceof ApiError && [403, 404, 409].includes(err.status)) setConflict(true)
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  if (conflict)
    return (
      <div className={s.stack}>
        <p role="alert">{error} 旧锚点不会自动套用到新原文。</p>
        <button
          onClick={() => {
            setDraft(undefined)
            setConflict(false)
            setError('')
            retry((n) => n + 1)
          }}
        >
          重新核对原文
        </button>
      </div>
    )

  if (!draft)
    return (
      <Pending
        error={error}
        reload={() => {
          setError('')
          retry((n) => n + 1)
        }}
      />
    )
  const { result, plan } = draft
  return (
    <>
      <div className={s.spread}>
        <label className={s.checkbox}>
          <input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} />
          仅看差异
        </label>
        <div className={s.row}>
          {result.history.length > 0 && (
            <select
              aria-label="历史对齐版本"
              disabled={busy}
              value={revision}
              onChange={(e) => setRevision(Number(e.target.value))}
            >
              <option value={0}>当前草稿</option>
              {result.history.map((h) => (
                <option key={h.revision} value={h.revision}>
                  对齐 v{h.revision} · {time(h.created_at)}
                </option>
              ))}
            </select>
          )}
          {!revision && (
            <button disabled={busy} className="primary" onClick={() => update(plan, true)}>
              <Save size={15} />
              保存对齐版本
            </button>
          )}
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      {revision ? (
        <History api={api} source={source} other={other} only={only} revision={revision} />
      ) : (
        <>
          <Rows key={String(only)} rows={result.rows} plan={plan} only={only} adjust={update} busy={busy} />
          <Anchors draft={draft} adjust={update} busy={busy} />
        </>
      )}
    </>
  )
}

export function Comparison({
  api,
  toast,
  detail: { sample },
  onRevision,
}: PageProps & { detail: Detail } & RevisionNotice) {
  const self = !!sample.meta.reference || sample.outputs.length === 2
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('')
  const [offset, setOffset] = useState(0)
  const [choice, setChoice] = useState<Sample | null>(null)
  const params = new URLSearchParams({ q: filter, limit: '51', offset: String(offset) })
  const state = useResource<Sample[]>(api, '/api/samples?' + params)
  const options = (state.data ?? []).slice(0, 50).filter((x) => x.id !== sample.id)
  const selected = choice || (!self ? options[0] : null)
  const other = selected?.id ?? null
  if (choice && !options.some((x) => x.id === choice.id)) options.unshift(choice)
  return (
    <section className={s.panel}>
      <div className={s.two}>
        <label>
          A 参照路径
          <select
            value={other ?? ''}
            onChange={(event) => setChoice(options.find((item) => item.id === event.target.value) ?? null)}
          >
            {self && (
              <option value="">{sample.meta.reference ? '同一请求的改写前缀' : '两条匿名候选'}</option>
            )}
            {options.map((item) => (
              <option key={item.id} value={item.id}>
                {item.id} · {item.title}
              </option>
            ))}
          </select>
        </label>
        <label>
          B 当前路径
          <input readOnly value={sample.id + ' · ' + sample.title} />
        </label>
      </div>
      {state.error && <Pending {...state} />}
      {(filter || offset > 0 || (state.data?.length ?? 0) > 50) && (
        <div className={s.spread}>
          <form
            className={s.row}
            onSubmit={(e) => {
              e.preventDefault()
              setFilter(query.trim())
              setOffset(0)
            }}
          >
            <input
              type="search"
              aria-label="搜索参照样本"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              maxLength={100}
            />
            <button>搜索参照样本</button>
          </form>
          <Pager offset={offset} size={50} change={setOffset} more={(state.data?.length ?? 0) > 50} />
        </div>
      )}
      {!self && !selected ? (
        state.data ? (
          <Empty title="没有可用的对照分支">
            <a href="#connections">导入同一任务的第二条轨迹或匿名候选</a>
          </Empty>
        ) : (
          !state.error && <Pending {...state} />
        )
      ) : (
        <>
          <p className={s.callout}>
            {other
              ? '系统按角色、原文和顺序建议对齐。目标改变后，请设置变化点，该行及以后将停止横评。'
              : sample.meta.reference
                ? '对照截至改写当轮的用户输入。后续偏差请在金标评测中核实。'
                : '两条匿名候选共用同一段上文。文本差异只能用于定位变动，不能判断优劣。'}
          </p>
          <AlignmentEditor
            onRevision={onRevision}
            key={JSON.stringify(other)}
            source={sample.id}
            other={other}
            api={api}
            toast={toast}
          />
        </>
      )}
    </section>
  )
}
