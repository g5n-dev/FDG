'use client'

import {
  ArrowLeft,
  ArrowRight,
  ArrowDownUp,
  ArrowUp,
  ArrowDown,
  Download,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  CircleDashed,
  ClipboardList,
  Clock3,
  FlaskConical,
  GitBranch,
  Headphones,
  ListFilter,
  LoaderCircle,
  Mail,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Share2,
  Send,
  Settings2,
  ShieldCheck,
  Square,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { ApiError, describe } from '../../lib/api'
import type { Api } from '../../lib/types'
import { Pending, time, useResource } from '../evidence/shared'
import { display, target, type Context, type Rule, type IntentInfo, type Metric, type Issue } from './model'
import Schedules from './Schedules'
import s from './Replay.module.css'

type Props = Context & { id: string }
const listPageSize = 15
const resultPageSize = 20

// Poll only active work, never overlap requests, and keep the last successful
// reading visible across a transient error. Keep the shell while paging within
// the same resource, but never show another project's previous response.
export function useMonitor<T>(
  api: Api,
  path: string,
  active: (value: T) => boolean,
  refreshOnReturn = false,
) {
  const [serial, setSerial] = useState(0)
  const reload = useCallback(() => setSerial((n) => n + 1), [])
  const [state, setState] = useState<{ key: string; data?: T; error: string }>()
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    let reading = false
    let delay = 1000
    let watch = true
    async function read() {
      if (reading || controller.signal.aborted || document.hidden || !watch) return
      window.clearTimeout(timer)
      reading = true
      try {
        const data = await api<T>(path, { signal: controller.signal })
        if (controller.signal.aborted) return
        setState({ key: path, data, error: '' })
        watch = active(data)
        delay = 1400
      } catch (err) {
        if (controller.signal.aborted) return
        watch = !(err instanceof ApiError) || err.status === 429 || err.status >= 500
        const error = describe(err) + (watch ? ' 正在重新连接。' : '')
        setState((old) => ({ key: path, data: watch && old?.key === path ? old.data : undefined, error }))
        delay = Math.min(15000, delay * 2)
      } finally {
        reading = false
        if (!controller.signal.aborted && watch && !document.hidden) timer = window.setTimeout(read, delay)
      }
    }
    function visible() {
      if (document.hidden) return
      // A late acknowledgement can change even a finished report. Discard
      // any pre-resume read and recheck the exact history cursor once.
      if (refreshOnReturn) {
        controller.abort()
        reload()
      } else void read()
    }
    document.addEventListener('visibilitychange', visible)
    void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [api, path, serial, active, refreshOnReturn, reload])
  return {
    data: state?.key.split('?')[0] === path.split('?')[0] ? state.data : undefined,
    changing: state?.key !== path,
    error: state?.key === path ? state.error : '',
    reload,
  }
}

export function Pagination({
  offset,
  size,
  total,
  change,
}: {
  offset: number
  size: number
  total: number
  change: (n: number) => void
}) {
  if (total <= size && !offset) return null
  return (
    <div className={s.pagination}>
      <small>
        {offset < total ? offset + 1 + '–' + Math.min(total, offset + size) + ' / ' : ''}共 {total} 条
      </small>
      <div className={s.buttons}>
        <button type="button" onClick={() => change(Math.max(0, offset - size))} disabled={!offset}>
          <ChevronLeft />
          上一页
        </button>
        <button type="button" onClick={() => change(offset + size)} disabled={offset + size >= total}>
          下一页
          <ChevronRight />
        </button>
      </div>
    </div>
  )
}

function Warning({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className={s.error}>
      <CircleAlert />
      {children}
    </div>
  )
}

type CheckType = 'timing' | 'intent'
type Status = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
type TaskVerdict = 'pass' | 'fail' | 'unknown'
type Stage = CheckType | 'optimize' | 'freeze' | 'replay' | 'score' | 'report' | 'done'
type Scope = 'all' | 'risk' | 'labeled' | 'unlabeled'
type ResultScope = 'all' | 'risk' | 'wrong' | 'unknown'
type Plan = {
  auto_optimize: boolean
  auto_report: boolean
  scope: Scope
  checks: CheckType[]
  intent: string
  min_accuracy: number
  max_risk_rate: number
  batch_size: number
  min_labeled: number
  channels: string[]
  candidate: Rule[] | null
}
type Summary = {
  calls: number
  turns: number
  known: number
  correct: number
  accuracy: number | null
  candidate_accuracy: number | null
  fixed: number
  regressed: number
  risk_calls: number
  risk_rate: number | null
  issues: Record<Issue, number>
  north_star: Metric
  contract_verdict: TaskVerdict
}
export type Task = {
  baseline_source?: 'parent_candidate' | 'active'
  source: 'manual' | 'schedule' | 'assistant' | 'agent'
  suggested_rules?: Rule[]
  optimization: string
  report: string
  id: string
  name: string
  project_id: string
  contract_version: number
  status: Status
  stage: Stage
  verdict: TaskVerdict | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  actor: string
  error: string
  rule_version: number
  total: number
  processed: number
  step_processed?: number
  plan: Plan
  summary: Summary | null
  parent_id: string | null
  share: { id: string; expires_at: string; include_breakdown?: boolean } | null
  stale: boolean
  steps: {
    key: string
    status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
    at: string | null
  }[]
}
export type CallRow = {
  id: string
  title: string
  external_id: string
  revision: number
  risks: number
  issues: Issue[]
  longest_ms: number
  overlaps: number
  turns: {
    turn: number
    start_ms: number
    end_ms: number
    text: string
    intent: string
    expected: string
    candidate: string | null
    response_ms: number | null
    followups?: string[]
    flags: string[]
    related_turns: number[]
  }[]
}
type Channel = {
  confirmation_id?: string
  id: string
  name: string
  kind: 'email' | 'feishu' | 'dingtalk' | 'wecom' | 'webhook'
  mode: 'preview' | 'live'
}
type Subscription = { id: string; channel_id: string; event: 'all' | 'attention'; actor: string }
type Delivery = Pick<Channel, 'kind' | 'name' | 'mode'> & {
  id: string
  channel_id: string
  status: 'queued' | 'sending' | 'sent' | 'failed' | 'preview' | 'superseded'
  uncertain?: boolean
  reviewed_delivery?: string
  accepted_prior?: string
  accepted_delivery?: string
  detail: string
  created_at: string
  title: string
  text: string
}
type Notifications = { channels: Channel[]; subscriptions: Subscription[] }
type TaskList = Notifications & { items: Task[]; total: number }
type Detail = Notifications & {
  task: Task
  items: CallRow[]
  total: number
  deliveries: Delivery[]
  delivery_page: {
    total: number
    failed: number
    start: number
    end: number
    older: string | null
    newer: string | null
  }
  delivery_checks?: Record<string, { id: string; pending: boolean; uncertain_delivery?: string }>
}
type EditableRule = { intent: string; words: string }
const statuses = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
}
const checks = { timing: '时间质检', intent: '意图识别' }
const scopes = { all: '全部通话', risk: '时间异常', labeled: '已有标注', unlabeled: '待标注' }
const filters = { all: '全部结果', risk: '时间异常', wrong: '原规则错判', unknown: '含未确认轮次' }
const verdicts = { pass: '通过', fail: '不通过', unknown: '证据不足' }
const stages: Record<string, string> = {
  optimize: '搜索候选',
  freeze: '冻结样本',
  replay: '沙盒回放',
  score: '评测计分',
  report: '生成报告',
  done: '完成',
  ...checks,
}
const issues: Record<Issue, string> = {
  late: '响应超时',
  silence: '长静默',
  overlap: '坐席抢话',
  unanswered: '未见回复',
}
const kinds = {
  email: '邮件',
  feishu: '飞书机器人',
  dingtalk: '钉钉机器人',
  wecom: '企业微信机器人',
  webhook: 'Webhook 机器人',
}
const deliveryText = {
  queued: '排队中',
  sending: '发送中',
  sent: '已发送',
  superseded: '未重发',
  failed: '发送失败',
  preview: '仅预览',
}
const events = { all: '所有任务结束时', attention: '仅不通过、证据不足或失败时' }
const active = (task: Task) => task.status === 'queued' || task.status === 'running'
const watchList = (data: TaskList) => data.items.some(active)
const watchDetail = (data: Detail) =>
  active(data.task) ||
  data.deliveries.some((d) => d.status === 'queued' || d.status === 'sending') ||
  Object.values(data.delivery_checks ?? {}).some((check) => check.pending)
const route = (ctx: Context, id?: string) => ctx.link + '/replay' + (id ? '/' + encodeURIComponent(id) : '')
const path = (ctx: Context, id?: string) => ctx.path + '/replays' + (id ? '/' + encodeURIComponent(id) : '')
const channelTitle = (c: Pick<Channel, 'kind' | 'name' | 'mode'>) =>
  c.mode === 'live' ? kinds[c.kind] + ' · ' + c.name + ' · 真实发送' : c.name + ' · 仅预览'
const ms = (n: number) =>
  Math.floor(n / 60000) +
  ':' +
  String(Math.floor(n / 1000) % 60).padStart(2, '0') +
  '.' +
  String(n % 1000).padStart(3, '0')
const pct = (n: number | null) => display(n, '%')
function confirmations(channels: Channel[]) {
  return Object.fromEntries(channels.filter((c) => c.mode === 'live').map((c) => [c.id, c.confirmation_id]))
}

// A poll can replace a group without changing its visible id or name. Keep
// the reviewed destination and retire a stale choice before rendering it.
function useRecipients(channels: Channel[], initial: string[] = []) {
  const selected = (ids: string[]) => channels.filter((c) => ids.includes(c.id))
  const [draft, setDraft] = useState(() => ({ picks: selected(initial), changed: false }))
  const picks = draft.picks.filter((old) =>
    channels.some(
      (c) =>
        c.id === old.id &&
        c.mode === old.mode &&
        c.kind === old.kind &&
        c.name === old.name &&
        c.confirmation_id === old.confirmation_id,
    ),
  )
  if (picks.length !== draft.picks.length) setDraft({ picks, changed: true })
  const select = (ids: string[]) => setDraft({ picks: selected(ids), changed: false })
  return { picks, changed: draft.changed, select, choose: (id: string) => select([id]) }
}

const recipientChanged = '通知目标已变化，已清除受影响的选择。请核对接收范围后重新选择。'

function confirmLive(channels: Channel[], action: string) {
  const live = channels.filter((c) => c.mode === 'live')
  if (live.some((c) => !c.confirmation_id)) {
    window.alert('无法核对通知目标，请升级服务并刷新渠道。')
    return false
  }
  return (
    !live.length ||
    window.confirm(
      action + '将通过以下渠道向外部发送任务摘要，请确认接收范围。\n' + live.map(channelTitle).join('\n'),
    )
  )
}

function useCommand(api: Api, onConflict?: () => void) {
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const writing = useRef(false)
  const operation = useRef<{ payload: string; key: string } | null>(null)
  async function post<T>(endpoint: string, body: Record<string, unknown>, unique = false) {
    if (writing.current) return
    writing.current = true
    setBusy(endpoint)
    setError('')
    try {
      const payload = JSON.stringify([endpoint, body])
      if (unique && operation.current?.payload !== payload)
        operation.current = { payload, key: crypto.randomUUID() }
      const answer = await api<T>(endpoint, {
        method: 'POST',
        body: unique ? { ...body, operation: operation.current?.key } : body,
      })
      operation.current = null
      return answer
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && body.confirm_live) onConflict?.()
      setError(describe(err))
    } finally {
      writing.current = false
      setBusy('')
    }
  }
  return { busy: !!busy, error, post, setError }
}

function Modal({
  title,
  children,
  close,
  busy = false,
}: {
  title: string
  children: ReactNode
  close: () => void
  busy?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = ref.current
    node?.showModal()
    return () => node?.close()
  }, [])
  return (
    <dialog
      ref={ref}
      className={s.dialog}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault()
        if (!busy) close()
      }}
    >
      <div className={s.heading}>
        <h2>{title}</h2>
        <button type="button" disabled={busy} className="ghost" aria-label="关闭" onClick={close}>
          <X />
        </button>
      </div>
      {children}
    </dialog>
  )
}

function ChannelPicker({
  channels,
  selected,
  change,
}: {
  channels: Channel[]
  selected: string
  change: (key: string) => void
}) {
  return (
    <label className="field">
      通知渠道
      <select aria-label="通知渠道" value={selected} onChange={(e) => change(e.target.value)}>
        <option value="">请选择邮件或机器人渠道</option>
        {channels.map((c) => (
          <option value={c.id} key={c.id}>
            {channelTitle(c)}
          </option>
        ))}
      </select>
    </label>
  )
}

function Subscriptions({
  ctx,
  data,
  reload,
  close,
}: {
  ctx: Context
  data: Notifications
  reload: () => void
  close: () => void
}) {
  const {
    picks: [choice],
    choose: setChannel,
    changed,
  } = useRecipients(data.channels)
  const [event, setEvent] = useState<Subscription['event']>('all')
  const cmd = useCommand(ctx.api, () => {
    setChannel('')
    reload()
  })
  const channels = data.channels
  const base = path(ctx) + '/subscriptions'
  async function add() {
    if (!choice || !confirmLive([choice], '开启订阅后，每次符合条件的任务结束时，系统')) return
    const saved = await cmd.post(base, {
      channel_id: choice.id,
      event,
      ...(choice.mode === 'live' ? { confirm_live: true, confirmation_id: choice.confirmation_id } : {}),
    })
    if (saved) {
      reload()
      setChannel('')
      ctx.toast('已订阅当前合同版本的任务结果。', 'success')
    }
  }
  async function remove(s: Subscription) {
    if (await cmd.post(base + '/' + encodeURIComponent(s.id) + '/delete', {})) {
      reload()
      ctx.toast('已取消订阅。', 'success')
    }
  }
  return (
    <Modal title="管理订阅" busy={cmd.busy} close={close}>
      <p>仅订阅你在本合同版本下启用自动报告的手动或定时任务。助手和代理发起的任务不自动推送。</p>
      <fieldset disabled={cmd.busy} className={s.stack}>
        <div className={s.subscriptionList}>
          {data.subscriptions.map((sub) => {
            const c = channels.find((x) => x.id === sub.channel_id)
            return (
              <div className={s.heading} key={sub.id}>
                <div>
                  <b>{c ? channelTitle(c) : '渠道已不可用'}</b>
                  <small>{events[sub.event]}</small>
                </div>
                <button type="button" onClick={() => remove(sub)}>
                  取消订阅
                </button>
              </div>
            )
          })}
          {!data.subscriptions.length && <small>当前合同版本还没有订阅。</small>}
        </div>
        {channels.length ? (
          <>
            <ChannelPicker channels={channels} selected={choice?.id ?? ''} change={setChannel} />
            <label className="field">
              通知条件
              <select
                value={event}
                aria-label="通知条件"
                onChange={(e) => setEvent(e.target.value as Subscription['event'])}
              >
                {Object.entries(events).map(([value, text]) => (
                  <option value={value} key={value}>
                    {text}
                  </option>
                ))}
              </select>
            </label>
            <small>
              {choice?.mode === 'live'
                ? '此渠道会向实际收件人发送通知。'
                : '预览渠道只生成通知正文，不会对外发送。'}
            </small>
            <button type="button" className="primary" onClick={add} disabled={!choice}>
              添加订阅
            </button>
          </>
        ) : (
          <p>尚未配置通知渠道，请联系管理员配置邮件或机器人。</p>
        )}
        {changed && <Warning>{recipientChanged}</Warning>}
        {cmd.error && <Warning>{cmd.error}</Warning>}
      </fieldset>
    </Modal>
  )
}

function Share({
  ctx,
  task,
  close,
  reload,
}: {
  ctx: Context
  task: Task
  close: () => void
  reload: () => void
}) {
  const [days, setDays] = useState('7')
  const [breakdown, setBreakdown] = useState(true)
  const [id, setId] = useState(task.share?.id || '')
  const [message, setMessage] = useState('')
  const field = useRef<HTMLInputElement>(null)
  const cmd = useCommand(ctx.api)
  const url = location.origin + location.pathname + ctx.link + '/shared/' + encodeURIComponent(id)
  const endpoint = path(ctx, task.id)
  async function create() {
    const answer = await cmd.post<{ id: string }>(endpoint + '/share', {
      days: Number(days),
      include_breakdown: breakdown,
    })
    if (answer) {
      setId(answer.id)
      reload()
      setMessage('已生成链接。')
    }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(url)
      setMessage('分享链接已复制。')
    } catch {
      field.current?.select()
      setMessage('已选中链接，请手动复制。')
    }
  }
  async function revoke() {
    if (!confirm('撤回后，原有看板链接将无法再打开。继续撤回吗？')) return
    if (await cmd.post(endpoint + '/unshare', {})) {
      reload()
      ctx.toast('分享已撤回。', 'success')
      close()
    }
  }
  return (
    <Modal title="分享看板" busy={cmd.busy} close={close}>
      <div className={s.note}>
        <ShieldCheck />
        仅授权访问本项目的 FDE 可查看只读摘要。分享链接不提供通话原文和录音。
      </div>
      <fieldset className={s.stack} disabled={cmd.busy}>
        {id ? (
          <>
            <label className="field">
              分享链接
              <input
                readOnly
                aria-label="分享链接"
                ref={field}
                value={url}
                onClick={(e) => e.currentTarget.select()}
              />
            </label>
            {task.share?.id === id && (
              <small>
                有效期至 {time(task.share.expires_at)} ·{' '}
                {task.share.include_breakdown === false ? '不含异常分类' : '包含异常分类'}
              </small>
            )}
            <div className={s.buttons}>
              <button type="button" className="primary" onClick={copy}>
                复制分享链接
              </button>
              <a className="btn" href={url}>
                打开只读看板
              </a>
              <button type="button" className="danger" onClick={revoke}>
                撤回分享
              </button>
            </div>
          </>
        ) : (
          <>
            <label className="field">
              有效天数
              <input
                value={days}
                onChange={(e) => setDays(e.target.value)}
                type="number"
                min={1}
                max={30}
                step={1}
              />
            </label>
            <label className={s.checkbox}>
              <input type="checkbox" checked={breakdown} onChange={(e) => setBreakdown(e.target.checked)} />
              包含异常分类统计
            </label>
            <button
              type="button"
              className="primary"
              disabled={!Number.isInteger(Number(days)) || +days < 1 || +days > 30}
              onClick={create}
            >
              生成分享链接
            </button>
          </>
        )}
        {message && <small role="status">{message}</small>}
        {cmd.error && <Warning>{cmd.error}</Warning>}
      </fieldset>
    </Modal>
  )
}

function EarlierAcceptance({ delivery }: { delivery: Delivery }) {
  const accepted = delivery.accepted_prior ?? delivery.accepted_delivery
  if (!accepted || accepted === delivery.reviewed_delivery) return null
  return <small>同一接收方已受理的更早投递 {accepted}</small>
}

type DeliveryView = 'delivery_id' | 'delivery_before' | 'delivery_after' | 'latest'

function receiptRoute(ctx: Props) {
  const [, , , , , kind, value, filter, position] = ctx.hash.split('/')
  const field =
    kind === 'delivery_id' || kind === 'delivery_before' || kind === 'delivery_after' ? kind : null
  const scope: ResultScope =
    filter === 'unknown' || filter === 'wrong' || filter === 'risk' ? filter : 'all'
  const offset = /^\d{1,9}$/.test(position) ? Number(position) : 0
  return { field, value: value ?? '', scope, offset, focus: !!field || kind === 'latest' }
}

function Deliveries({
  ctx,
  data,
  reload,
  scope,
  offset,
}: {
  ctx: Props
  data: Detail
  reload: () => void
  scope: ResultScope
  offset: number
}) {
  const { field, value, focus } = receiptRoute(ctx)
  const section = useRef<HTMLElement>(null)
  useEffect(() => {
    if (focus) section.current?.scrollIntoView({ block: 'start' })
  }, [focus])
  const page = data.delivery_page
  const { newer, older } = page
  function show(kind: DeliveryView, key = '-') {
    ctx.go([route(ctx, data.task.id), kind, key, scope, offset].join('/'))
  }
  const {
    picks: [chosen],
    choose: setChannel,
    changed,
  } = useRecipients(data.channels)
  const previous = new Set(
    data.deliveries.flatMap((d) => [d.reviewed_delivery, d.accepted_prior, d.accepted_delivery]),
  )
  const check = chosen?.mode === 'live' ? data.delivery_checks?.[chosen.id] : undefined
  const unknown = check?.uncertain_delivery
    ? '更早的投递结果仍未知，编号 ' + check.uncertain_delivery
    : '上次投递结果未知'
  const cmd = useCommand(ctx.api, () => {
    setChannel('')
    reload()
  })
  async function notify() {
    const action = check
      ? unknown + '，重发可能造成重复。请确认已核对接收端且仍需重发。\n手动通知'
      : '手动通知'
    if (!chosen || check?.pending || !confirmLive([chosen], action)) return
    const sent = await cmd.post(
      path(ctx, data.task.id) + '/notify',
      {
        channel_id: chosen.id,
        ...(check ? { reviewed_delivery: check.id } : {}),
        ...(chosen.mode === 'live' ? { confirm_live: true, confirmation_id: chosen.confirmation_id } : {}),
      },
      true,
    )
    if (sent) {
      setChannel('')
      reload()
      ctx.toast('已提交通知，请查看投递状态。', 'success')
    }
  }
  return (
    <section ref={section} className={'panel ' + s.stack}>
      <div className={s.heading}>
        <h2>
          <Send />
          结果通知 <small>{page.total} 条</small>
        </h2>
        {page.failed > 0 && <small>其中 {page.failed} 条失败或结果未知</small>}
      </div>
      {(page.total > 100 || field) && (
        <>
          <form
            className={s.notify}
            onSubmit={(event) => {
              event.preventDefault()
              const id = String(new FormData(event.currentTarget).get('receipt') ?? '').trim()
              if (id) show('delivery_id', id)
            }}
          >
            <label className="field">
              完整投递编号
              <input
                name="receipt"
                placeholder="delivery_…"
                autoComplete="off"
                required
                maxLength={128}
                pattern="[A-Za-z0-9_\-]+"
                defaultValue={field === 'delivery_id' ? value : ''}
              />
            </label>
            <button type="submit">按编号查找</button>
          </form>
          <div className={s.pagination}>
            {page.start > 0 && (
              <small>
                {page.start}–{page.end} / {page.total}
              </small>
            )}
            <div className={s.buttons}>
              {newer && (
                <button type="button" onClick={() => show('delivery_after', newer)}>
                  <ChevronLeft />
                  较新投递
                </button>
              )}
              {older && (
                <button type="button" onClick={() => show('delivery_before', older)}>
                  更早投递
                  <ChevronRight />
                </button>
              )}
              {field && (
                <button type="button" onClick={() => show('latest')}>
                  返回最新投递
                </button>
              )}
            </div>
          </div>
        </>
      )}
      {!field &&
        data.task.status === 'completed' &&
        data.task.actor === ctx.user.id &&
        data.channels.length > 0 && (
          <div className={s.notify}>
            <ChannelPicker channels={data.channels} selected={chosen?.id ?? ''} change={setChannel} />
            <button type="button" disabled={cmd.busy || !chosen || check?.pending} onClick={notify}>
              <Send />
              手动通知
            </button>
          </div>
        )}
      {changed && <Warning>{recipientChanged}</Warning>}
      {check && (
        <Warning>
          {check.pending
            ? '该渠道已有通知排队或发送中，请等待投递结果。'
            : unknown + '。请先核对接收端，避免重复发送。'}
        </Warning>
      )}
      {cmd.error && <Warning>{cmd.error}</Warning>}
      {!data.deliveries.length && (
        <small>
          {field
            ? '未找到可查看的投递，请核对任务和编号或返回最新投递。'
            : data.task.plan.channels.length && active(data.task)
              ? '任务结束后将按配置生成通知。'
              : '暂无投递记录。'}
        </small>
      )}
      {data.deliveries
        .filter((d) => d.accepted_prior)
        .map((d) => (
          <Warning key={d.id}>
            {d.name} ·{' '}
            {d.status === 'sent'
              ? '原通知和重发均已受理，收件方可能重复收到通知。'
              : d.uncertain
                ? '原通知已受理，重发结果未知。'
                : '原通知已受理，重发仍在发送中。'}
            请先核对接收端，避免再次发送。
          </Warning>
        ))}
      {data.deliveries.map((d) => (
        <details key={d.id} id={`replay-receipt-${d.id}`} className={s.delivery}>
          <summary>
            {d.kind === 'email' ? <Mail /> : <Bot />}
            <span>
              <b>{d.name}</b>
              <small>
                {d.reviewed_delivery ? '重发 · ' : previous.has(d.id) ? '原通知 · ' : ''}
                {kinds[d.kind]} · {time(d.created_at)}
              </small>
            </span>
            <span
              className={'badge ' + (d.status === 'failed' ? 'bad' : d.status === 'sent' ? 'good' : '')}
            >
              {d.uncertain ? '结果未知' : deliveryText[d.status]}
            </span>
            <ChevronDown />
          </summary>
          <div className={s.body}>
            <b>{d.title}</b>
            {(d.mode === 'live' || d.status === 'failed') && <small>投递编号 {d.id}</small>}
            {d.reviewed_delivery && <small>关联投递 {d.reviewed_delivery}</small>}
            <EarlierAcceptance delivery={d} />
            <p>{d.text}</p>
            {d.detail && d.status !== 'failed' && <small>{d.detail}</small>}
          </div>
        </details>
      ))}
      {data.deliveries
        .filter((d) => d.status === 'failed')
        .map((d) => (
          <Warning key={d.id}>
            <div className={s.failureRecord}>
              <span>
                {d.name} · {d.detail || '投递失败，请检查渠道配置。'}
              </span>
              <small>投递编号 {d.id}</small>
              <button
                type="button"
                aria-controls={`replay-receipt-${d.id}`}
                onClick={() => {
                  const receipt = document.getElementById(`replay-receipt-${d.id}`)
                  if (receipt instanceof HTMLDetailsElement) {
                    receipt.open = true
                    receipt.querySelector('summary')?.focus()
                    receipt.scrollIntoView({ block: 'center' })
                  }
                }}
              >
                查看投递详情
              </button>
            </div>
          </Warning>
        ))}
    </section>
  )
}

const editable = (rules: Rule[]): EditableRule[] =>
  rules.map((x) => ({ intent: x.intent, words: x.keywords.join('，') }))
function validateRules(rules: EditableRule[]): Rule[] {
  if (!rules.length || rules.length > 40) throw Error('请配置 1 至 40 条候选规则。')
  const names = new Set<string>()
  const words = new Set<string>()
  return rules.map((r, i) => {
    const intent = r.intent.trim()
    const keywords = r.words
      .split(/[,，、;；\n]+/)
      .map((x) => x.trim())
      .filter(Boolean)
    if (!intent || names.has(intent.toLowerCase()))
      throw Error('第 ' + (i + 1) + ' 条规则的意图为空或重复。')
    names.add(intent.toLowerCase())
    if (!keywords.length || keywords.length > 25 || keywords.some((x) => Array.from(x).length > 50))
      throw Error('第 ' + (i + 1) + ' 条规则需要 1 至 25 个关键词，每个不超过 50 字。')
    for (const word of keywords) {
      if (words.has(word.toLowerCase())) throw Error('关键词“' + word + '”出现多次，请保留一处。')
      words.add(word.toLowerCase())
    }
    return { intent, keywords }
  })
}

function Candidate({
  rules,
  change,
  reset,
}: {
  rules: EditableRule[]
  change: (rows: EditableRule[]) => void
  reset: () => void
}) {
  function edit(i: number, patch: Partial<EditableRule>) {
    change(rules.map((row, n) => (i === n ? { ...row, ...patch } : row)))
  }
  function move(i: number, direction: number) {
    const copy = rules.slice()
    copy.splice(i + direction, 0, ...copy.splice(i, 1))
    change(copy)
  }
  return (
    <div className={s.stack}>
      <div className={s.heading}>
        <b>候选规则 · {rules.length} / 40</b>
        <button className="ghost" type="button" onClick={reset}>
          还原当前规则
        </button>
      </div>
      <small>
        按从上到下的顺序匹配。每条规则最多 25 个关键词，用逗号分隔，关键词不能重复。只在本次回放中比较。
      </small>
      <div className={s.rules}>
        {rules.map((r, i) => (
          <div key={i} className={s.rule}>
            <label className="field">
              意图 {i + 1}
              <input
                required
                maxLength={80}
                aria-label={'候选意图 ' + (i + 1)}
                value={r.intent}
                onChange={(e) => edit(i, { intent: e.target.value })}
              />
            </label>
            <label className="field">
              关键词
              <input
                required
                aria-label={'候选关键词 ' + (i + 1)}
                value={r.words}
                onChange={(e) => edit(i, { words: e.target.value })}
              />
            </label>
            <div className={s.mini}>
              <button
                type="button"
                aria-label={'上移候选 ' + (i + 1)}
                disabled={!i}
                onClick={() => move(i, -1)}
              >
                <ArrowUp />
              </button>
              <button
                type="button"
                aria-label={'下移候选 ' + (i + 1)}
                disabled={i === rules.length - 1}
                onClick={() => move(i, 1)}
              >
                <ArrowDown />
              </button>
              <button
                type="button"
                aria-label={'删除候选 ' + (i + 1)}
                onClick={() => change(rules.filter((_, n) => n !== i))}
              >
                <X />
              </button>
            </div>
          </div>
        ))}
      </div>
      <div>
        <button
          type="button"
          disabled={rules.length >= 40}
          onClick={() => change([...rules, { intent: '', words: '' }])}
        >
          <Plus />
          添加候选规则
        </button>
      </div>
    </div>
  )
}

function Composer({
  ctx,
  channels,
  subscriptions,
  reload,
  readError,
  source,
  close,
}: {
  ctx: Props
  channels: Channel[]
  subscriptions: Subscription[]
  reload: () => void
  readError: string
  source?: Task
  close: () => void
}) {
  const defaults = source?.plan
  const catalog = useResource<IntentInfo>(ctx.api, ctx.path + '/intents')
  const [name, setName] = useState(() => (source ? source.name.slice(0, 74) + ' · 复跑' : ''))
  const [scope, setScope] = useState<Scope>(defaults?.scope ?? 'all')
  const [intent, setIntent] = useState(defaults?.intent ?? '')
  const [selected, setSelected] = useState<CheckType[]>(defaults?.checks ?? ['timing', 'intent'])
  const [automatic, setAutomatic] = useState(defaults?.auto_optimize ?? false)
  const [autoReport, setAutoReport] = useState(defaults?.auto_report ?? true)
  const [compare, setCompare] = useState(!!defaults?.candidate)
  const [candidate, setCandidate] = useState<EditableRule[] | null>(() =>
    defaults?.candidate ? editable(defaults.candidate) : null,
  )
  const {
    picks,
    changed,
    select: setTargets,
  } = useRecipients(channels, source?.actor === ctx.user.id ? defaults?.channels : [])
  const targets = picks.map((c) => c.id)
  const [limit, setLimit] = useState(String(defaults?.max_risk_rate ?? 10))
  const [min, setMin] = useState(String(defaults?.min_accuracy ?? 90))
  const [labels, setLabels] = useState(String(defaults?.min_labeled ?? 1))
  const [batch, setBatch] = useState(String(defaults?.batch_size ?? 25))
  const [rejectedCatalog, setRejectedCatalog] = useState<Channel[] | null>(null)
  const refreshing = channels === rejectedCatalog
  const cmd = useCommand(ctx.api, () => {
    setTargets([])
    setRejectedCatalog(channels)
    reload()
  })
  const timing = selected.includes('timing')
  const recognition = selected.includes('intent')
  const hasCandidate = recognition && compare
  const list = autoReport ? picks : []
  const live = list.some((c) => c.mode === 'live')
  const order = [...selected, ...(['timing', 'intent'] as CheckType[]).filter((k) => !selected.includes(k))]
  const count = ctx.board.quality_counts
  const approximate = scope === 'labeled' ? count.all - count.unlabeled : count[scope]
  function toggle(check: CheckType) {
    setSelected(selected.includes(check) ? selected.filter((x) => x !== check) : [...selected, check])
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    if (cmd.busy || refreshing || changed) return
    if (!name.trim()) return cmd.setError('请填写任务名称。')
    if (!selected.length) return cmd.setError('请至少选择一个评测项。')
    try {
      const rules = hasCandidate ? validateRules(candidate ?? editable(catalog.data?.rules ?? [])) : null
      if (rules && JSON.stringify(rules) === JSON.stringify(catalog.data?.rules))
        return cmd.setError('候选与当前规则相同，请修改关键词、意图或顺序后再比较。')
      if (!confirmLive(list, '创建并运行任务后，系统')) return
      const task = await cmd.post<Task>(
        path(ctx),
        {
          name: name.trim(),
          scope,
          intent: intent.trim(),
          checks: selected,
          batch_size: Number(batch),
          min_accuracy: recognition ? Number(min) : 90,
          min_labeled: recognition ? Number(labels) : 1,
          max_risk_rate: timing ? Number(limit) : 10,
          auto_optimize: recognition && automatic,
          auto_report: autoReport,
          channels: list.map((c) => c.id),
          candidate: rules,
          ...(live ? { confirm_live: true, confirmation_ids: confirmations(list) } : {}),
        },
        true,
      )
      if (task && form.isConnected) ctx.go(route(ctx, task.id).slice(1))
    } catch (err) {
      cmd.setError(describe(err))
    }
  }
  return (
    <form onSubmit={submit} className={s.stack}>
      <fieldset disabled={cmd.busy} className={s.stack}>
        <div className={s.heading}>
          <h2>
            <FlaskConical />
            {source ? '复用配置' : '新建回放任务'}
          </h2>
          <button type="button" className="ghost" onClick={close}>
            <X />
            取消编排
          </button>
        </div>
        <div className={s.plan}>
          <div className={s.stack}>
            <section className={'panel ' + s.stack}>
              <h2>
                <span className={s.index}>1</span>确定回放范围
              </h2>
              <label className="field">
                任务名称
                <input
                  required
                  placeholder="填写本次评测的目的"
                  maxLength={80}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
              <div className={s.pair}>
                <label className="field">
                  样本范围
                  <select
                    aria-label="样本范围"
                    value={scope}
                    onChange={(e) => setScope(e.target.value as Scope)}
                  >
                    {Object.entries(scopes).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  筛选意图（可选）
                  <input
                    list="replay-intents"
                    maxLength={80}
                    value={intent}
                    onChange={(e) => setIntent(e.target.value)}
                    placeholder="全部意图"
                  />
                  <datalist id="replay-intents">
                    {catalog.data?.intents.map((n) => (
                      <option value={n} key={n} />
                    ))}
                  </datalist>
                </label>
              </div>
              <div className={s.pair}>
                <label className="field">
                  每批通话数
                  <input
                    type="number"
                    required
                    min={1}
                    max={25}
                    step={1}
                    value={batch}
                    onChange={(e) => setBatch(e.target.value)}
                  />
                </label>
                <small className={s.alignBottom}>每批处理 1–25 通，直至选中样本全部完成。</small>
              </div>
            </section>
            <section className={'panel ' + s.stack}>
              <div className={s.heading}>
                <h2>
                  <span className={s.index}>2</span>编排评测项
                </h2>
                {selected.length === 2 && (
                  <button
                    className="ghost"
                    type="button"
                    onClick={() => setSelected([...selected].reverse())}
                  >
                    <ArrowDownUp />
                    交换顺序
                  </button>
                )}
              </div>
              <small>勾选需要的评测项，按下方顺序执行。门槛仅用于这次任务。</small>
              {order.map((key, i) => (
                <div key={key} data-enabled={selected.includes(key)} className={s.check}>
                  <label className={s.checkbox}>
                    <input
                      type="checkbox"
                      checked={selected.includes(key)}
                      aria-label={checks[key]}
                      onChange={() => toggle(key)}
                    />
                    {checks[key]}
                    {selected.includes(key) && <small>第 {i + 1} 项</small>}
                  </label>
                  {key === 'timing' && timing && (
                    <>
                      <small>按照合同核对响应超时、长静默、抢话和未回复。</small>
                      <label className="field">
                        异常通话率上限（%）
                        <input
                          required
                          type="number"
                          min={0}
                          max={100}
                          step="any"
                          value={limit}
                          onChange={(e) => setLimit(e.target.value)}
                        />
                      </label>
                    </>
                  )}
                  {key === 'intent' && recognition && (
                    <>
                      <small>以人工确认的客户轮次为准。标注量不足时无法判定意图准确率。</small>
                      <div className={s.pair}>
                        <label className="field">
                          意图准确率下限（%）
                          <input
                            required
                            min={0}
                            max={100}
                            step="any"
                            type="number"
                            value={min}
                            onChange={(e) => setMin(e.target.value)}
                          />
                        </label>
                        <label className="field">
                          最低标注轮数
                          <input
                            required
                            min={1}
                            max={100000}
                            type="number"
                            step={1}
                            value={labels}
                            onChange={(e) => setLabels(e.target.value)}
                          />
                        </label>
                      </div>
                      <label className={s.checkbox}>
                        <input
                          type="checkbox"
                          checked={automatic}
                          onChange={(e) => {
                            setAutomatic(e.target.checked)
                            if (e.target.checked) setCompare(false)
                          }}
                        />
                        自动优化候选规则
                      </label>
                      {automatic && (
                        <small>
                          在最多 25
                          通已标注样本中搜索候选，有候选时再用本次全部样本比较。结果只用于评测，不发布规则。
                        </small>
                      )}
                      <label className={s.checkbox}>
                        <input
                          type="checkbox"
                          checked={compare}
                          onChange={(e) => {
                            setCompare(e.target.checked)
                            if (e.target.checked) setAutomatic(false)
                          }}
                        />
                        比较候选规则
                      </label>
                      {(compare || automatic) && (
                        <small>
                          有候选时按候选准确率判定。任一原本正确的轮次出现退化，本次评测即不通过。
                        </small>
                      )}
                      {compare &&
                        (catalog.data ? (
                          <Candidate
                            rules={candidate ?? editable(catalog.data.rules)}
                            reset={() => setCandidate(null)}
                            change={setCandidate}
                          />
                        ) : (
                          <Pending {...catalog} />
                        ))}
                    </>
                  )}
                </div>
              ))}
              {!selected.length && <Warning>至少选择一个评测项。</Warning>}
            </section>
          </div>
          <div className={s.stack}>
            <section className={'panel ' + s.stack}>
              <h2>
                <span className={s.index}>3</span>报告与通知
              </h2>
              <label className={s.checkbox}>
                <input
                  type="checkbox"
                  checked={autoReport}
                  onChange={(e) => {
                    setAutoReport(e.target.checked)
                    if (!e.target.checked) setTargets([])
                  }}
                />
                自动生成报告
              </label>
              {autoReport ? (
                <>
                  <small>
                    预览渠道只生成正文，真实渠道会对外发送。{channels.length > 12 && '最多选择 12 个渠道。'}
                  </small>
                  {channels.map((c) => (
                    <label className={s.channel} key={c.id}>
                      <input
                        type="checkbox"
                        checked={targets.includes(c.id)}
                        disabled={refreshing || (targets.length >= 12 && !targets.includes(c.id))}
                        onChange={(e) =>
                          setTargets(
                            e.target.checked ? [...targets, c.id] : targets.filter((x) => x !== c.id),
                          )
                        }
                      />
                      {c.kind === 'email' ? <Mail /> : <Bot />}
                      <span>
                        <b>{c.name}</b>
                        {c.mode === 'live' && <small>{kinds[c.kind]}</small>}
                      </span>
                      <span className={'badge ' + (c.mode === 'live' ? 'warn' : '')}>
                        {c.mode === 'live' ? '真实发送' : '仅预览'}
                      </span>
                    </label>
                  ))}
                  {!channels.length && <small>暂无可用渠道，请联系管理员配置。</small>}
                  {changed && (
                    <>
                      <Warning>{recipientChanged}</Warning>
                      <button type="button" onClick={() => setTargets(targets)}>
                        {targets.length ? '仅保留当前所选渠道' : '本次不另选通知渠道'}
                      </button>
                    </>
                  )}
                  {defaults?.channels.some((id) => !channels.some((c) => c.id === id)) && (
                    <small>已移除不可用的历史渠道，请重新核对通知范围。</small>
                  )}
                </>
              ) : (
                <small>本次不会自动生成报告或投递通知。回放结果仍可查看，完成后可手动生成报告。</small>
              )}
            </section>
            <section className={'panel ' + s.stack}>
              <h2>
                <ClipboardList />
                运行前核对
              </h2>
              <dl className={s.facts}>
                <dt>合同版本</dt>
                <dd>
                  {ctx.board.contract.contract_no} · v{ctx.board.contract.version}
                </dd>
                <dt>范围内通话</dt>
                <dd>
                  {approximate} 通{intent.trim() ? ' · 意图筛选前' : ''}
                </dd>
                <dt>评测顺序</dt>
                <dd>{selected.map((k) => checks[k]).join(' → ') || '未选择'}</dd>
                <dt>执行批量</dt>
                <dd>{batch || '—'} 通 / 批</dd>
                <dt>直接通知</dt>
                <dd>{list.length ? list.length + ' 个渠道' : '未额外选择'}</dd>
              </dl>
              {autoReport && !!subscriptions.length && (
                <div className={s.subscribed}>
                  <b>已有订阅 · {subscriptions.length}</b>
                  {subscriptions.map((sub) => {
                    const c = channels.find((x) => x.id === sub.channel_id)
                    return (
                      <small key={sub.id}>
                        {c ? channelTitle(c) : '渠道不可用'} · {events[sub.event]}
                      </small>
                    )
                  })}
                  <small>同一渠道只会收到一次自动通知。</small>
                </div>
              )}
              <div className={s.note}>
                <ShieldCheck />
                按当前合同版本冻结样本和规则，不改动已启用的意图规则或原始通话。
              </div>
              {source && <small>复用“{source.name}”的配置，样本与规则将重新读取。</small>}
              {cmd.error && <Warning>{cmd.error}</Warning>}
              {refreshing && (
                <small role="status">{readError || '正在重新核对可用渠道，已保留任务配置。'}</small>
              )}
              <button
                type="submit"
                className="primary"
                disabled={refreshing || changed || !selected.length || (hasCandidate && !catalog.data)}
              >
                <Play />
                {cmd.busy ? '正在创建…' : '创建并运行'}
              </button>
            </section>
          </div>
        </div>
      </fieldset>
    </form>
  )
}

const origins = { manual: '手动创建', schedule: '定时计划', assistant: '智能助手', agent: '授权代理' }
function StatusBadge({ task }: { task: Task }) {
  return (
    <span
      data-task-status={task.status}
      className={
        'badge ' +
        (task.status === 'completed'
          ? 'good'
          : task.status === 'failed'
            ? 'bad'
            : task.status === 'cancelled'
              ? 'gray'
              : '')
      }
    >
      {active(task) ? (
        <LoaderCircle className="spin" />
      ) : task.status === 'completed' ? (
        <CheckCircle2 />
      ) : task.status === 'failed' ? (
        <CircleAlert />
      ) : (
        <Square />
      )}
      {statuses[task.status]}
    </span>
  )
}
function Verdict({ value }: { value: TaskVerdict | null }) {
  if (!value) return <small>尚未判定</small>
  return (
    <span
      data-verdict={value}
      className={'badge ' + (value === 'pass' ? 'good' : value === 'fail' ? 'bad' : 'warn')}
    >
      {verdicts[value]}
    </span>
  )
}
function Progress({ task }: { task: Task }) {
  const phase = active(task) && (task.stage === 'intent' || task.stage === 'timing')
  const processed = phase ? (task.step_processed ?? task.processed) : task.processed
  return (
    <div className={s.progress}>
      <small>
        {active(task) && stages[task.stage] && stages[task.stage] + ' · '}
        {processed} / {task.total} 通
      </small>
      <progress max={Math.max(1, task.total)} value={processed} aria-label="已处理通话数" />
    </div>
  )
}
function RunAction({
  ctx,
  task,
  channels,
  reload,
}: {
  ctx: Context
  task: Task
  channels: Channel[]
  reload: () => void
}) {
  const cmd = useCommand(ctx.api, reload)
  const stop = active(task)
  const live = channels.filter((c) => c.mode === 'live' && task.plan.channels.includes(c.id))
  if (stop && task.actor !== ctx.user.id) return null
  async function execute() {
    if (stop) {
      if (!confirm('确认取消“' + task.name + '”？已执行的批次可能保留在任务记录中。')) return
    } else if (!confirmLive(live, '重新执行任务后，系统')) return
    const response = await cmd.post<Task>(
      path(ctx, task.id) + (stop ? '/cancel' : '/retry'),
      !stop && live.length ? { confirm_live: true, confirmation_ids: confirmations(live) } : {},
      true,
    )
    if (!response) return
    if (stop || response.id === task.id) reload()
    else ctx.go(route(ctx, response.id).slice(1))
  }
  return (
    <div className={s.runAction}>
      <button type="button" className={stop ? 'danger' : ''} disabled={cmd.busy} onClick={execute}>
        {stop ? <Square /> : <RotateCcw />}
        {stop ? '取消任务' : task.status === 'completed' ? '重新运行' : '重试任务'}
      </button>
      {cmd.error && <Warning>{cmd.error}</Warning>}
    </div>
  )
}
function exportReport(task: Task) {
  const stats = task.summary
  if (!stats) return
  const text = [
    task.name + ' · 沙盒回放汇总',
    '任务编号 ' +
      task.id +
      '　合同版本 v' +
      task.contract_version +
      (task.baseline_source === 'parent_candidate'
        ? '　基线为父任务候选'
        : '　规则版本 v' + task.rule_version),
    '创建于 ' + time(task.created_at) + '　' + (task.finished_at ? '结束于 ' + time(task.finished_at) : ''),
    '评测范围 ' +
      scopes[task.plan.scope] +
      '　评测顺序 ' +
      task.plan.checks.map((k) => checks[k]).join(' → '),
    '任务判定 ' + (task.verdict ? verdicts[task.verdict] : '未判定'),
    '回放 ' + stats.calls + ' 通　共 ' + stats.turns + ' 轮',
    ...(task.plan.checks.includes('timing')
      ? [
          '异常通话 ' +
            stats.risk_calls +
            ' 通　异常通话率 ' +
            pct(stats.risk_rate) +
            '　上限 ' +
            pct(task.plan.max_risk_rate),
          ...Object.entries(stats.issues).map(([key, n]) => (issues[key as Issue] || key) + ' ' + n),
        ]
      : []),
    ...(task.plan.checks.includes('intent')
      ? [
          '人工标注 ' + stats.known + ' 轮　准确 ' + stats.correct + ' 轮　准确率 ' + pct(stats.accuracy),
          '准确率下限 ' + pct(task.plan.min_accuracy) + '　最低标注 ' + task.plan.min_labeled + ' 轮',
          ...(task.plan.candidate || task.suggested_rules || stats.candidate_accuracy != null
            ? [
                '候选准确率 ' +
                  pct(stats.candidate_accuracy) +
                  '　修复 ' +
                  stats.fixed +
                  ' 轮　退化 ' +
                  stats.regressed +
                  ' 轮',
              ]
            : []),
        ]
      : []),
    '冻结时全合同主目标 ' +
      stats.north_star.label +
      ' ' +
      display(stats.north_star.value, stats.north_star.unit) +
      '　目标 ' +
      target(stats.north_star),
    '合同整体判定 ' + verdicts[stats.contract_verdict],
    task.optimization,
    task.report,
  ]
    .filter(Boolean)
    .join('\n')
  const url = URL.createObjectURL(new Blob(['\ufeff', text], { type: 'text/plain;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = 'FDG-回放汇总-' + task.id + '.txt'
  a.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function TaskOverview({
  ctx,
  task,
  channels,
  reload,
}: {
  ctx: Context
  task: Task
  channels: Channel[]
  reload: () => void
}) {
  const plan = task.plan
  const stats = task.summary
  const hasTiming = plan.checks.includes('timing')
  const hasIntent = plan.checks.includes('intent')
  const cmd = useCommand(ctx.api)
  async function report() {
    if (await cmd.post(path(ctx, task.id) + '/report', {})) {
      reload()
      ctx.toast('已生成评测报告。', 'success')
    }
  }
  return (
    <>
      <section className={'panel ' + s.stack}>
        <div className={s.heading}>
          <div>
            <div className={s.title}>
              <h2>{task.name}</h2>
              <StatusBadge task={task} />
            </div>
            <small>
              {origins[task.source]} · {task.actor}　{time(task.created_at)}　{task.id}
            </small>
          </div>
          <Progress task={task} />
        </div>
        <ol className={s.pipeline} aria-label="执行阶段">
          {task.steps.map((step, index) => (
            <li key={step.key + '-' + index} data-state={step.status}>
              <span>
                {step.status === 'completed' ? (
                  <Check />
                ) : step.status === 'running' ? (
                  <LoaderCircle className="spin" />
                ) : step.status === 'failed' ? (
                  <CircleAlert />
                ) : step.status === 'cancelled' ? (
                  <Square />
                ) : (
                  <CircleDashed />
                )}
              </span>
              <b>{stages[step.key] || step.key}</b>
              <small>
                {step.status === 'pending' ? '待执行' : statuses[step.status]}
                {step.at && ' · ' + time(step.at).split(' ').at(-1)}
              </small>
            </li>
          ))}
        </ol>
        {task.error && <Warning>{task.error}</Warning>}
        {task.actor !== ctx.user.id && (
          <small>当前任务由其他成员创建。你可以查看结果或复用配置，取消和分享等操作由创建者管理。</small>
        )}
        {task.stale && (
          <div className={s.caution}>
            <Clock3 />
            任务使用创建时的快照。当前数据或规则已有变化，请按需重新运行。
          </div>
        )}
        <div className={s.meta}>
          <span>
            {scopes[plan.scope]}
            {plan.intent ? ' · ' + plan.intent : ''}
          </span>
          <span>{plan.checks.map((k) => checks[k]).join(' → ')}</span>
          <span>
            {task.baseline_source === 'parent_candidate' ? '沿用父任务候选' : '规则 v' + task.rule_version}{' '}
            · {plan.batch_size} 通 / 批
          </span>
          <span>
            {plan.auto_optimize ? '自动优化' : plan.candidate ? '手工候选' : '不优化'} ·{' '}
            {plan.auto_report ? '自动报告' : '手动报告'}
          </span>
          {task.parent_id && (
            <a href={route(ctx, task.parent_id)}>
              上次任务
              <ArrowRight />
            </a>
          )}
        </div>
        <details className={s.config}>
          <summary>查看任务配置和时间</summary>
          <dl className={s.facts}>
            <dt>实际开始</dt>
            <dd>{task.started_at ? time(task.started_at) : '未开始'}</dd>
            <dt>结束时间</dt>
            <dd>{task.finished_at ? time(task.finished_at) : '未结束'}</dd>
            {hasTiming && (
              <>
                <dt>异常通话率上限</dt>
                <dd>{pct(plan.max_risk_rate)}</dd>
              </>
            )}
            {hasIntent && (
              <>
                <dt>意图准确率下限</dt>
                <dd>
                  {pct(plan.min_accuracy)} · 至少 {plan.min_labeled} 轮标注
                </dd>
              </>
            )}
            <dt>直接通知</dt>
            <dd>
              {plan.channels
                .map((id) => channels.find((c) => c.id === id)?.name || '历史渠道')
                .join('、') || '未选择'}
            </dd>
            {plan.candidate?.map((r) => (
              <div className={s.ruleLine} key={r.intent}>
                <dt>{r.intent}</dt>
                <dd>{r.keywords.join('、')}</dd>
              </div>
            ))}
          </dl>
        </details>
      </section>
      {stats && (
        <section className={'panel ' + s.stack}>
          <div className={s.heading}>
            <div className={s.title}>
              <h2>
                <ClipboardList />
                评测结果
              </h2>
              <Verdict value={task.verdict} />
            </div>
            <div className={s.buttons}>
              {!task.report && task.status === 'completed' && task.actor === ctx.user.id && (
                <button type="button" disabled={cmd.busy} onClick={report}>
                  {cmd.busy ? '正在生成…' : '生成报告'}
                </button>
              )}
              <button type="button" onClick={() => exportReport(task)}>
                <Download />
                导出聚合报告
              </button>
            </div>
          </div>
          <div className={s.metrics}>
            <div>
              <small>本次回放</small>
              <b>{stats.calls} 通</b>
              <small>共 {stats.turns} 轮</small>
            </div>
            {hasTiming && (
              <div>
                <small>异常通话率</small>
                <b>{pct(stats.risk_rate)}</b>
                <small>
                  {stats.risk_calls} 通异常 · 上限 {pct(plan.max_risk_rate)}
                </small>
              </div>
            )}
            {hasIntent && (
              <div>
                <small>意图准确率</small>
                <b>{pct(stats.accuracy)}</b>
                <small>
                  正确 {stats.correct} / 已标注 {stats.known} 轮 · 下限 {pct(plan.min_accuracy)}
                </small>
              </div>
            )}
            {hasIntent && (plan.candidate || stats.candidate_accuracy != null) && (
              <div>
                <small>候选准确率</small>
                <b>{pct(stats.candidate_accuracy)}</b>
                <small>
                  修复 {stats.fixed} 轮 · 退化 {stats.regressed} 轮
                </small>
              </div>
            )}
          </div>
          {hasTiming && (
            <div className={s.issueGrid} aria-label="异常分类">
              {Object.entries(issues).map(([key, label]) => {
                const count = stats.issues[key as Issue] ?? 0
                return (
                  <div key={key}>
                    <span>{label}</span>
                    <progress max={Math.max(1, stats.calls, count)} value={count} aria-label={label} />
                    <b>{count}</b>
                  </div>
                )
              })}
            </div>
          )}
          <div className={s.baseline}>
            <ShieldCheck />
            <span>
              冻结时全合同主目标　{stats.north_star.label}{' '}
              {display(stats.north_star.value, stats.north_star.unit)}　目标 {target(stats.north_star)}
            </span>
            <span className={s.subtle}>合同整体</span>
            <Verdict value={stats.contract_verdict} />
          </div>
          {task.optimization && (
            <div className={s.report}>
              <b>候选优化</b>
              <p>{task.optimization}</p>
              {!!task.suggested_rules?.length && (
                <details className={s.config}>
                  <summary>查看沙盒候选规则 · 未发布</summary>
                  <dl className={s.facts}>
                    {task.suggested_rules.map((r) => (
                      <div className={s.ruleLine} key={r.intent}>
                        <dt>{r.intent}</dt>
                        <dd>{r.keywords.join('、')}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
            </div>
          )}
          {task.report && (
            <div className={s.report}>
              <b>评测报告</b>
              <p>{task.report}</p>
            </div>
          )}
          {cmd.error && <Warning>{cmd.error}</Warning>}
        </section>
      )}
    </>
  )
}

function CallResult({
  ctx,
  row,
  plan,
  compare,
}: {
  ctx: Context
  row: CallRow
  plan: Plan
  compare: boolean
}) {
  const [open, setOpen] = useState(false)
  const [offset, setOffset] = useState(0)
  const id = encodeURIComponent(row.id)
  const intent = plan.checks.includes('intent')
  const timing = plan.checks.includes('timing')
  const labeled = row.turns.filter((t) => t.expected)
  const wrong = labeled.filter((t) => t.expected !== t.intent)
  return (
    <article className={s.call}>
      <div className={s.callRow}>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          aria-label={'查看逐轮结果 · ' + row.title}
        >
          <ChevronRight />
          <span>
            <b>{row.title}</b>
            <small>
              {row.external_id} · {row.revision ? '标注 v' + row.revision : '原始转写'} · {row.turns.length}{' '}
              轮
            </small>
          </span>
        </button>
        <div className={s.tags}>
          {timing &&
            (row.issues.length ? (
              row.issues.map((key) => (
                <span key={key} className="badge warn">
                  {issues[key]}
                </span>
              ))
            ) : (
              <span className="badge good">时间正常</span>
            ))}
          {intent && (
            <span className={'badge ' + (!labeled.length ? 'gray' : wrong.length ? 'bad' : 'good')}>
              {!labeled.length
                ? '待确认意图'
                : wrong.length
                  ? '意图错判 ' + wrong.length + ' 轮'
                  : '已标注 ' + labeled.length + ' 轮均正确'}
            </span>
          )}
        </div>
        <a href={ctx.link + '/call/' + id}>
          <Headphones />
          原通话
        </a>
      </div>
      {open && (
        <div className={s.turns}>
          {timing && (
            <div className={s.meta}>
              <span>最长静默 {display(row.longest_ms, 'ms')}</span>
              <span>抢话 {row.overlaps} 次</span>
              <span>时间异常 {row.risks} 项</span>
            </div>
          )}
          {row.turns.slice(offset, offset + 15).map((turn) => (
            <div className={s.turn} key={turn.turn}>
              <div className={s.heading}>
                <b>
                  第 {turn.turn} 轮　
                  <small>
                    {ms(turn.start_ms)} – {ms(turn.end_ms)}
                  </small>
                </b>
                <a href={ctx.link + '/annotate/' + id + '/' + turn.turn}>
                  定位标注
                  <ArrowRight />
                </a>
              </div>
              <p>{turn.text || '本轮无客户发言'}</p>
              <div className={s.tags}>
                {timing && (
                  <span className={s.subtle}>
                    响应 {turn.response_ms === null ? '未见回复' : display(turn.response_ms, 'ms')}
                  </span>
                )}
                {intent && (
                  <>
                    <span>预测 · {turn.intent || '未识别'}</span>
                    {!!turn.followups?.length && <span>追加诉求 · {turn.followups.join('、')}</span>}
                    <span
                      className={
                        'badge ' +
                        (!turn.expected ? 'gray' : turn.expected === turn.intent ? 'good' : 'bad')
                      }
                    >
                      人工 · {turn.expected || '未确认'}
                    </span>
                    {compare && <span className="badge">候选 · {turn.candidate || '未识别'}</span>}
                  </>
                )}
                {timing &&
                  turn.flags.map((flag) => (
                    <span className="badge warn" key={flag}>
                      {flag}
                    </span>
                  ))}
                {!!turn.related_turns.length && <small>关联第 {turn.related_turns.join('、')} 轮</small>}
              </div>
            </div>
          ))}
          <Pagination offset={offset} total={row.turns.length} size={15} change={setOffset} />
        </div>
      )}
    </article>
  )
}

function TaskView({ ctx }: { ctx: Props }) {
  const receipt = receiptRoute(ctx)
  const [scope, setScope] = useState<ResultScope>(receipt.scope)
  const [offset, setOffset] = useState(receipt.offset)
  const [modal, setModal] = useState<'subscribe' | 'share' | 'reuse' | null>(null)
  const endpoint =
    path(ctx, ctx.id) +
    '?limit=' +
    resultPageSize +
    '&offset=' +
    offset +
    '&scope=' +
    scope +
    (receipt.field ? '&' + receipt.field + '=' + encodeURIComponent(receipt.value) : '')
  const state = useMonitor(ctx.api, endpoint, watchDetail, true)
  const data = state.data
  const back = (
    <a href={route(ctx)}>
      <ArrowLeft />
      全部回放任务
    </a>
  )
  if (!data)
    return (
      <div className={'panel ' + s.stack}>
        {back}
        {receipt.field && (
          <button type="button" onClick={() => ctx.go(route(ctx, ctx.id))}>
            返回最新投递
          </button>
        )}
        <Pending {...state} />
      </div>
    )
  const { task } = data
  if (
    task.id !== ctx.id ||
    task.project_id !== ctx.board.contract.project_id ||
    task.contract_version !== ctx.board.contract.version
  )
    return (
      <div className={'panel ' + s.stack}>
        {back}
        <Warning>任务不属于当前项目或合同版本。</Warning>
      </div>
    )
  if (modal === 'reuse')
    return (
      <Composer
        ctx={ctx}
        reload={state.reload}
        readError={state.error}
        subscriptions={data.subscriptions}
        channels={data.channels}
        source={task}
        close={() => setModal(null)}
      />
    )
  const compare =
    !!task.plan.candidate || !!task.suggested_rules?.length || task.summary?.candidate_accuracy != null
  return (
    <>
      <div className={s.heading}>
        {back}
        <div className={s.buttons}>
          <button type="button" aria-label="刷新任务详情" onClick={state.reload}>
            <RefreshCw />
          </button>
          <button type="button" onClick={() => setModal('subscribe')}>
            管理订阅
          </button>
          {task.status === 'completed' && (
            <a className="btn" href={ctx.link + '/tree/' + encodeURIComponent(task.id)}>
              <GitBranch />
              树状对比
            </a>
          )}
          {task.status === 'completed' && task.actor === ctx.user.id && (
            <button type="button" onClick={() => setModal('share')}>
              <Share2 />
              分享看板
            </button>
          )}
          <button type="button" onClick={() => setModal('reuse')}>
            <Settings2 />
            复用配置
          </button>
          <RunAction ctx={ctx} task={task} channels={data.channels} reload={state.reload} />
        </div>
      </div>
      {state.error && <Warning>{state.error}</Warning>}
      <TaskOverview ctx={ctx} task={task} channels={data.channels} reload={state.reload} />
      <section className={'panel ' + s.stack}>
        <div className={s.heading}>
          <h2>
            <Headphones />
            逐通结果 <small>{data.total} 通</small>
          </h2>
          <div className={s.filter}>
            <ListFilter />
            <select
              aria-label="筛选逐通结果"
              value={scope}
              onChange={(e) => {
                setScope(e.target.value as ResultScope)
                setOffset(0)
              }}
            >
              {Object.entries(filters)
                .filter(
                  ([k]) => k === 'all' || task.plan.checks.includes(k === 'risk' ? 'timing' : 'intent'),
                )
                .map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
            </select>
          </div>
        </div>
        {state.changing ? (
          <Pending reload={state.reload} />
        ) : data.items.length ? (
          <div className={s.rows}>
            {data.items.map((row) => (
              <CallResult key={row.id} row={row} plan={task.plan} compare={compare} ctx={ctx} />
            ))}
          </div>
        ) : (
          <div className={s.blank}>
            {scope !== 'all'
              ? '没有符合此条件的通话。'
              : active(task)
                ? '已完成批次的结果会自动显示在这里。'
                : '本次任务没有可展示的逐通结果。'}
          </div>
        )}
        <Pagination offset={offset} size={resultPageSize} total={data.total} change={setOffset} />
      </section>
      <Deliveries ctx={ctx} data={data} reload={state.reload} scope={scope} offset={offset} />
      {modal === 'subscribe' && (
        <Subscriptions ctx={ctx} data={data} reload={state.reload} close={() => setModal(null)} />
      )}
      {modal === 'share' && (
        <Share ctx={ctx} task={task} close={() => setModal(null)} reload={state.reload} />
      )}
    </>
  )
}

function TaskBoard({ ctx }: { ctx: Props }) {
  const [offset, setOffset] = useState(0)
  const [status, setStatus] = useState('')
  const [mode, setMode] = useState<'new' | 'subscribe' | null>(null)
  const endpoint =
    path(ctx) + '?offset=' + offset + '&limit=' + listPageSize + (status ? '&status=' + status : '')
  const state = useMonitor(ctx.api, endpoint, watchList)
  const data = state.data
  if (!data)
    return (
      <section className="panel">
        <Pending {...state} />
      </section>
    )
  if (mode === 'new')
    return (
      <Composer
        ctx={ctx}
        reload={state.reload}
        readError={state.error}
        subscriptions={data.subscriptions}
        channels={data.channels}
        close={() => setMode(null)}
      />
    )
  return (
    <>
      <section className={'panel ' + s.stack}>
        <div className={s.heading}>
          <div className={s.title}>
            <h2>
              <FlaskConical />
              沙盒回放
            </h2>
            <span className="badge gray">{ctx.board.report.total} 通项目样本</span>
          </div>
          <div className={s.buttons}>
            <a className="btn" href={ctx.link + '/tree'}>
              <GitBranch />
              树状对比
            </a>
            <button type="button" onClick={() => setMode('subscribe')}>
              <Mail />
              管理订阅
            </button>
            <button type="button" className="primary" onClick={() => setMode('new')}>
              <Plus />
              新建回放任务
            </button>
          </div>
        </div>
        <small>
          在隔离环境复核通话时间和意图判断，比较候选规则。合同主目标为{ctx.board.report.north_star.label}{' '}
          {target(ctx.board.report.north_star)}。
        </small>
        <div className={s.heading}>
          <div className={s.buttons}>
            <div className={s.filter}>
              <ListFilter />
              <select
                value={status}
                aria-label="任务状态"
                onChange={(e) => {
                  setStatus(e.target.value)
                  setOffset(0)
                }}
              >
                <option value="">全部状态</option>
                {Object.entries(statuses).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </div>
            <small>共 {data.total} 个任务</small>
          </div>
          <button className="ghost" type="button" onClick={state.reload}>
            <RefreshCw />
            刷新任务
          </button>
        </div>
        {state.error && <Warning>{state.error}</Warning>}
        {state.changing ? (
          <Pending reload={state.reload} />
        ) : data.items.length ? (
          <div className={s.table}>
            <table aria-label="回放任务列表">
              <thead>
                <tr>
                  <th>任务 / 创建时间</th>
                  <th>样本与评测项</th>
                  <th>执行进度</th>
                  <th>评测判定</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((task) => (
                  <tr key={task.id}>
                    <td>
                      <a href={route(ctx, task.id)}>{task.name}</a>
                      <small>
                        {time(task.created_at)} · {origins[task.source]}
                      </small>
                    </td>
                    <td>
                      <b>
                        {scopes[task.plan.scope]}
                        {task.plan.intent ? ' · ' + task.plan.intent : ''}
                      </b>
                      <small>{task.plan.checks.map((k) => checks[k]).join(' → ')}</small>
                    </td>
                    <td>
                      <StatusBadge task={task} />
                      <Progress task={task} />
                    </td>
                    <td>
                      <Verdict value={task.verdict} />
                      {task.stale && <small>快照已有更新</small>}
                    </td>
                    <td>
                      <div className={s.buttons}>
                        <a href={route(ctx, task.id)}>查看详情</a>
                        <RunAction ctx={ctx} task={task} channels={data.channels} reload={state.reload} />
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className={s.blank}>
            <FlaskConical />
            <b>{status ? '没有符合条件的任务' : '尚未运行沙盒回放'}</b>
            {status ? (
              <button
                type="button"
                onClick={() => {
                  setStatus('')
                  setOffset(0)
                }}
              >
                清除筛选
              </button>
            ) : ctx.board.report.total ? (
              <p>选择本版合同中的通话，设定评测顺序和通过门槛，即可创建首个回放任务。</p>
            ) : (
              <p>
                项目暂无通话，可先
                <a href={ctx.link + '/import'}>
                  导入通话
                  <ArrowRight />
                </a>
                。
              </p>
            )}
          </div>
        )}
        <Pagination offset={offset} size={listPageSize} total={data.total} change={setOffset} />
      </section>
      {mode === 'subscribe' && (
        <Subscriptions ctx={ctx} data={data} reload={state.reload} close={() => setMode(null)} />
      )}
      <Schedules {...ctx} />
    </>
  )
}

export default function Replay(props: Props) {
  return (
    <div className={s.root}>
      {props.id ? (
        <TaskView key={props.path + '/' + props.id} ctx={props} />
      ) : (
        <TaskBoard key={props.path} ctx={props} />
      )}
    </div>
  )
}
