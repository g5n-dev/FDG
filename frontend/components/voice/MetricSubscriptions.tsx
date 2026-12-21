'use client'

import { Bell, Check, ChevronRight, CircleAlert, History, RefreshCw, RotateCcw, X } from 'lucide-react'
import { memo, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ApiError, describe } from '../../lib/api'
import type { Api } from '../../lib/types'
import { Pending, time } from '../evidence/shared'
import { base } from './model'
import s from './MetricSubscriptions.module.css'

const comparisons = { gt: '>', gte: '≥', lt: '<', lte: '≤' }
const operators = { gt: '大于', gte: '大于等于', lt: '小于', lte: '小于等于' }
const scopes = { call: '标注指标', contract: '合同指标' }
const channels: Record<string, string> = {
  email: '邮件',
  feishu: '飞书',
  dingtalk: '钉钉',
  wecom: '企业微信',
  webhook: 'Webhook',
}
const states: Record<string, string> = {
  recorded: '已记录',
  queued: '排队中',
  sending: '投递中',
  preview: '仅预览',
  sent: '已发送',
  failed: '投递失败',
  cancelled: '已取消',
}
type Scope = keyof typeof scopes
type Op = keyof typeof comparisons
type Condition = { threshold: number; op: Op }
type Metric = Condition & {
  key: string
  scope: Scope
  label: string
  unit: string
  value: number | null
}
type Channel = {
  id: string
  name: string
  kind: string
  mode: 'preview' | 'live' | 'local'
  confirmation_id?: string
}
const changedDestination = '接收渠道已变化或无法核对。请向管理员核实接收范围，再重新选择渠道并确认。'
type Subscription = Condition & {
  restricted?: boolean
  label?: string
  id: string
  channel_id: string
  metric: string
  scope: Scope
  last_status: string
  unconfirmed?: number
  last_uncertain?: boolean
  last_recipient_changed?: boolean
  recipient_changed?: boolean
  events: number
  created_at: string
}
type Delivery = Condition & {
  id: string
  metric: string
  channel_id: string
  value: number
  created_at: string
  status: string
  uncertain?: boolean
  recipient_changed?: boolean
  detail: string
  call_id: string
  revision: number
}
type HistoryView = { before?: string; unknownFor?: string }
type Data = {
  before?: string
  next_before?: string
  unknown_for?: string
  call_id: string
  revision: number
  metrics: Metric[]
  channels: Channel[]
  items: Subscription[]
  recent: Delivery[]
}
type Props = {
  api: Api
  projectId: string
  version: number
  callId: string
  disabled?: boolean
  revision: number
  dirty: boolean
}
type Draft = { metric: string; op: Op; threshold: string }

function channelName(c?: Channel) {
  if (!c) return '渠道已停用'
  if (c.mode === 'local') return c.name
  const kind = channels[c.kind] || c.kind
  const name = c.name.startsWith(kind) ? c.name : kind + ' · ' + c.name
  return name + ' · ' + (c.mode === 'live' ? '真实发送' : '仅预览')
}

const value = (amount: number | null, unit: string) =>
  amount == null ? '暂无可判值' : String(amount) + (unit === '%' ? '%' : ' ' + unit)
const condition = (item: Condition, unit: string) =>
  comparisons[item.op] + ' ' + value(item.threshold, unit)
const limit = (metric: Metric) =>
  metric.key === 'cer' ? 10_000_000 : metric.unit === 'ms' ? 7_200_000 : metric.unit === '%' ? 100 : 1000

function DeliveryState({ state, uncertain }: { state: string; uncertain?: boolean }) {
  if (uncertain) return <span className="badge warn">结果未知</span>
  const tone =
    state === 'sent' || state === 'recorded'
      ? 'good'
      : state === 'failed'
        ? 'bad'
        : ['queued', 'sending'].includes(state)
          ? 'warn'
          : 'gray'
  return <span className={'badge ' + tone}>{state ? (states[state] ?? '状态未知') : '未触发'}</span>
}

type ManagerProps = Props & {
  data?: Data
  readError: string
  reload: () => void
  close: () => void
  path: string
  initial?: Subscription
  browsing: boolean
  navigate: (next: HistoryView) => void
}

function Manager({
  api,
  projectId,
  version,
  callId,
  close,
  data,
  path,
  readError,
  reload,
  initial,
  browsing,
  navigate,
}: ManagerProps) {
  const root = useRef<HTMLDialogElement>(null)
  const editor = useRef<HTMLFormElement>(null)
  const events = useRef<HTMLElement>(null)
  const jump = useRef(false)
  function visit(next: HistoryView) {
    jump.current = true
    navigate(next)
  }
  useEffect(() => {
    if (data && jump.current) {
      events.current?.scrollIntoView({ block: 'start' })
      jump.current = false
    }
  }, [data])
  const active = useRef<AbortController | null>(null)
  const [scope, setScope] = useState<Scope>(initial?.scope ?? 'call')
  // undefined opens the default option. null requires an explicit choice after withdrawal.
  const [draft, setDraft] = useState<Draft | undefined | null>(
    () => initial && { metric: initial.metric, op: initial.op, threshold: String(initial.threshold) },
  )
  const [selection, setSelection] = useState(() =>
    initial?.recipient_changed ? undefined : data?.channels.find((item) => item.id === initial?.channel_id),
  )
  const [rejectedChannels, setRejectedChannels] = useState<Channel[]>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const node = root.current
    node?.showModal()
    return () => {
      active.current?.abort()
      node?.close()
    }
  }, [])

  const metrics = data?.metrics ?? []
  const options = metrics.filter((item) => item.scope === scope)
  const current = draft ? options.find((item) => item.key === draft.metric) : options[0]
  const needsMetric = draft === null
  if (data && draft && !current) {
    setDraft(null)
    setSelection(undefined)
    setNotice('')
    setError('原指标已不可用，已清除未保存的条件。请重新选择指标和通知渠道。')
  }
  const channel = selection?.id ?? ''
  const target = data?.channels.find((c) => c.id === channel)
  // A background refresh can replace a destination under the same channel id.
  // Never transfer the user's previous selection to that replacement.
  if (
    selection &&
    data &&
    (target?.mode !== selection.mode ||
      target.kind !== selection.kind ||
      target.name !== selection.name ||
      target.confirmation_id !== selection.confirmation_id)
  ) {
    setSelection(undefined)
    setError(changedDestination)
    setNotice('')
  }
  const refreshingChannels = data && data.channels === rejectedChannels
  const unconfirmed = target?.mode === 'live' && !/^[a-f0-9]{64}$/.test(target.confirmation_id ?? '')
  const existing = data?.items.find((i) => i.metric === current?.key && i.channel_id === channel)
  const op = draft?.op ?? current?.op
  const threshold = needsMetric ? '' : (draft?.threshold ?? String(current?.threshold ?? ''))
  const validThreshold =
    current &&
    threshold.trim() !== '' &&
    Number.isFinite(+threshold) &&
    +threshold >= 0 &&
    +threshold <= limit(current)
  const valid =
    validThreshold &&
    target &&
    !refreshingChannels &&
    !unconfirmed &&
    ['local', 'live', 'preview'].includes(target.mode)
  const getMetric = (key: string) => metrics.find((m) => m.key === key)
  const getChannel = (key: string) => data?.channels.find((c) => c.id === key)

  function reset() {
    setNotice('')
    setError('')
  }
  function select(metric: Metric, delivery: string, preserve = false) {
    reset()
    setScope(metric.scope)
    setSelection(getChannel(delivery))
    const sub = data?.items.find((i) => i.metric === metric.key && i.channel_id === delivery)
    const useDraft = preserve && draft?.metric === metric.key && !existing && !sub
    if (!useDraft)
      setDraft({
        metric: metric.key,
        op: sub?.op ?? metric.op,
        threshold: String(sub?.threshold ?? metric.threshold),
      })
  }
  async function submit(url: string, body: object, message: string) {
    if (active.current) return
    const request = new AbortController()
    active.current = request
    reset()
    setBusy(true)
    try {
      await api(url, { method: 'POST', body, signal: request.signal })
      if (request.signal.aborted) return
      setNotice(message)
      setSelection(undefined)
      setDraft(undefined)
      if (browsing) navigate({})
      else reload()
    } catch (e) {
      if (request.signal.aborted) return
      if (url === path && e instanceof ApiError && e.status === 403) {
        setSelection(undefined)
        setDraft(null)
        setError(describe(e))
        reload()
      } else if (url === path && target?.mode === 'live' && e instanceof ApiError && e.status === 409) {
        setSelection(undefined)
        setRejectedChannels(data?.channels)
        setError(changedDestination)
        reload()
      } else setError(describe(e))
    } finally {
      active.current = null
      if (!request.signal.aborted) setBusy(false)
    }
  }
  function save() {
    if (!valid || !current || !op || !target || busy) return
    const live = target.mode === 'live'
    if (
      live &&
      !window.confirm(
        '开启后，满足条件时会向实际接收方发送指标摘要。请确认渠道和条件。\n' +
          channelName(target) +
          '\n' +
          current.label +
          ' ' +
          comparisons[op] +
          ' ' +
          value(+threshold, current.unit) +
          '\n通知不包含通话正文或录音。',
      )
    )
      return
    void submit(
      path,
      {
        channel_id: target.id,
        metric: current.key,
        op,
        threshold: +threshold,
        ...(live ? { confirm_live: true, confirmation_id: target.confirmation_id } : {}),
      },
      current.label + (existing ? '订阅已更新。' : '订阅已添加。'),
    )
  }

  return (
    <dialog
      ref={root}
      className={s.dialog}
      aria-label="指标订阅"
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) close()
      }}
    >
      <div className={s.header}>
        <h2>
          <Bell />
          指标订阅
        </h2>
        <div className={s.row}>
          <button type="button" disabled={busy} onClick={reload} aria-label="刷新订阅">
            <RefreshCw />
            刷新
          </button>
          <button type="button" disabled={busy} onClick={close} aria-label="关闭">
            <X />
          </button>
        </div>
      </div>
      <div className={s.body}>
        <p>订阅范围为合同 v{version} 的全部可见通话。通知只包含指标摘要，不发送转写正文或录音。</p>
        {notice && (
          <div role="status" className={s.notice}>
            <Check />
            {notice}
          </div>
        )}
        {error && (
          <div role="alert" className={s.error}>
            <CircleAlert />
            {error}
          </div>
        )}
        {!data ? (
          <>
            <Pending error={readError} reload={reload} />
            {browsing && readError && (
              <button type="button" onClick={() => visit({})}>
                返回最新事件
              </button>
            )}
          </>
        ) : (
          <>
            <form
              ref={editor}
              onSubmit={(e) => {
                e.preventDefault()
                save()
              }}
            >
              <fieldset className={s.form} disabled={busy}>
                <div className={s.tabs} role="group" aria-label="指标范围">
                  {(['call', 'contract'] as Scope[]).map((key) => (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={scope === key}
                      onClick={() => {
                        if (key !== scope) {
                          setScope(key)
                          setDraft(undefined)
                          setSelection(undefined)
                          reset()
                        }
                      }}
                    >
                      {scopes[key]}
                    </button>
                  ))}
                </div>
                <small>
                  {scope === 'call'
                    ? '每次保存标注时检查这通电话的新修订，符合条件就提醒。'
                    : '仅在导入新通话后，合同指标从缺值或不满足条件变为满足条件时提醒。保存标注不会触发。'}
                </small>
                {!current ? (
                  <p>本版合同没有可订阅的指标。</p>
                ) : (
                  <>
                    <div className={s.fields}>
                      <label>
                        订阅指标
                        <select
                          aria-label="订阅指标"
                          value={needsMetric ? '' : current.key}
                          onChange={(e) => {
                            const metric = getMetric(e.target.value)
                            if (metric) select(metric, channel)
                          }}
                        >
                          {needsMetric && (
                            <option value="" disabled>
                              请重新选择指标
                            </option>
                          )}
                          {options.map((item) => (
                            <option key={item.key} value={item.key}>
                              {item.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        比较方式
                        <select
                          aria-label="比较方式"
                          disabled={needsMetric}
                          value={op}
                          onChange={(e) => {
                            reset()
                            setDraft({ metric: current.key, threshold, op: e.target.value as Op })
                          }}
                        >
                          {(Object.keys(operators) as Op[]).map((key) => (
                            <option value={key} key={key}>
                              {comparisons[key]} {operators[key]}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        触发阈值
                        <span className={s.amount}>
                          <input
                            type="number"
                            min={0}
                            max={limit(current)}
                            step="any"
                            required
                            aria-label="触发阈值"
                            disabled={needsMetric}
                            aria-invalid={!needsMetric && !validThreshold}
                            value={threshold}
                            onChange={(e) => {
                              reset()
                              setDraft({
                                metric: current.key,
                                op: op ?? current.op,
                                threshold: e.target.value,
                              })
                            }}
                          />
                          {!needsMetric && <span>{current.unit}</span>}
                        </span>
                      </label>
                    </div>
                    {!needsMetric && !validThreshold && (
                      <small className={s.warning} role="alert">
                        请输入 0 至 {limit(current)} 之间的阈值，单位为{current.unit}。
                      </small>
                    )}
                    {!needsMetric && (
                      <div className={s.row}>
                        {scope === 'contract' && (
                          <span>
                            合同当前值 <strong>{value(current.value, current.unit)}</strong>
                          </span>
                        )}
                        <span>
                          {scope === 'contract' ? '合同默认告警条件' : '默认条件'}{' '}
                          {condition(current, current.unit)}
                        </span>
                        <button
                          className={s.restore}
                          type="button"
                          disabled={
                            current.op === op && +threshold === current.threshold && threshold !== ''
                          }
                          onClick={() => {
                            reset()
                            setDraft({
                              metric: current.key,
                              op: current.op,
                              threshold: String(current.threshold),
                            })
                          }}
                        >
                          <RotateCcw />
                          恢复默认
                        </button>
                      </div>
                    )}
                    <label>
                      通知渠道
                      <select
                        aria-label="通知渠道"
                        required
                        disabled={needsMetric || refreshingChannels}
                        value={channel}
                        onChange={(e) => select(current, e.target.value, true)}
                      >
                        <option value="">请选择工作台、邮件或机器人</option>
                        {data.channels.map((c) => (
                          <option key={c.id} value={c.id}>
                            {channelName(c)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <div className={s.between}>
                      <small className={target?.mode === 'live' ? s.warning : undefined}>
                        {unconfirmed
                          ? '当前服务无法核对真实接收方，请升级服务并刷新渠道。'
                          : !data.channels.length
                            ? '暂无可用渠道，请联系管理员。'
                            : target?.mode === 'live'
                              ? '真实渠道，保存前需确认接收范围。'
                              : target?.mode === 'local'
                                ? '命中后显示在最近指标事件中，不向外部发送。'
                                : target?.mode === 'preview'
                                  ? '只生成本地预览，不向外部发送。'
                                  : '相同指标和渠道只保留一条订阅。'}
                        {existing ? ' 已载入原订阅，保存将更新条件。' : ''}
                      </small>
                      <button className="primary" disabled={!valid || busy}>
                        {busy ? '处理中…' : existing ? '更新订阅' : '添加订阅'}
                      </button>
                    </div>
                  </>
                )}
              </fieldset>
            </form>
            <section className={s.section} aria-label="我的指标订阅">
              <h3>
                我的订阅 <span>{data.items.length}</span>
              </h3>
              {!data.items.length && <small>本版合同暂无指标订阅。</small>}
              {data.items.map((sub) => {
                const metric = getMetric(sub.metric)
                const delivery = getChannel(sub.channel_id)
                return (
                  <div className={s.entry} key={sub.id}>
                    <div className={s.detail}>
                      <strong>
                        {metric?.label ?? sub.label ?? sub.metric}{' '}
                        {!sub.restricted && metric && condition(sub, metric.unit)}
                      </strong>
                      <small>
                        {scopes[sub.scope]} ·{' '}
                        {sub.recipient_changed ? '原接收方需重新确认' : channelName(delivery)}
                      </small>
                      {sub.restricted ? (
                        <small className={s.warning}>当前仅会话接入，已暂停提醒</small>
                      ) : !metric ? (
                        <small className={s.warning}>无法核对历史事件，可取消此订阅。</small>
                      ) : (
                        <div className={s.row}>
                          <small>已触发 {sub.events} 次</small>
                          {!!sub.unconfirmed && (
                            <small className={s.warning}>{sub.unconfirmed} 次结果未知</small>
                          )}
                          {!!sub.events && (
                            <small>最近一次{sub.last_recipient_changed ? '（原接收方）' : ''}</small>
                          )}
                          <DeliveryState state={sub.last_status} uncertain={sub.last_uncertain} />
                        </div>
                      )}
                    </div>
                    <div className={s.row}>
                      {!sub.restricted && metric && !!sub.unconfirmed && data.unknown_for !== sub.id && (
                        <button type="button" disabled={busy} onClick={() => visit({ unknownFor: sub.id })}>
                          查看未知结果
                        </button>
                      )}
                      {!sub.restricted && metric && delivery && (
                        <button
                          type="button"
                          disabled={busy || refreshingChannels}
                          onClick={() => {
                            select(metric, delivery.id)
                            if (sub.recipient_changed) {
                              setSelection(undefined)
                              setError(changedDestination)
                            }
                            editor.current?.scrollIntoView({ block: 'start' })
                          }}
                        >
                          修改条件
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          submit(
                            path + '/' + encodeURIComponent(sub.id) + '/delete',
                            {},
                            '已取消指标订阅。',
                          )
                        }
                      >
                        取消订阅
                      </button>
                    </div>
                  </div>
                )
              })}
            </section>
            <section ref={events} className={s.section} aria-label="最近指标事件">
              <h3>
                <History />
                {data.unknown_for ? '此订阅的未知结果' : data.before ? '更早的指标事件' : '最近指标事件'}
              </h3>
              {(browsing || data.next_before) && (
                <div className={s.row}>
                  {browsing && (
                    <button type="button" disabled={busy} onClick={() => visit({})}>
                      返回最新事件
                    </button>
                  )}
                  {data.next_before && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => visit({ before: data.next_before, unknownFor: data.unknown_for })}
                    >
                      更早事件
                    </button>
                  )}
                </div>
              )}
              {!data.recent.length && (
                <small>
                  {data.unknown_for
                    ? '此订阅暂无结果未知的事件。'
                    : data.before
                      ? '当前范围内没有更早的事件。'
                      : data.items.some((sub) => sub.restricted || !getMetric(sub.metric))
                        ? '当前范围内尚无触发记录。'
                        : '尚无触发记录。'}
                </small>
              )}
              {data.recent.map((event) => {
                const metric = getMetric(event.metric)
                const unit = metric?.unit ?? ''
                return (
                  <div key={event.id} className={s.event}>
                    <div className={s.between}>
                      <strong>
                        {metric?.label ?? event.metric} · {value(event.value, unit)}
                      </strong>
                      <DeliveryState state={event.status} uncertain={event.uncertain} />
                    </div>
                    <small>
                      触发条件 {condition(event, unit)} ·{' '}
                      {event.recipient_changed
                        ? '原接收方已变化或无法核对'
                        : channelName(getChannel(event.channel_id))}
                    </small>
                    <div className={s.row}>
                      <small>{time(event.created_at)}</small>
                      {event.call_id && (
                        <a
                          href={
                            event.call_id === callId
                              ? location.hash
                              : '#voice/' +
                                encodeURIComponent(projectId) +
                                '/' +
                                version +
                                '/annotate/' +
                                encodeURIComponent(event.call_id)
                          }
                          onClick={event.call_id === callId ? close : undefined}
                        >
                          {event.call_id === callId ? '返回本通电话标注' : '打开通话标注'}
                          <ChevronRight />
                        </a>
                      )}
                      {!!event.revision && <small>标注修订 {event.revision}</small>}
                    </div>
                    {event.detail && <small>{event.detail}</small>}
                    {event.uncertain && (
                      <>
                        <small>事件编号 {event.id}</small>
                        <small className={s.warning}>
                          请向原接收方核实，再刷新订阅。系统不会自动重发。
                        </small>
                      </>
                    )}
                  </div>
                )
              })}
            </section>
          </>
        )}
      </div>
    </dialog>
  )
}

const hit: Record<Op, (x: number, y: number) => boolean> = {
  gt: (x, y) => x > y,
  gte: (x, y) => x >= y,
  lt: (x, y) => x < y,
  lte: (x, y) => x <= y,
}

const Focus = memo(function Focus({
  data,
  dirty,
  disabled,
  choose,
}: {
  data: Data
  dirty: boolean
  disabled?: boolean
  choose: (key: string) => void
}) {
  const metrics = new Map(data.metrics.map((m) => [m.key, m]))
  const seen = new Set<string>()
  const chips = data.items.flatMap((sub) => {
    // Multiple destinations for one condition do not need duplicate readings.
    const key = [sub.metric, sub.op, sub.threshold].join('/')
    const metric = metrics.get(sub.metric)
    if (sub.restricted || !metric || seen.has(key)) return []
    seen.add(key)
    const matched = metric.value === null ? null : hit[sub.op](metric.value, sub.threshold)
    return [{ key, metric, sub, matched }]
  })
  if (!chips.length) return null
  chips.sort((a, b) => Number(b.matched) - Number(a.matched))
  return (
    <section className={s.focus} aria-label="已订阅指标">
      <div className={s.focusLabel}>
        <strong>
          <Bell size={14} />
          订阅指标
        </strong>
        <small>{dirty ? '未计入草稿' : '按保存值判断'}</small>
      </div>
      <div className={s.chips}>
        {chips.map(({ key, metric, sub, matched }) => {
          const source =
            metric.scope === 'contract'
              ? '全合同'
              : data.revision
                ? '本通 · 修订 ' + data.revision
                : '本通 · 原始转写'
          return (
            <button
              type="button"
              key={key}
              data-metric={sub.metric}
              data-result={matched === null ? 'unknown' : matched ? 'hit' : 'clear'}
              aria-haspopup="dialog"
              disabled={disabled}
              title="命中仅表示当前值满足条件，点击查看订阅与投递记录"
              onClick={() => choose(sub.id)}
            >
              <span>
                <strong>{metric.label}</strong> {value(metric.value, metric.unit)}
              </span>
              <span className={s.origin}>
                {source} · {condition(sub, metric.unit)}
              </span>
              <b>{matched === null ? '缺值' : matched ? '已命中' : '未命中'}</b>
            </button>
          )
        })}
      </div>
    </section>
  )
})

export function useMetricSubscriptions(props: Props) {
  const { api, projectId, version, callId, revision } = props
  const path = base + '/' + encodeURIComponent(projectId) + '/contracts/' + version + '/replays/metrics'
  const [view, setView] = useState<HistoryView>({})
  const { before = '', unknownFor = '' } = view
  const endpoint =
    path +
    '?call_id=' +
    encodeURIComponent(callId) +
    '&include_cer=subscribed' +
    (before ? '&before=' + encodeURIComponent(before) : '') +
    (unknownFor ? '&unknown_for=' + encodeURIComponent(unknownFor) : '')
  const [open, choose] = useState<string | null>(null)
  const [serial, refresh] = useState(0)
  const [data, setData] = useState<Data>()
  const [readError, setReadError] = useState('')
  const loaded = useRef('')
  const ticket = endpoint + '/' + revision + '/' + serial
  const visible = open !== null
  const [suspended, setSuspended] = useState(false)
  const reload = () => {
    setReadError('')
    refresh((n) => n + 1)
  }

  useEffect(() => {
    // A second operator can change the contract aggregate without changing
    // this call's revision. The compact strip needs the same check as the dialog.
    const resume = () => {
      const hidden = document.visibilityState !== 'visible'
      setSuspended(hidden)
      setData(undefined)
      setReadError('')
      if (!hidden) refresh((n) => n + 1)
    }
    window.addEventListener('online', resume)
    document.addEventListener('visibilitychange', resume)
    return () => {
      window.removeEventListener('online', resume)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [])

  useEffect(() => {
    if (suspended) return
    // Share one reading between the annotation strip and subscription dialog.
    // Neither keystrokes nor changing the selected segment invalidate a saved revision.
    if (!visible && loaded.current === ticket) return
    const controller = new AbortController()
    let timer: number | undefined
    let reads = 0
    async function read() {
      const deadline = new AbortController()
      const timeout = window.setTimeout(() => deadline.abort(), 15000)
      try {
        const signal = AbortSignal.any([controller.signal, deadline.signal])
        const catalog = await api<Data>(endpoint, { signal })
        signal.throwIfAborted()
        if (catalog.call_id !== callId || catalog.revision < revision)
          throw Error('订阅指标与当前标注版本不一致，请重试。')
        if ((catalog.before ?? '') !== before || (catalog.unknown_for ?? '') !== unknownFor)
          throw Error('无法核对所选事件范围，请返回最新事件。')
        loaded.current = ticket
        setData(catalog)
        setReadError('')
        // A freshly saved revision may be awaiting evaluation before there is
        // a matching delivery for the server to show. Only watch an open dialog.
        const pending = catalog.recent.some((item) => ['sending', 'queued'].includes(item.status))
        reads += 1
        if (visible && (pending || (catalog.items.length && reads <= 3)))
          timer = window.setTimeout(read, pending ? 1800 : reads * 1300)
      } catch (e) {
        if (!controller.signal.aborted) {
          setData(undefined)
          setReadError(deadline.signal.aborted ? '核对订阅超时，当前读数待确认。' : describe(e))
        }
      } finally {
        window.clearTimeout(timeout)
      }
    }
    void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [api, endpoint, ticket, callId, revision, visible, before, unknownFor, suspended])

  const current =
    data &&
    data.call_id === callId &&
    data.revision >= revision &&
    (data.before ?? '') === before &&
    (data.unknown_for ?? '') === unknownFor
      ? data
      : undefined
  const trigger = (
    <button
      className={s.trigger}
      type="button"
      aria-haspopup="dialog"
      disabled={props.disabled}
      onClick={() => choose('')}
    >
      <Bell size={14} />
      指标订阅
    </button>
  )
  const summary = (
    <>
      {!visible && !suspended && serial > 0 && !current && !readError && (
        <div role="status" className={s.checking}>
          <Bell size={14} />
          正在核对订阅指标…
        </div>
      )}
      {!visible && readError && (
        <div role="alert" className={s.stripError}>
          <span>{readError}</span>
          <button type="button" onClick={reload} disabled={props.disabled}>
            重新核对订阅
          </button>
        </div>
      )}
      {current && <Focus data={current} dirty={props.dirty} disabled={props.disabled} choose={choose} />}
      {visible &&
        createPortal(
          <Manager
            {...props}
            path={path}
            data={current}
            readError={readError}
            reload={reload}
            initial={current?.items.find((item) => item.id === open)}
            browsing={!!before || !!unknownFor}
            navigate={(next) => {
              setReadError('')
              setView(next)
            }}
            close={() => {
              setView({})
              choose(null)
            }}
          />,
          document.body,
        )}
    </>
  )
  return { trigger, summary }
}
