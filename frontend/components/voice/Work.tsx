'use client'

import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import {
  ArrowRight,
  Check,
  ChevronRight,
  ClipboardList,
  FileCheck2,
  Headphones,
  RefreshCw,
  Settings2,
} from 'lucide-react'
import { describe } from '../../lib/api'
import type { ApiOptions } from '../../lib/types'
import { Pending, useResource } from '../evidence/shared'
import { target, type Context } from './model'
import s from './Work.module.css'

const statuses = { waiting: '待补充', handoff: '待人工接手', stopped: '已停止', verified: '已满足本地条件' }
const caseStates = {
  new: '待处理',
  diagnosis: '诊断中',
  evidence: '待补证',
  verification: '待验证',
  closed: '已关闭',
}
const kinds = {
  collect: '收集信息',
  condition: '条件判断',
  manual: '人工确认',
  action: '办理结果',
  receipt: '回执核验',
  handoff: '转交人工',
}
type Step = {
  id: string
  kind: keyof typeof kinds
  title: string
  owner: string
  field: string
  op: 'present' | 'equals' | 'not_equals'
  value: string
}
type Evidence = {
  turns: number[]
  facts: Record<string, string>
  result: {
    status: keyof typeof statuses
    at: string
    reason: string
    trace: { id: string; title: string; owner: string; result: string }[]
  }
}
type Item = Evidence & {
  id: string
  sample_id: string
  cases: { id: string; state: keyof typeof caseStates; version: number }[]
  title: string
  revision: number
  orders?: (Evidence & { order_index: number })[]
  review_turns?: number[]
}
type WorkList = {
  active_version: number
  rule_version: number
  intent: string
  definition: { name: string; trigger: 'predicted' | 'confirmed'; steps: Step[] }
  items: Item[]
  total: number
}
type Props = Context & { intent: string }
const pageSize = 15
const fieldNames: Record<string, string> = {
  'call.external_id': '原始通话编号',
  'call.receipt': '原始业务回执',
  'call.resolved': '原始解决状态',
  'call.transferred': '原始转接记录',
  'call.risks': '当前标注的质检异常数',
}
type Drafts = Record<string, string>
type Editing = {
  drafts: Drafts
  change: (id: string, value: string) => void
  selected: number
  select: (index: number) => void
}

function CallCases({ item }: { item: Item }) {
  const [filter, search] = useState('')
  const [collapsed, collapse] = useState(false)
  const many = item.cases.length > 4
  const query = filter.trim()
  const matches = query ? item.cases.filter((issue) => issue.id.includes(query)) : item.cases
  return (
    <div className={s.cases} aria-label="同通话问题单" role="group">
      <div className={s.links}>
        <strong>同通话问题单 · {item.cases.length}</strong>
        <a href={'#cases/new/' + encodeURIComponent(item.sample_id)} target="_blank" rel="noopener">
          从本通话登记问题
        </a>
        {many && (
          <button
            type="button"
            className="ghost"
            aria-expanded={!collapsed}
            onClick={() => collapse(!collapsed)}
          >
            {collapsed ? '展开问题单' : '收起问题单'}
          </button>
        )}
      </div>
      {!collapsed && many && (
        <div className={s.links}>
          <input
            type="search"
            aria-label="查找问题单编号"
            placeholder="输入问题单编号"
            maxLength={100}
            value={filter}
            onChange={(event) => search(event.target.value)}
          />
          {filter && (
            <button type="button" className="ghost" onClick={() => search('')}>
              清除筛选
            </button>
          )}
          <small role="status">
            {!matches.length
              ? '没有匹配的问题单'
              : query
                ? '匹配 ' + matches.length + ' 张'
                : '可滚动查看全部问题单'}
          </small>
        </div>
      )}
      {!collapsed && matches.length > 0 && (
        <div key={query} className={many ? s.caseList : s.links}>
          {matches.map((issue) => (
            <a
              key={issue.id}
              href={'#cases/' + encodeURIComponent(issue.id)}
              target="_blank"
              rel="noopener"
            >
              {issue.id} · {caseStates[issue.state]} v{issue.version}
            </a>
          ))}
        </div>
      )}
    </div>
  )
}

function RecordStep({
  item,
  config,
  ctx,
  editing,
  reload,
}: {
  item: Item
  config: WorkList
  ctx: Props
  editing: Editing
  reload: () => void
}) {
  const { api, path, intent, session, toast, link } = ctx
  const { selected, select } = editing
  const orders = item.orders ?? []
  const order =
    orders.find((x) => x.order_index === selected) ??
    orders.find((x) => x.result.status === 'waiting') ??
    orders[0]
  const state = (order ?? item).result
  const draftId = [
    path,
    intent,
    config.active_version,
    config.rule_version,
    item.revision,
    item.id,
    order?.order_index ?? 0,
    state.at,
  ].join('/')
  const input = editing.drafts[draftId] ?? ''
  const setInput = (value: string) => editing.change(draftId, value)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const op = useRef('')
  const step = config.definition.steps.find((x) => x.id === state.at)!
  const isReceipt = step.kind === 'receipt'
  const readonly = step.field.startsWith('call.') || (isReceipt && session.user.mode === 'io')
  async function record(e: FormEvent) {
    e.preventDefault()
    if (!input.trim() || busy) return
    setBusy(true)
    setError('')
    if (!op.current) op.current = crypto.randomUUID()
    try {
      await api(path + '/flows/work/' + encodeURIComponent(item.id), {
        method: 'POST',
        body: {
          intent,
          active_version: config.active_version,
          rule_version: config.rule_version,
          revision: item.revision,
          order_index: order?.order_index,
          step: step.id,
          value: input.trim(),
          operation: op.current,
        },
      })
      setInput('')
      select(0)
      toast('已登记本地事实，流程已重新判定。', 'success')
      reload()
    } catch (e) {
      setError(describe(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <article className={'panel ' + s.card}>
      <header className={s.head}>
        <div>
          <h2>
            <Headphones />
            {item.title}
          </h2>
          <div className={s.links}>
            <a href={link + '/call/' + item.id}>通话回放</a>
            {item.turns.map((n) => (
              <a key={n} href={link + '/annotate/' + item.id + '/' + n}>
                第 {n} 轮 <ChevronRight size={12} />
              </a>
            ))}
            <small>标注 v{item.revision}</small>
          </div>
        </div>
        <span
          className={
            'badge ' +
            (item.result.status === 'verified'
              ? 'good'
              : item.result.status === 'stopped'
                ? 'gray'
                : 'warn')
          }
        >
          {statuses[item.result.status]}
        </span>
      </header>
      <CallCases item={item} />
      {order && (
        <div className={s.orders}>
          <div>
            <strong>
              多笔订单 · 已核验 {orders.filter((x) => x.result.status === 'verified').length} /{' '}
              {orders.length} 笔
            </strong>
            <small>按客户首次提及的顺序排列。请先回放核对，逐笔登记独立凭证。</small>
          </div>
          <select
            aria-label="选择核验订单"
            value={order.order_index}
            disabled={busy}
            onChange={(event) => {
              select(Number(event.target.value))
              op.current = ''
              setError('')
            }}
          >
            {orders.map((entry) => (
              <option key={entry.order_index} value={entry.order_index}>
                第 {entry.order_index} 笔 · 第 {entry.turns.join('、')} 轮 · {statuses[entry.result.status]}
              </option>
            ))}
          </select>
        </div>
      )}
      {item.review_turns?.length ? (
        <div className={s.next}>
          <b>多笔订单待核对</b>
          <p>{state.reason}</p>
          <div className={s.links}>
            {item.review_turns.map((turn) => (
              <a key={turn} href={link + '/annotate/' + item.id + '/' + turn}>
                核对第 {turn} 轮 <ChevronRight size={12} />
              </a>
            ))}
          </div>
        </div>
      ) : (
        <div className={s.columns}>
          <ol className={s.trace} aria-label="处理轨迹">
            {state.trace.map((t, i) => {
              const node = config.definition.steps.find((x) => x.id === t.id)!
              const facts = (order ?? item).facts
              const fact = Object.hasOwn(facts, node.field) ? facts[node.field] : undefined
              return (
                <li key={t.id}>
                  <span className={s.marker}>
                    {i === state.trace.length - 1 && state.status !== 'verified' ? (
                      i + 1
                    ) : (
                      <Check size={14} />
                    )}
                  </span>
                  <div>
                    <strong>{t.title}</strong>
                    <small>
                      {t.owner} · {t.result}
                    </small>
                    {fact && (
                      <small>
                        人工登记 · {node.field}　{fact}
                      </small>
                    )}
                    {node.field.startsWith('call.') && (
                      <small>只读 · {fieldNames[node.field] ?? node.field}</small>
                    )}
                  </div>
                </li>
              )
            })}
          </ol>
          <div className={s.next}>
            <b>
              {kinds[step.kind]} · {step.owner}
            </b>
            <p>
              {step.field.startsWith('call.')
                ? state.reason.replace(step.field, fieldNames[step.field] ?? step.field)
                : state.reason}
            </p>
            {state.status === 'waiting' &&
              (readonly ? (
                <small>请核对原始记录和证据权限。此处不能代填系统字段或受限回执。</small>
              ) : (
                <form onSubmit={record}>
                  <label>
                    {step.field}
                    <input
                      disabled={busy}
                      aria-label={'登记 ' + step.field}
                      value={input}
                      maxLength={500}
                      required
                      placeholder={isReceipt ? '填写可复核的回执编号' : '填写已核实的信息'}
                      onChange={(e) => {
                        setInput(e.target.value)
                        op.current = ''
                        setError('')
                      }}
                    />
                  </label>
                  <small>
                    {step.op === 'present'
                      ? '有值时继续。'
                      : (step.op === 'equals' ? '等于' : '不等于') + '「' + step.value + '」时走满足分支。'}
                    只登记已核实的事实，请勿填写个人信息。提交后本步骤不能覆盖。
                  </small>
                  {error && (
                    <p className="err" role="alert">
                      {error}
                    </p>
                  )}
                  <button className="primary" disabled={busy || !input.trim()} type="submit">
                    <FileCheck2 size={15} />
                    {busy ? '正在登记…' : '登记并继续'}
                  </button>
                </form>
              ))}
            {state.status === 'verified' && (
              <small>本地登记尚未经外部系统验证。合同解决结果仍取决于原始业务证据。</small>
            )}
            {state.status === 'handoff' && <small>这里只显示负责队列，尚未向外部系统派单。</small>}
          </div>
        </div>
      )}
    </article>
  )
}

export default function Work(ctx: Props) {
  const { api, link, path, board, intent } = ctx
  const [offset, setOffset] = useState(0)
  // Keep other rows' unsaved input through paging or a sibling submission.
  // Never carry it to a new flow, rule, label version, or browser session.
  const [drafts, setDrafts] = useState<Drafts>({})
  // Reloading the queue unmounts each card. Keep its order selection with
  // the in-memory drafts, scoped to this call and the same evaluation context.
  const [selections, setSelections] = useState<Record<string, number>>({})
  function change(id: string, value: string) {
    setDrafts((old) => {
      const next = { ...old }
      if (value) next[id] = value
      else delete next[id]
      return next
    })
  }
  const url = new URLSearchParams({ intent, limit: String(pageSize), offset: String(offset) })
  const readWork = useCallback(
    async <T,>(request: string, options?: ApiOptions) => {
      const deadline = new AbortController()
      const timer = window.setTimeout(() => deadline.abort(), 15000)
      const signal = options?.signal ? AbortSignal.any([options.signal, deadline.signal]) : deadline.signal
      try {
        const result = await api<T>(request, { signal })
        signal.throwIfAborted()
        return result
      } catch (error) {
        if (deadline.signal.aborted) throw Error('读取待办超时，请重试本页。')
        throw error
      } finally {
        window.clearTimeout(timer)
      }
    },
    [api],
  )
  const [hidden, setHidden] = useState(() => document.hidden)
  const query = useResource<WorkList>(readWork, hidden ? null : path + '/flows/work?' + url)
  const { reload } = query
  useEffect(() => {
    // Another call can invalidate a receipt without changing this call's revision.
    // Drop the previous result but retain drafts keyed by call, version, order and step.
    function recheck() {
      setHidden(document.hidden)
      reload()
    }
    document.addEventListener('visibilitychange', recheck)
    window.addEventListener('online', recheck)
    return () => {
      document.removeEventListener('visibilitychange', recheck)
      window.removeEventListener('online', recheck)
    }
  }, [reload])
  const data = query.data
  const key = encodeURIComponent(intent)
  const north = board.report.north_star
  return (
    <div className={s.list}>
      <section className={s.overview}>
        <div className={s.head}>
          <div>
            <h2>
              <ClipboardList />
              {intent} · 处理跟踪
            </h2>
            {data && (
              <p>
                {data.definition.name} v{data.active_version}　·　机筛 v{data.rule_version}　·　
                {data.definition.trigger === 'confirmed'
                  ? '仅人工确认'
                  : '人工确认优先，未标注时采用机器预判'}
                　·　共 {data.total} 通
              </p>
            )}
          </div>
          <div className={s.links}>
            <a href={link + '/progress/' + key}>
              迭代进度 <ArrowRight size={14} />
            </a>
            <a href={link + '/flows/' + key} className="btn">
              <Settings2 size={15} />
              配置流程
            </a>
            <button className={s.refresh} onClick={query.reload}>
              <RefreshCw size={15} />
              刷新待办
            </button>
          </div>
        </div>
        {data && (
          <div className={s.counts} aria-label="本页处理进度" role="group">
            <span>本页 {data.items.length} 通</span>
            <strong>
              待补充 {data.items.filter((item) => item.result.status === 'waiting').length} 通
            </strong>
            <span>
              待人工接手 {data.items.filter((item) => item.result.status === 'handoff').length} 通
            </span>
          </div>
        )}
        <small>
          合同目标　{north.label} {target(north)}
          。本地登记不调用外部系统，不改变合同指标。问题单在新标签页打开，从后台返回时自动核对待办。问题单状态不能代替订单回执。
        </small>
      </section>
      {!data ? (
        <Pending {...query} />
      ) : (
        <>
          {!data.items.length && (
            <section className={'panel ' + s.card}>
              <h2>暂无符合触发条件的通话</h2>
              <p>
                可从<a href={link + '/progress/' + key}>意图迭代</a>核对客户原话、补充人工标注，或
                <a href={link + '/import'}>导入同版合同的通话</a>。
              </p>
            </section>
          )}
          {data.items.map((item) => {
            const scope = JSON.stringify([
              ctx.session.user.tenant,
              path,
              intent,
              data.active_version,
              data.rule_version,
              item.revision,
              item.id,
            ])
            return (
              <RecordStep
                key={scope}
                ctx={ctx}
                item={item}
                config={data}
                editing={{
                  drafts,
                  change,
                  selected: selections[scope] ?? 0,
                  select: (index) => setSelections((prev) => ({ ...prev, [scope]: index })),
                }}
                reload={query.reload}
              />
            )
          })}
          {(offset > 0 || data.total > pageSize) && (
            <div className={s.links}>
              <button disabled={!offset} onClick={() => setOffset(Math.max(0, offset - pageSize))}>
                上一页
              </button>
              <span>第 {Math.floor(offset / pageSize) + 1} 页</span>
              <button
                disabled={offset + pageSize >= data.total}
                onClick={() => setOffset(offset + pageSize)}
              >
                下一页
              </button>
            </div>
          )}
        </>
      )}
    </div>
  )
}
