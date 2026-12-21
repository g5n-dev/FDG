'use client'

import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import {
  ArrowRight,
  Building2,
  Cable,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  Copy,
  KeyRound,
  LogOut,
  Plus,
  Search,
  ShieldCheck,
  UserPlus,
  X,
} from 'lucide-react'
import { describe } from '../lib/api'
import { targetBinding } from '../../web/target-binding.js'
import { changeMember, memberNotice, readMembers } from '../../web/member-change.js'
import { announceChange, readAuditPage, needsRecheck } from '../../web/session-sync.js'
import type { ApiOptions, Role, Session, WorkspaceProps as Props } from '../lib/types'
import { Empty, Pending, scopeName, useResource, type Access } from './evidence/shared'
import s from './Administration.module.css'

type Member = { id: string; name: string; username: string; role: Role; version: string }
type Target = { id: string; name: string; kind: 'service' | 'business' | 'result'; mode: Access }
type WorkspaceData = {
  can_bind_result: boolean
  targets: Target[]
  members: Member[]
  roles: Record<Role, string>
}
type Event = {
  id: number
  case_id?: string
  actor: string
  role: string
  action: string
  resource: string
  created_at: string
}
type AuditPage = { items: Event[]; through: string; next_before: string | null }
type Editor = { kind: 'tenant' | 'target' | 'member' } | { kind: 'remove' | 'scope'; member: Member }
const targetNames = { service: '客服系统', business: '业务系统', result: '结果系统' }
const eventNames: Record<string, string> = {
  'session.login': '登录工作台',
  'session.password': '修改密码',
  'session.logout': '退出登录',
  'session.switch': '切换工作区',
  'tenant.create': '新建租户',
  'member.assign': '添加成员',
  'member.revoke': '移除成员',
  'member.fde_scope': '调整 FDE 权限范围',
  'target.create': '创建目标系统',
  'target.bind': '绑定目标系统',
  'debug.run': '运行离线对照',
  'debug.lesson': '保存租户经验',
  'debug.retire': '停用租户经验',
  'result.grant': '授予独立结果读取权限',
  'result.revoke': '撤销独立结果读取权限',
  'result.enable': '启用结果来源',
  'result.disable': '停用结果来源',
  'evaluation.run': '执行金标评测',
  'rubric.publish': '发布金标规则',
  'comparison.save': '保存对齐版本',
  'case.create': '新建问题单',
  'case.diagnosis': '开始诊断',
  'case.evidence': '登记补证',
  'case.verification': '提交验证',
  'case.closed': '关闭问题单',
  'service.link': '创建服务反馈链接',
  'service.feedback': '登记服务反馈',
  'delegate.issue': '签发委托',
  'delegate.revoke': '撤回委托',
  'agent.surface': '生成受控界面',
  'agent.confirm': '确认 AI 提议',
  'reviews.dispatch': '发起问卷',
  'reviews.claim': '领取问卷',
  'reviews.submit': '提交答卷',
  'reviews.save': '保存问卷草稿',
  'reviews.decline': '申请回避',
  'reviews.remind': '提醒作答',
  'reviews.revoke': '撤回邀请',
  'reviews.reassign': '改派问卷',
  'reviews.independent': '封存初判',
  'reviews.resolve': '处理争议',
  'reviews.freeze': '冻结金标',
  'reviews.return': '退回补证',
  'reviews.accept': '收录评分',
  'snapshot.import': '导入快照',
  'plugin.register': '注册插件',
  'plugin.status': '调整插件状态',
  'tool.extract': '抽取工具',
  'tool.invoke': '调用工具',
  'model.register': '注册模型',
  'model.status': '调整模型状态',
  'model.reserve': '预留模型额度',
  'model.settle': '结算额度',
  'model.reconcile': '核对模型用量',
  'optimization.create': '冻结开发集',
  'optimization.automate': '启动自动迭代',
  'optimization.auto_step': '执行自动回放',
  'optimization.auto_gate': '执行独立验收',
  'optimization.auto_failed': '自动迭代异常',
  'optimization.stop': '停止调优',
  'optimization.replay': '沙盒回放',
  'optimization.approve': '审批实验',
  'optimization.restore': '恢复基线',
}
const date = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})

function Account({ api, session, user, signout, updateSession, recheck, toast }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const body = Object.fromEntries(new FormData(form))
    setBusy(true)
    setError('')
    setSaved(false)
    try {
      const next = await api<Session>('/api/password', { method: 'POST', body })
      updateSession(next)
      if (!form.isConnected) return
      form.reset()
      setSaved(true)
      toast('密码已更新', 'success')
    } catch (err) {
      if (needsRecheck(err)) {
        form.reset()
        announceChange()
        recheck('password')
      } else setError(describe(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>账户设置</h1>
          <p>管理登录凭据，核对当前工作区与角色。</p>
        </div>
      </header>
      <div className={s.account}>
        <form className="panel stack" onSubmit={submit} aria-busy={busy} onChange={() => setSaved(false)}>
          <h2>
            <KeyRound size={17} />
            修改登录密码
          </h2>
          <label className="field">
            当前密码
            <input
              name="current"
              type="password"
              autoComplete="current-password"
              required
              maxLength={200}
              disabled={busy}
            />
          </label>
          <label className="field">
            新密码 · 至少 12 位
            <input
              name="new"
              type="password"
              autoComplete="new-password"
              required
              minLength={12}
              maxLength={160}
              disabled={busy}
            />
          </label>
          <p className={s.note}>更新后，其他设备和浏览器上的登录会话、现有 AI 委托都会失效。</p>
          {error && (
            <p className="err" role="alert">
              {error}
            </p>
          )}
          {saved && (
            <p className={s.success} role="status">
              <CircleCheck size={16} />
              密码已更新，本次会话仍可使用。
            </p>
          )}
          <div>
            <button className="primary" disabled={busy}>
              {busy ? '保存中…' : '保存密码'}
            </button>
          </div>
        </form>
        <section className="panel stack">
          <div className={s.profile}>
            <span className={s.avatar}>{Array.from(user.name)[0]}</span>
            <div>
              <h2>{user.name}</h2>
              <small>@{user.username}</small>
            </div>
          </div>
          <dl className={s.facts}>
            <dt>当前租户</dt>
            <dd>{user.tenant_name}</dd>
            <dt>当前角色</dt>
            <dd>{session.roles[user.role]}</dd>
            <dt>接入范围</dt>
            <dd>{scopeName[user.mode]}</dd>
          </dl>
          <div>
            <button id="out" type="button" onClick={signout} disabled={busy}>
              <LogOut size={15} />
              退出登录
            </button>
          </div>
        </section>
      </div>
    </>
  )
}

function Audit({ api, session, user }: Props) {
  const [q, setQuery] = useState('')
  const [scan, setScan] = useState<{ through?: string; cursors: string[] }>({ cursors: [] })
  const { through, cursors } = scan
  const before = cursors.at(-1)
  const roles: Record<string, string> = { ...session.roles, customer: '服务对象' }
  const params = new URLSearchParams({ q, with_cursor: 'true' })
  if (before !== undefined) params.set('before', before)
  if (through !== undefined) params.set('through', through)
  const readPage = useCallback(
    <T,>(path: string, options?: ApiOptions): Promise<T> => readAuditPage(api, user, path, options?.signal),
    [api, user],
  )
  const [hidden, setHidden] = useState(() => document.hidden)
  const result = useResource<AuditPage>(readPage, hidden ? null : '/api/audit?' + params)
  const { reload } = result
  useEffect(() => {
    function resume() {
      setHidden(document.hidden)
      reload()
    }
    window.addEventListener('focus', resume)
    document.addEventListener('visibilitychange', resume)
    return () => {
      window.removeEventListener('focus', resume)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [reload])
  const rows = result.data?.items
  const next = result.data?.next_before
  function search(value: string) {
    const term = value.trim()
    const translated =
      Object.entries({ ...eventNames, ...roles }).find(([, name]) => name === term)?.[0] ?? term
    if (translated === q && !through) result.reload()
    setScan({ cursors: [] })
    setQuery(translated)
  }
  const navigate = (next: string[]) => {
    setScan({ through: result.data?.through, cursors: next })
    window.scrollTo(0, 0)
  }
  return (
    <>
      <header className="page-head audit-head">
        <div>
          <h1>操作审计</h1>
          <p>{user.tenant_name} · 最新写入在前。翻页保留本次结果，再次搜索可查看新增记录。</p>
        </div>
        <span className={s.summary}>
          <ShieldCheck size={15} />
          仅展示操作元数据
        </span>
      </header>
      <section className="panel stack audit-panel">
        <form
          role="search"
          className={s.search}
          onSubmit={(event) => {
            event.preventDefault()
            search(String(new FormData(event.currentTarget).get('q') ?? ''))
          }}
          onReset={() => search('')}
        >
          <label>
            <Search size={16} />
            <input
              name="q"
              type="search"
              maxLength={100}
              aria-label="检索审计记录"
              placeholder="动作、角色、操作人或资源编号"
            />
          </label>
          <button type="submit" className="primary">
            搜索
          </button>
          {q && <button type="reset">清除</button>}
        </form>
        <div id="auditRows" className="stack">
          {!rows ? (
            <Pending
              {...result}
              error={result.data ? '服务未返回分页信息，请更新工作台后重试。' : result.error}
            />
          ) : (
            <>
              {rows.length ? (
                <table className={s.table}>
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>操作</th>
                      <th>角色</th>
                      <th>操作人</th>
                      <th>对象</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row, index) => (
                      <tr key={`${index}-${row.id}`}>
                        <td data-label="时间">
                          <time dateTime={row.created_at}>{date.format(new Date(row.created_at))}</time>
                        </td>
                        <td data-label="操作">
                          <b>{eventNames[row.action] || row.action}</b>
                          {eventNames[row.action] && <small>{row.action}</small>}
                        </td>
                        <td data-label="角色">{roles[row.role] || row.role}</td>
                        <td data-label="操作人">{row.actor}</td>
                        <td data-label="对象">
                          {row.case_id ? (
                            <a href={'#cases/' + encodeURIComponent(row.case_id)} title="查看当前问题单">
                              <code>{row.resource}</code>
                            </a>
                          ) : (
                            <code>{row.resource}</code>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <Empty title={before ? '已到最后一页' : q ? '没有匹配的审计记录' : '暂无操作记录'} />
              )}
              <div className="spread">
                <small>
                  第 {cursors.length + 1} 页 · 本页 {rows.length} 条记录
                </small>
                <div className="row">
                  <button
                    id="prev"
                    disabled={!cursors.length}
                    onClick={() => navigate(cursors.slice(0, -1))}
                  >
                    <ChevronLeft size={14} />
                    上一页
                  </button>
                  <button id="next" disabled={!next} onClick={() => next && navigate([...cursors, next])}>
                    下一页
                    <ChevronRight size={14} />
                  </button>
                </div>
              </div>
            </>
          )}
        </div>
      </section>
    </>
  )
}

function Dialog({
  title,
  children,
  close,
  busy,
}: {
  title: string
  children: ReactNode
  close: () => void
  busy: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return (
    <dialog
      id="promptBox"
      className={s.dialog}
      ref={ref}
      aria-labelledby="admin-dialog-title"
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) close()
      }}
    >
      <div className="spread">
        <h2 id="admin-dialog-title">{title}</h2>
        <button className="ghost" aria-label="关闭窗口" type="button" disabled={busy} onClick={close}>
          <X size={18} />
        </button>
      </div>
      {children}
    </dialog>
  )
}

function Credentials({ password, close }: { password: string; close: () => void }) {
  const [hint, setHint] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(password)
      setHint('初始密码已复制，请通过安全渠道交付。')
    } catch {
      setHint('请选中上方的初始密码手动复制。')
    }
  }
  return (
    <Dialog title="账号已创建" busy={false} close={close}>
      <div className="stack">
        <p>初始密码仅显示一次。请妥善保存并通过安全渠道交给成员。</p>
        <pre>{password}</pre>
        {hint && (
          <p role="status" className="muted">
            {hint}
          </p>
        )}
        <div className={s.actions}>
          <button onClick={copy}>
            <Copy size={14} />
            复制初始密码
          </button>
          <button className="primary" onClick={close}>
            关闭
          </button>
        </div>
      </div>
    </Dialog>
  )
}

const commands = {
  scope: ['调整 FDE 权限范围', '确认调整'],
  tenant: ['新建租户', '创建并进入'],
  target: ['绑定目标系统', '确认绑定'],
  member: ['添加成员', '添加'],
  remove: ['移除当前租户成员', '确认移除'],
} as const

function WorkspaceEdit({
  api,
  go,
  user,
  session,
  toast,
  switchTenant,
  editor,
  canBindResult,
  close,
}: Props & {
  canBindResult: boolean
  editor: Editor
  close: (changed: boolean, latest?: WorkspaceData) => void
}) {
  const [existing, setExisting] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [secret, setSecret] = useState('')
  const [title, action] = commands[editor.kind]
  const [checking, setChecking] = useState(false)
  const [binding] = useState(() => (editor.kind === 'target' ? targetBinding(user) : null))

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const data = new FormData(form)
    const field = (name: string) => String(data.get(name) ?? '').trim()
    setError('')
    setBusy(true)
    try {
      switch (editor.kind) {
        case 'tenant': {
          const body = { name: field('name'), mode: field('mode'), industry: field('industry') }
          const result = await api<{ id: string }>('/api/tenants', { method: 'POST', body })
          if (form.isConnected) await switchTenant(result.id)
          break
        }
        case 'target': {
          const body = { name: field('name'), kind: field('kind') }
          if (!binding) return
          const { receipt, message, review } = await binding.submit(api, body)
          if (review) {
            close(false)
            go('connections/tools')
            return
          }
          if (!receipt) {
            setError(message ?? '请先核对绑定结果。')
            return
          }
          if (form.isConnected) toast('已核对本地文件来源 · ' + receipt.id, 'success')
          break
        }
        case 'member': {
          const username = field('username')
          if (!/^[A-Za-z][A-Za-z0-9_.-]{1,49}$/.test(username)) {
            throw Error('登录名以英文字母开头，限 2–50 位，可含数字、点、下划线和短横线。')
          }
          const body = {
            username,
            existing,
            role: field('role'),
            ...(!existing && { name: field('name') }),
          }
          const result = await api<{ initial_password: string | null }>('/api/members', {
            method: 'POST',
            body,
          })
          if (!form.isConnected) return
          if (result.initial_password) {
            setSecret(result.initial_password)
            return
          }
          toast('成员已加入', 'success')
          break
        }
        case 'scope':
        case 'remove':
          if (checking) {
            try {
              const latest = await readMembers(api)
              if (form.isConnected) {
                close(false, latest)
                toast('已重新读取当前租户成员。')
              }
            } catch {
              setError('暂时无法核对成员，请重试。')
            }
            return
          }
          try {
            await changeMember(api, editor.member, editor.kind)
          } catch (err) {
            setChecking(true)
            setError(memberNotice(err))
            return
          }
          if (form.isConnected) {
            toast(
              editor.kind === 'scope' ? '已更新当前租户的权限范围。' : '已移除当前租户的授权。',
              'success',
            )
          }
      }
      if (form.isConnected) close(true)
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy(false)
    }
  }

  if (secret) return <Credentials password={secret} close={() => close(true)} />
  return (
    <Dialog title={title} busy={busy} close={() => close(false)}>
      <form className="stack" onSubmit={submit}>
        <fieldset disabled={busy || binding?.locked} className={s.fields}>
          {editor.kind === 'tenant' && (
            <>
              <label className="field">
                租户名称
                <input name="name" required minLength={2} maxLength={60} />
              </label>
              <label className="field">
                业务与行业模板
                <select name="industry">
                  <option value="智能客服">智能客服</option>
                  <option value="智能质检">智能质检</option>
                  <option value="通用">通用服务</option>
                  <option value="预约">预约办理</option>
                  <option value="零售">零售订单</option>
                  <option value="售后">售后工单</option>
                </select>
              </label>
              <label className="field">
                接入范围
                <select name="mode">
                  <option value="io">仅输入输出</option>
                  <option value="full">全轨迹</option>
                </select>
              </label>
              <p className={s.note}>新租户将使用独立的数据和成员列表，你将成为该租户的管理员。</p>
            </>
          )}
          {editor.kind === 'target' && (
            <>
              <label className="field">
                系统名称
                <input name="name" required maxLength={60} />
              </label>
              <label className="field">
                系统类型
                <select name="kind">
                  <option value="service">通用应用 · 仅输入输出</option>
                  {user.mode === 'full' && <option value="business">业务系统 · 含业务回执</option>}
                  {canBindResult && <option value="result">独立结果只读</option>}
                </select>
              </label>
              <p className={s.note}>绑定本地文件来源。实际数据需在「数据接入与工具」另行导入。</p>
            </>
          )}
          {editor.kind === 'member' && (
            <>
              <label className="field">
                账号来源
                <select
                  name="mode"
                  value={existing ? 'existing' : 'new'}
                  onChange={(e) => setExisting(e.target.value === 'existing')}
                >
                  <option value="new">创建新账号</option>
                  <option value="existing">授权给已有账号</option>
                </select>
              </label>
              <label className="field">
                登录名
                <input
                  name="username"
                  required
                  minLength={2}
                  maxLength={50}
                  placeholder="英文开头，可含数字和下划线"
                  autoComplete="off"
                />
              </label>
              {!existing && (
                <label className="field">
                  姓名
                  <input required name="name" maxLength={40} />
                </label>
              )}
              <label className="field">
                当前租户角色
                <select name="role" defaultValue="expert">
                  {Object.entries(session.roles).map(([id, name]) => (
                    <option value={id} key={id}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          {editor.kind === 'scope' && (
            <p>
              将 <strong>{editor.member.username}</strong> 在{user.tenant_name}的访问范围改为
              {editor.member.role === 'fde'
                ? '仅汇总。此人只可查看问卷工作量，不能查看样本、发起问卷或使用 AI 委托。'
                : '完整 FDE。此人将可读取业务样本、发起问卷及使用 AI 委托。'}
              本租户原会话和委托将立即失效，其他租户不受影响。
            </p>
          )}
          {editor.kind === 'remove' && (
            <p>
              将撤销{' '}
              <strong>
                {editor.member.name}（{editor.member.username}）
              </strong>{' '}
              在{user.tenant_name}的{session.roles[editor.member.role]}授权、会话和 AI
              委托。已提交的历史判断会保留。
            </p>
          )}
        </fieldset>
        {error && (
          <p role="alert" className="err">
            {error}
          </p>
        )}
        <div className={s.actions}>
          <button type="button" disabled={busy} onClick={() => close(false)}>
            取消
          </button>
          <button
            type="submit"
            disabled={busy}
            className={!checking && editor.kind === 'remove' ? 'danger' : 'primary'}
          >
            {checking ? (busy ? '核对中…' : '核对最新成员') : busy ? '提交中…' : binding?.label || action}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

function Workspace(props: Props) {
  const { user, api } = props
  const state = useResource<WorkspaceData>(api, '/api/workspace')
  const [editor, setEditor] = useState<Editor>()
  const admin = user.role === 'admin'
  const [checked, setChecked] = useState<WorkspaceData>()
  const data = checked ?? state.data
  if (!data)
    return (
      <section className="panel">
        <Pending {...state} />
      </section>
    )
  return (
    <>
      <header className="page-head">
        <div>
          <h1>{admin ? '租户与成员' : '租户与目标系统'}</h1>
          <p>
            {user.tenant_name}
            {user.industry && !user.tenant_name.includes(user.industry) && ' · ' + user.industry} ·{' '}
            {scopeName[user.mode]}
          </p>
        </div>
        {admin && (
          <button id="newWorkspace" className="primary" onClick={() => setEditor({ kind: 'tenant' })}>
            <Plus size={16} />
            新建租户
          </button>
        )}
      </header>
      <div className="stack">
        <section className="panel stack">
          <div className="spread">
            <h2>
              <Cable size={17} />
              目标系统
            </h2>
            <div className="row">
              <a href="#connections">
                进入数据接入 <ArrowRight size={14} />
              </a>
              {admin && (
                <button id="newTarget" onClick={() => setEditor({ kind: 'target' })}>
                  <Plus size={15} />
                  绑定目标系统
                </button>
              )}
            </div>
          </div>
          {data.targets.length ? (
            <table className={s.table}>
              <thead>
                <tr>
                  <th>名称</th>
                  <th>类型</th>
                  <th>可接入范围</th>
                  <th>标识</th>
                </tr>
              </thead>
              <tbody>
                {data.targets.map((target) => (
                  <tr key={target.id}>
                    <td data-label="名称">
                      <b>{target.name}</b>
                    </td>
                    <td data-label="类型">
                      {target.kind === 'service' && target.id !== 'service'
                        ? '通用应用'
                        : user.industry === '通用' && target.kind === 'service'
                          ? 'AI 应用'
                          : (targetNames[target.kind] ?? target.kind)}
                    </td>
                    <td data-label="可接入范围">
                      <span className={target.mode === 'full' ? 'badge good' : 'badge gray'}>
                        {target.kind === 'result'
                          ? '独立结果只读 · 授权状态见工具库'
                          : scopeName[target.mode]}
                      </span>
                    </td>
                    <td data-label="标识">
                      <code>{target.id}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty title="还没有绑定目标系统" />
          )}
        </section>
        {admin ? (
          <section className="panel stack">
            <div className="spread">
              <h2>
                <Building2 size={17} />
                成员与角色 <small>{data.members.length} 人</small>
              </h2>
              <button id="newMember" onClick={() => setEditor({ kind: 'member' })}>
                <UserPlus size={16} />
                添加成员
              </button>
            </div>
            <table className={s.table}>
              <thead>
                <tr>
                  <th>成员</th>
                  <th>账号</th>
                  <th>当前角色</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {data.members.map((member) => (
                  <tr key={member.id}>
                    <td data-label="成员">
                      <b>{member.name}</b>
                    </td>
                    <td data-label="账号">{member.username}</td>
                    <td data-label="当前角色">{data.roles[member.role]}</td>
                    <td data-label="操作">
                      {(member.role === 'fde' || member.role === 'fde_summary') && (
                        <button
                          className="ghost"
                          data-fde-scope={member.id}
                          onClick={() => setEditor({ kind: 'scope', member })}
                        >
                          {member.role === 'fde' ? '设为仅汇总' : '授予完整 FDE'}
                        </button>
                      )}
                      {member.id === user.id ? (
                        <span className="badge">本人</span>
                      ) : (
                        <button
                          className="ghost"
                          data-remove={member.id}
                          onClick={() => setEditor({ kind: 'remove', member })}
                        >
                          移除
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        ) : (
          <p className={s.note}>FDE 可使用当前租户授权的目标系统。租户、成员和职责由租户管理员维护。</p>
        )}
      </div>
      {admin && editor && (
        <WorkspaceEdit
          {...props}
          editor={editor}
          canBindResult={data.can_bind_result}
          close={(changed, latest) => {
            setEditor(undefined)
            if (latest || changed) setChecked(latest)
            if (changed) state.reload()
          }}
        />
      )}
    </>
  )
}

export default function Administration(props: Props) {
  return (
    <div className={s.root}>
      {props.view === 'account' ? (
        <Account {...props} />
      ) : props.view === 'audit' && ['auditor', 'admin', 'fde'].includes(props.user.role) ? (
        <Audit {...props} />
      ) : props.view === 'workspace' && ['admin', 'fde'].includes(props.user.role) ? (
        <Workspace {...props} />
      ) : (
        <Empty title="当前身份没有此页面的授权" />
      )}
    </div>
  )
}
