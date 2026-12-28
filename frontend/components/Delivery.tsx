import { useEffect, useRef, useState } from 'react'
import { ArrowRight, CalendarClock, RefreshCw } from 'lucide-react'
import type { User, WorkspaceProps } from '../lib/types'
import { describe } from '../lib/api'
import { dialog, scopedApi } from '../lib/compatibility'
import { PageHeader } from './ui/PageHeader'
import { currentPage, loadDelivery, pageLabels, render } from '../../web/delivery.js'
import styles from './Delivery.module.css'

type Task = {
  id: string
  name: string
  due: string
  weight: number
  next_owner: string
  state: 'submitted' | 'ready' | 'returned'
  overdue: boolean
}
type Contract = {
  id: string
  title: string
  number: string
  customer: string
  version: number
  agenda?: Task[]
}
type Directory = {
  today: string
  members: { id: string; name: string }[]
  contracts: Contract[]
  next?: { after: string; version: number } | null
}
type Resources = { index: Directory; queue: { open: number } }
type View = { data?: Resources; error?: string; agenda?: Directory; agendaError?: string }
type Filter = 'mine' | 'overdue' | 'all'
const filters: [Filter, string][] = [
  ['mine', '由我处理'],
  ['overdue', '已逾期'],
  ['all', '全部可办理'],
]

function Agenda({ index, user }: { index: Directory; user: User }) {
  const entries = index.contracts
    .flatMap((contract) => contract.agenda?.map((task) => ({ task, contract })) ?? [])
    .sort((a, b) => a.task.due.localeCompare(b.task.due) || a.task.id.localeCompare(b.task.id))
  const mine = entries.filter(({ task }) => task.next_owner === user.id)
  const overdue = entries.filter(({ task }) => task.overdue)
  const [filter, choose] = useState<Filter>(mine.length ? 'mine' : 'all')
  const [limit, setLimit] = useState(8)
  const scopes = { mine, overdue, all: entries }
  const shown = scopes[filter]
  const members = new Map(index.members.map(({ id, name }) => [id, name]))
  if (!entries.length) return null
  return (
    <section className="panel dl-stack" aria-label="交付日程">
      <div className="dl-between">
        <div>
          <h2>
            <CalendarClock size={17} aria-hidden /> 交付日程
          </h2>
          <p className="muted">按截止日排列，列出当前可以提交或独立验收的任务。</p>
        </div>
        <div role="group" aria-label="筛选交付日程" className={styles.filters}>
          {filters.map(([key, name]) => (
            <button
              key={key}
              aria-pressed={filter === key}
              onClick={() => {
                choose(key)
                setLimit(8)
              }}
            >
              {name} {scopes[key].length}
            </button>
          ))}
        </div>
      </div>
      {shown.length ? (
        <ol className={styles.agenda}>
          {shown.slice(0, limit).map(({ task, contract: c }) => (
            <li key={JSON.stringify([c.id, c.version, task.id])}>
              <a
                href={`#delivery/contract/${encodeURIComponent(c.id)}/${c.version}/${encodeURIComponent(task.id)}`}
              >
                <div>
                  <time dateTime={task.due} className={task.overdue ? 'bad' : ''}>
                    {task.due}
                  </time>
                  <small>
                    {task.overdue ? '已逾期' : task.due === index.today ? '今天截止' : '截止日期'}
                  </small>
                </div>
                <div>
                  <strong>{task.name}</strong>
                  <small>
                    {c.customer ? c.customer + ' · ' : ''}
                    {c.number} v{c.version} · {c.title}
                  </small>
                </div>
                <div>
                  <span>{members.get(task.next_owner) || '人员待核对'}</span>
                  <small>验收权重 {task.weight}%</small>
                </div>
                <span className={styles.action}>
                  {task.state === 'submitted'
                    ? '待独立验收'
                    : task.state === 'returned'
                      ? '待重新提交'
                      : '可提交'}
                  <ArrowRight size={15} aria-hidden />
                </span>
              </a>
            </li>
          ))}
        </ol>
      ) : (
        <small role="status">当前筛选下没有可办理的任务。</small>
      )}
      {shown.length > limit && (
        <button onClick={() => setLimit(limit + 8)}>继续查看 · 还有 {shown.length - limit} 项</button>
      )}
    </section>
  )
}

// The two workbenches share forms, version checks and command receipts. React
// owns the route, navigation and agenda. Form state stays inside this host.
export default function Delivery({ api, user, hash, go, toast, refresh }: WorkspaceProps) {
  const [state, setState] = useState<View>({})
  const host = useRef<HTMLDivElement>(null)
  const route = hash.split('/')[1] || 'home'
  const active = currentPage(route)
  const full = user.role === 'fde' && user.mode === 'full'
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const request = scopedApi(api, signal)
    const root = document.createElement('div')
    host.current!.replaceChildren(root)
    async function load() {
      const resources: Resources = await loadDelivery(request, hash)
      signal.throwIfAborted()
      await render({
        root,
        user,
        hash,
        signal,
        go,
        toast,
        refresh,
        resources,
        api: request,
        dialog,
        automationEnabled: true,
      })
      signal.throwIfAborted()
      setState({ data: resources })
      if (route === 'tasks' && resources.index.next) {
        // The first page is usable while the server verifies the full agenda.
        try {
          const agenda = await request<Directory>('/api/delivery?section=agenda')
          if (!signal.aborted) setState({ data: resources, agenda })
        } catch (error) {
          if (!signal.aborted) setState({ data: resources, agendaError: describe(error) })
        }
      }
    }
    load().catch((error) => {
      if (!signal.aborted) setState({ error: describe(error) })
    })
    return () => {
      controller.abort()
      root.remove()
    }
  }, [api, user, hash, route, go, toast, refresh])
  const { index, queue } = state.data ?? {}
  const agenda = index?.next ? state.agenda : index
  return (
    <div className="dl-root dl-stack">
      <PageHeader
        title="项目交付"
        inGrid
        description={user.tenant_name + '　/　' + user.name}
        actions={
          <button type="button" onClick={refresh} className="ghost">
            <RefreshCw size={15} />
            刷新进度
          </button>
        }
      />
      <nav className="dl-tabs" aria-label="交付工作台">
        {Object.entries(pageLabels).map(([key, label]) =>
          key !== 'mappings' || full ? (
            <a
              key={key}
              href={key === 'home' ? '#delivery' : '#delivery/' + key}
              aria-current={key === active ? 'page' : undefined}
            >
              {label}
              {key === 'work' && !!queue?.open && <span>{queue.open}</span>}
            </a>
          ) : null,
        )}
      </nav>
      {state.error ? (
        <p className="err" role="alert">
          {state.error}
        </p>
      ) : !index ? (
        <p className="loading" role="status">
          正在核对项目交付记录…
        </p>
      ) : null}
      {index &&
        route === 'tasks' &&
        (agenda ? (
          <Agenda index={agenda} user={user} />
        ) : state.agendaError ? (
          <div className="panel dl-between" role="alert">
            <span>交付日程暂不可用。{state.agendaError}</span>
            <button className="ghost" type="button" onClick={refresh}>
              重新核对
            </button>
          </div>
        ) : (
          <p role="status" className="muted">
            正在核对全部生效契约的交付日程…
          </p>
        ))}
      <div ref={host} />
      <dialog id="promptBox" />
    </div>
  )
}
