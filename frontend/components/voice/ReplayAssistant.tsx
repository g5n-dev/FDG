'use client'

import {
  ArrowUpRight,
  Bot,
  Check,
  ChevronRight,
  CircleAlert,
  ClipboardList,
  Copy,
  FileText,
  FlaskConical,
  KeyRound,
  LockKeyhole,
  MessageSquareText,
  RefreshCw,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Square,
  Trash2,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { describe } from '../../lib/api'
import type { Api } from '../../lib/types'
import { Pending, time, useResource } from '../evidence/shared'
import type { Context } from './model'
import s from './ReplayAssistant.module.css'

const status = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
}
const scopes = { all: '全部通话', risk: '时间异常', labeled: '已标注', unlabeled: '待标注' }
const checkNames = { intent: '意图评测', timing: '时间质检' }
const commands = [
  [ClipboardList, '查看评测结果'],
  [FlaskConical, '自动评测'],
  [SlidersHorizontal, '自动优化'],
  [FileText, '生成报告'],
  [Square, '停止任务'],
] as const

type Template = { id: string; name: string; status: keyof typeof status; created_at: string }
type Grant = {
  id: string
  name: string
  template_id: string
  tools: string[]
  expires: string
  revoked: boolean
}
type Key = { id: string; key: string; expires: string }
type Catalog = { templates: Template[]; grants: Grant[]; tools: { id: string; label: string }[] }
type Plan = {
  name?: string
  checks?: (keyof typeof checkNames)[]
  scope?: keyof typeof scopes
  intent?: string
  min_accuracy?: number
  max_risk_rate?: number
  min_labeled?: number
  batch_size?: number
  auto_optimize?: boolean
  auto_report?: boolean
  candidate?: unknown[] | null
}
type Reply = {
  action: string
  answer: string
  requires_confirmation: boolean
  plan: Plan | null
  task_id: string | null
}
type Command = { text: string; template_id: string; operation: string }
type Exchange = { command: Command; reply: Reply; template: string }

const endpoint = (ctx: Context) => ctx.path + '/replays/assistant'
const route = (ctx: Context, id: string) => ctx.link + '/replay/' + encodeURIComponent(id)
const option = (task: Template) => task.name + ' · ' + status[task.status] + ' · ' + time(task.created_at)

function usePost(api: Api) {
  const active = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => () => active.current?.abort(), [])
  async function post<T>(url: string, body: object) {
    if (active.current) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setError('')
    try {
      const result = await api<T>(url, { method: 'POST', body, signal: controller.signal })
      if (!controller.signal.aborted) return result
    } catch (e) {
      if (!controller.signal.aborted) setError(describe(e))
    } finally {
      active.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return { post, busy, error, clear: () => setError('') }
}

function PlanSummary({ plan }: { plan: Plan }) {
  const facts: [string, string][] = []
  if (plan.name) facts.push(['任务', plan.name])
  if (plan.scope) facts.push(['样本范围', scopes[plan.scope] + (plan.intent ? ' · ' + plan.intent : '')])
  if (plan.checks?.length) facts.push(['执行顺序', plan.checks.map((key) => checkNames[key]).join(' → ')])
  if (plan.checks?.includes('intent')) {
    if (plan.min_accuracy != null) facts.push(['意图准确率', '≥ ' + plan.min_accuracy + '%'])
    if (plan.min_labeled != null) facts.push(['最少标注', plan.min_labeled + ' 轮'])
    facts.push([
      '候选规则',
      plan.auto_optimize ? '自动搜索并对照' : plan.candidate?.length ? '沿用模板候选' : '不对照',
    ])
  }
  if (plan.checks?.includes('timing') && plan.max_risk_rate != null)
    facts.push(['时间异常率', '≤ ' + plan.max_risk_rate + '%'])
  if (plan.batch_size) facts.push(['每批通话', plan.batch_size + ' 通'])
  if (plan.auto_report != null) facts.push(['自动报告', plan.auto_report ? '生成' : '不生成'])
  if (!facts.length) return null
  return (
    <dl className={s.facts} aria-label="执行配置">
      {facts.map(([title, value]) => (
        <div key={title}>
          <dt>{title}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function Chat({ ctx }: { ctx: Context }) {
  const read = useResource<Catalog>(ctx.api, endpoint(ctx))
  const write = usePost(ctx.api)
  const [text, setText] = useState('')
  const [template, setTemplate] = useState('')
  const [exchange, setExchange] = useState<Exchange>()
  const [history, setHistory] = useState<Exchange[]>([])
  const [cancelled, setCancelled] = useState(false)
  const output = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (exchange) output.current?.scrollIntoView({ block: 'nearest' })
  }, [exchange])
  const pending = exchange?.reply.requires_confirmation
  const tasks = read.data?.templates ?? []
  const selected = tasks.find((item) => item.id === template)
  const missing = !!template && !!read.data && !selected

  function invalidate() {
    if (pending) setExchange(undefined)
    setCancelled(false)
    write.clear()
  }
  async function preview(value: string) {
    if (!value.trim() || write.busy || missing || !read.data) return
    const command = { text: value.trim(), template_id: template, operation: crypto.randomUUID() }
    setCancelled(false)
    if (exchange && !pending) setHistory((old) => [exchange, ...old].slice(0, 4))
    setExchange(undefined)
    setText(command.text)
    const reply = await write.post<Reply>(endpoint(ctx), { ...command, execute: false })
    if (reply) setExchange({ reply, command, template: selected?.name || '' })
  }
  async function execute() {
    if (!exchange || !pending || write.busy || missing || !read.data) return
    // A retry after an uncertain network result keeps the exact confirmed operation.
    const reply = await write.post<Reply>(endpoint(ctx), { ...exchange.command, execute: true })
    if (!reply) return
    setExchange({ ...exchange, reply })
    if (!reply.requires_confirmation) {
      setText('')
      read.reload()
    }
  }
  function choose(id: string) {
    invalidate()
    setTemplate(id)
  }

  return (
    <div className={s.columns}>
      <section className={'panel ' + s.stack}>
        <div className={s.between}>
          <h2>
            <MessageSquareText />
            指令对话
          </h2>
          <small>执行前可核对配置</small>
        </div>
        <label className={s.field}>
          任务模板
          <select
            aria-label="任务模板"
            value={template}
            disabled={write.busy || !read.data}
            onChange={(e) => choose(e.target.value)}
          >
            <option value="">不使用模板</option>
            {missing && <option value={template}>原任务已不可用，请重新选择</option>}
            {tasks.map((t) => (
              <option key={t.id} value={t.id}>
                {option(t)}
              </option>
            ))}
          </select>
        </label>
        {history.length > 0 && (
          <details className={s.history}>
            <summary>本页最近对话 · {history.length}</summary>
            {history.map(({ command, reply }) => (
              <div key={command.operation}>
                <b>{command.text}</b>
                <p>{reply.answer}</p>
              </div>
            ))}
          </details>
        )}
        <div className={s.conversation} aria-live="polite" ref={output}>
          {exchange ? (
            <>
              <div className={s.prompt}>{exchange.command.text}</div>
              <div className={s.reply}>
                <div className={s.row}>
                  <Bot />
                  <strong>{pending ? '执行预览' : '助手回复'}</strong>
                </div>
                {exchange.template && <small>所选任务 · {exchange.template}</small>}
                <p>{exchange.reply.answer}</p>
                {exchange.reply.plan && <PlanSummary plan={exchange.reply.plan} />}
                {exchange.reply.task_id && (
                  <a href={route(ctx, exchange.reply.task_id)}>
                    查看任务详情
                    <ArrowUpRight />
                  </a>
                )}
                {pending && (
                  <div className={s.row}>
                    <button
                      type="button"
                      className="primary"
                      disabled={write.busy || missing || !read.data}
                      onClick={execute}
                    >
                      <Check />
                      {write.busy ? '正在执行…' : '确认执行'}
                    </button>
                    <button
                      type="button"
                      disabled={write.busy}
                      onClick={() => {
                        setExchange(undefined)
                        setCancelled(true)
                        write.clear()
                      }}
                    >
                      取消执行
                    </button>
                  </div>
                )}
              </div>
            </>
          ) : (
            <div className={s.reply}>
              <div className={s.row}>
                <Bot />
                <strong>
                  {write.busy
                    ? '正在解析指令…'
                    : cancelled
                      ? '已取消，本次指令未执行。'
                      : '可以查询结果，也可以安排新一轮评测。'}
                </strong>
              </div>
              {!write.busy && (
                <p>选择例句或输入指令。默认查看最近一次评测，生成报告和停止任务前请先选定任务。</p>
              )}
            </div>
          )}
        </div>
        {write.error && (
          <div className={s.error} role="alert">
            <CircleAlert />
            {write.error}
          </div>
        )}
        <div className={s.quick} role="group" aria-label="快捷指令">
          {commands.map(([Icon, value]) => (
            <button
              type="button"
              key={value}
              disabled={write.busy || !read.data || missing}
              onClick={() => preview(value)}
            >
              <Icon />
              {value}
            </button>
          ))}
        </div>
        <form
          className={s.composer}
          onSubmit={(e) => {
            e.preventDefault()
            void preview(text)
          }}
        >
          <textarea
            aria-label="给助手的指令"
            rows={2}
            maxLength={300}
            disabled={write.busy}
            value={text}
            placeholder="例如，自动评测并生成报告"
            autoComplete="off"
            onChange={(e) => {
              invalidate()
              setText(e.target.value)
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing && !e.shiftKey) {
                e.preventDefault()
                if (!pending) void preview(text)
              }
            }}
          />
          <div className={s.between}>
            <small>Shift + Enter 换行</small>
            <button
              className="primary"
              disabled={!text.trim() || write.busy || pending || !read.data || missing}
            >
              <Send />
              发送指令
            </button>
          </div>
        </form>
      </section>
      <aside className={'panel ' + s.stack}>
        <div className={s.between}>
          <h2>
            <ClipboardList />
            我的任务
          </h2>
          <button
            type="button"
            aria-label="刷新任务"
            title="刷新任务"
            disabled={write.busy}
            onClick={() => {
              invalidate()
              read.reload()
            }}
          >
            <RefreshCw />
          </button>
        </div>
        <small>仅列出当前合同版本中由你发起的任务。复用配置会保留原任务设置。</small>
        {!read.data ? (
          <Pending {...read} />
        ) : !tasks.length ? (
          <p>暂无任务，可先试试「自动评测」。</p>
        ) : (
          <div className={s.recent}>
            {tasks.slice(0, 5).map((t) => (
              <button
                key={t.id}
                type="button"
                aria-pressed={selected?.id === t.id}
                disabled={write.busy}
                onClick={() => choose(t.id)}
              >
                <span>
                  <strong>{t.name}</strong>
                  <small>
                    {status[t.status]} · {time(t.created_at)}
                  </small>
                </span>
                {selected?.id === t.id ? <Check /> : <ChevronRight />}
              </button>
            ))}
          </div>
        )}
        <a href={ctx.link + '/replay'}>
          全部回放任务
          <ArrowUpRight />
        </a>
      </aside>
    </div>
  )
}

function Access({ ctx }: { ctx: Context }) {
  const read = useResource<Catalog>(ctx.api, endpoint(ctx))
  const write = usePost(ctx.api)
  const [name, setName] = useState('')
  const [template, setTemplate] = useState('')
  const [tools, setTools] = useState<string[]>([])
  const [hours, setHours] = useState('1')
  const [secret, setSecret] = useState<Key>()
  const keyBox = useRef<HTMLElement>(null)
  useEffect(() => {
    if (secret) keyBox.current?.scrollIntoView({ block: 'nearest' })
  }, [secret])
  const [revoke, setRevoke] = useState('')
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30000)
    function forget() {
      setSecret(undefined)
    }
    window.addEventListener('pagehide', forget)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('pagehide', forget)
    }
  }, [])
  const usable = (read.data?.templates ?? []).filter((t) =>
    ['completed', 'cancelled', 'failed'].includes(t.status),
  )
  const permissions = read.data?.tools ?? []
  const valid =
    name.trim().length >= 2 &&
    usable.some((t) => t.id === template) &&
    tools.length > 0 &&
    tools.every((id) => permissions.some((t) => t.id === id)) &&
    Number.isInteger(+hours) &&
    +hours >= 1 &&
    +hours <= 168

  async function create() {
    if (!valid || write.busy || secret) return
    const key = await write.post<Key>(endpoint(ctx) + '/grants', {
      name: name.trim(),
      template_id: template,
      tools,
      hours: +hours,
    })
    if (key) {
      setSecret(key)
      setName('')
      setTemplate('')
      setTools([])
      setHours('1')
      setRevoke('')
      read.reload()
    }
  }
  async function disable(id: string) {
    if (id !== revoke || write.busy) return
    const result = await write.post<object>(
      endpoint(ctx) + '/grants/' + encodeURIComponent(id) + '/revoke',
      {},
    )
    if (result) {
      if (secret?.id === id) setSecret(undefined)
      setRevoke('')
      read.reload()
    }
  }
  async function copy(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value)
      ctx.toast(label + '已复制', 'success')
    } catch {
      ctx.toast('浏览器无法复制，请选中内容后手动复制。', 'error')
    }
  }
  return (
    <div className={s.stack}>
      {secret && (
        <section className={s.secret} aria-label="新授权密钥" ref={keyBox}>
          <div className={s.between}>
            <h2>
              <KeyRound />
              密钥仅显示一次
            </h2>
            <small>到期时间 {time(secret.expires)}</small>
          </div>
          <p>请立即保存到安全位置。切换页面或清除后无法再次查看。清除显示不会撤销授权。</p>
          <code aria-label="一次性密钥" dir="ltr">
            {secret.key}
          </code>
          <div className={s.row}>
            <button type="button" className="primary" onClick={() => copy(secret.key, '密钥')}>
              <Copy />
              复制密钥
            </button>
            <button type="button" onClick={() => setSecret(undefined)}>
              <X />
              清除密钥
            </button>
          </div>
        </section>
      )}
      {write.error && (
        <div className={s.error} role="alert">
          <CircleAlert />
          {write.error}
        </div>
      )}
      {!read.data ? (
        <Pending {...read} />
      ) : (
        <>
          <div className={s.columns}>
            <form
              className={'panel ' + s.stack}
              onSubmit={(e) => {
                e.preventDefault()
                void create()
              }}
            >
              <h2>
                <ShieldCheck />
                授权外部助手
              </h2>
              <small>只允许使用一个已结束任务的配置。按需勾选可调用的工具，默认不授予任何权限。</small>
              {!usable.length ? (
                <div className={s.reply}>
                  <p>暂无可授权的任务。请先完成一次回放，或等待正在运行的任务结束。</p>
                  <a href={ctx.link + '/replay'}>
                    查看回放任务
                    <ArrowUpRight />
                  </a>
                </div>
              ) : (
                <fieldset className={s.stack} disabled={write.busy || !!secret}>
                  <label className={s.field}>
                    授权名称
                    <input
                      aria-label="授权名称"
                      autoComplete="off"
                      value={name}
                      required
                      minLength={2}
                      maxLength={60}
                      placeholder="例如，质检日报助手"
                      onChange={(e) => setName(e.target.value)}
                    />
                  </label>
                  <label className={s.field}>
                    授权模板
                    <select
                      aria-label="授权模板"
                      required
                      value={template}
                      onChange={(e) => setTemplate(e.target.value)}
                    >
                      <option value="">请选择已结束的任务</option>
                      {usable.map((t) => (
                        <option key={t.id} value={t.id}>
                          {option(t)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <fieldset className={s.permissions}>
                    <legend>允许的工具</legend>
                    {permissions.map((tool) => (
                      <label key={tool.id}>
                        <input
                          type="checkbox"
                          checked={tools.includes(tool.id)}
                          onChange={(e) =>
                            setTools(
                              e.target.checked ? [...tools, tool.id] : tools.filter((id) => id !== tool.id),
                            )
                          }
                        />
                        {tool.label}
                      </label>
                    ))}
                    {!permissions.length && <small>当前没有可授权的工具。</small>}
                  </fieldset>
                  <label className={s.field}>
                    有效期（小时）
                    <input
                      aria-label="有效期（小时）"
                      type="number"
                      min={1}
                      max={168}
                      step={1}
                      required
                      value={hours}
                      onChange={(e) => setHours(e.target.value)}
                    />
                    <small>可设置 1 至 168 小时，随时可撤销。</small>
                  </label>
                  <div className={s.between}>
                    <small>已选 {tools.length} 项工具</small>
                    <button className="primary" disabled={!valid || !!secret || write.busy}>
                      <KeyRound />
                      创建授权
                    </button>
                  </div>
                </fieldset>
              )}
            </form>
            <aside className={'panel ' + s.stack}>
              <h2>
                <LockKeyhole />
                接入地址
              </h2>
              <small>
                请在受信任的客户端使用 Authorization 请求头，认证方式选择 Bearer。不要将密钥拼入地址。
              </small>
              {(['mcp', 'a2a'] as const).map((kind) => {
                const url = location.origin + '/api/agent/replay/' + kind
                return (
                  <div key={kind} className={s.endpoint}>
                    <div className={s.between}>
                      <strong>{kind.toUpperCase()}</strong>
                      <button
                        type="button"
                        aria-label={'复制 ' + kind.toUpperCase() + ' 地址'}
                        onClick={() => copy(url, '接入地址')}
                      >
                        <Copy />
                        复制地址
                      </button>
                    </div>
                    <code dir="ltr">{url}</code>
                  </div>
                )
              })}
            </aside>
          </div>
          <section className={'panel ' + s.stack}>
            <div className={s.between}>
              <h2>
                <KeyRound />
                我的授权
              </h2>
              <button
                type="button"
                aria-label="刷新授权"
                disabled={write.busy}
                onClick={() => {
                  setRevoke('')
                  read.reload()
                }}
              >
                <RefreshCw />
                刷新
              </button>
            </div>
            {!read.data.grants.length && <small>尚未创建授权。</small>}
            {read.data.grants.map((grant) => {
              const expired = new Date(grant.expires).getTime() <= now
              const target = read.data?.templates.find((t) => t.id === grant.template_id)
              return (
                <div key={grant.id} className={s.grant}>
                  <div>
                    <div className={s.row}>
                      <strong>{grant.name}</strong>
                      <span className={'badge ' + (grant.revoked || expired ? 'gray' : 'good')}>
                        {grant.revoked ? '已撤销' : expired ? '已过期' : '生效中'}
                      </span>
                    </div>
                    <p>
                      {target ? target.name : '模板不可用'} ·{' '}
                      {grant.tools
                        .map((id) => permissions.find((t) => t.id === id)?.label ?? id)
                        .join('、')}
                    </p>
                    <small>到期时间 {time(grant.expires)}</small>
                    <div className={s.templateId}>
                      <small>模板 ID</small>
                      <code>{grant.template_id}</code>
                      <button
                        type="button"
                        aria-label="复制模板 ID"
                        onClick={() => copy(grant.template_id, '模板 ID')}
                      >
                        <Copy />
                      </button>
                    </div>
                  </div>
                  {!grant.revoked &&
                    !expired &&
                    (revoke === grant.id ? (
                      <div className={s.row}>
                        <button
                          type="button"
                          className={s.danger}
                          disabled={write.busy}
                          onClick={() => disable(grant.id)}
                        >
                          确认撤销
                        </button>
                        <button type="button" disabled={write.busy} onClick={() => setRevoke('')}>
                          取消
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        disabled={write.busy}
                        onClick={() => {
                          setRevoke(grant.id)
                          write.clear()
                        }}
                      >
                        <Trash2 />
                        撤销授权
                      </button>
                    ))}
                </div>
              )
            })}
          </section>
        </>
      )}
    </div>
  )
}

function Workspace({ ctx }: { ctx: Context }) {
  const [access, setAccess] = useState(false)
  return (
    <div className={s.root}>
      <header className={s.between}>
        <div className={s.row}>
          <span className={s.icon}>
            <Bot />
          </span>
          <div>
            <h2>智能小助手</h2>
            <small>仅在本机解析指令，不连接外部模型，不外发数据或发布规则。</small>
          </div>
        </div>
        <div className={s.switcher} role="group" aria-label="助手功能">
          <button type="button" aria-pressed={!access} onClick={() => setAccess(false)}>
            <MessageSquareText />
            指令对话
          </button>
          <button type="button" aria-pressed={access} onClick={() => setAccess(true)}>
            <KeyRound />
            接入授权
          </button>
        </div>
      </header>
      {access ? <Access ctx={ctx} /> : <Chat ctx={ctx} />}
    </div>
  )
}

export default function ReplayAssistant(props: Context) {
  return <Workspace key={props.view + ':' + props.path} ctx={props} />
}
