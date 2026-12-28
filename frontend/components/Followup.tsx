'use client'

import { Badge } from './ui/Feedback'
import { PageHeader } from './ui/PageHeader'
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  ChevronRight,
  CircleDashed,
  ClipboardCheck,
  Frown,
  History,
  Inbox,
  Meh,
  MessageCircle,
  Minus,
  Plus,
  Search,
  Smile,
  UserRound,
  Workflow,
  X,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { ApiError, describe } from '../lib/api'
import type { Api, Toast, User } from '../lib/types'
import { Pending, samplePath, time, useResource, type Detail } from './evidence/shared'
import { Findings } from './evidence/evaluation'
import evidenceStyles from './evidence/evidence.module.css'
import type { Run } from './evidence/shared'
import {
  manualCaseFlow,
  reportLocation,
  recordProgress,
  progressLabels,
  unavailableFeedback,
  feedbackReader,
  watchFeedbackProgress,
  rememberFeedback,
} from '../../web/case-progress.js'
import styles from './Followup.module.css'

type Props = {
  user?: User
  view: string
  hash: string
  api: Api
  toast: Toast
  go: (hash: string) => void
  refresh: () => void
}

const labels = {
  new: '待处理',
  diagnosis: '诊断中',
  evidence: '待补证',
  verification: '待验证',
  closed: '已关闭',
}
type Status = keyof typeof labels
type Move = Exclude<Status, 'new'>
const moves: Record<Status, Move[]> = {
  new: ['diagnosis', 'evidence'],
  diagnosis: ['verification', 'evidence'],
  evidence: ['diagnosis'],
  verification: ['closed', 'diagnosis'],
  closed: ['diagnosis'],
}
type Issue = {
  service_receipts?: { receipt: string; separate: boolean }[]
  delivery_requests?: { id: string; version: number; current: boolean }[]
  optimization_runs?: { id: string; issue_version: number }[]
  id: string
  sample_id: string
  title: string
  reason: string
  owner: string
  needs_handoff: boolean
  version: number
  state: Status
  updated_at: string
  verification?: {
    id: string
    revision: number
    gold_version: number
    passed: number
    total: number
    partial: boolean
    mode: 'full' | 'io'
  } | null
  history: Array<{
    version: number
    state: Status
    note: string
    at: string
    actor: string
    evaluation_id?: string
  }>
}
const pageSize = 20
const person = (name: string) => (name === 'visitor' ? '服务对象' : name)

function field(data: FormData, name: string) {
  return String(data.get(name) ?? '').trim()
}

function segment(part: string) {
  try {
    const id = decodeURIComponent(part)
    if (id !== '.' && id !== '..' && !/[\\/]/.test(id)) return id
  } catch {
    /* Malformed URL fragments must not be forwarded to the API. */
  }
  return ''
}

function NewIssue({ api, go, toast, sampleId, user }: Props & { sampleId: string }) {
  const state = useResource<Detail>(api, '/api/samples/' + encodeURIComponent(sampleId))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [stage, setStage] = useState('write')
  const [flow] = useState(() => manualCaseFlow(api, user, sampleId))
  const [receipts, setReceipts] = useState<string[]>([])
  const [options, setOptions] = useState<{ id: string; code: string }[]>([])
  useEffect(() => {
    let active = true
    flow.resume().then((result) => {
      if (!active) return
      if (result.id) {
        flow.clear()
        toast(result.message, 'success')
        go('cases/' + encodeURIComponent(result.id))
        return
      }
      setError(result.message)
      setStage(result.stage)
      setReceipts(flow.choices())
      setOptions(flow.options())
      setBusy(false)
    })
    return () => {
      active = false
    }
  }, [flow, go, toast])
  const sample = state.data?.sample
  const back = (
    <a className={styles.back} href={samplePath(sampleId)}>
      <ArrowLeft size={15} />
      返回原始样本
    </a>
  )
  if (!sample)
    return (
      <div className="stack">
        {back}
        <div className="panel">
          <Pending {...state} />
        </div>
      </div>
    )

  const sampleRevision = sample.revision
  function begin(id: string) {
    const result = flow.begin(id)
    setStage(result.stage)
    setError(result.message)
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || stage === 'resolve') return
    const form = event.currentTarget
    const data = new FormData(form)
    const title = field(data, 'title')
    const reason = field(data, 'reason')
    if (stage === 'write' && (title.length < 2 || reason.length < 2)) {
      setError('标题和处理依据都需至少两个字。')
      return
    }
    setError('')
    setBusy(true)
    try {
      const result = await flow.submit(stage, { title, reason, sample_revision: sampleRevision })
      if (!form.isConnected) return
      if (!result.id) {
        setReceipts(flow.choices())
        setOptions(flow.options())
        setStage(result.stage)
        setError(result.message)
        return
      }
      flow.clear()
      toast(result.message, 'success')
      go('cases/' + encodeURIComponent(result.id))
    } catch (error) {
      setError(describe(error))
    } finally {
      setBusy(false)
    }
  }

  const quote = sample.chat.find((item) => item.role === 'user' && item.turn === sample.meta.cutoff)
  return (
    <div className="stack">
      {back}
      <h1>新建问题单</h1>
      <div className={styles.compose}>
        <form className="panel stack" onSubmit={submit} aria-busy={busy}>
          {stage === 'resolve' &&
            receipts.map((id) => (
              <button
                key={id}
                type="button"
                disabled={busy}
                onClick={() => {
                  if (flow.choose(id)) go('cases/' + encodeURIComponent(id))
                }}
              >
                查看问题单 {id}
              </button>
            ))}
          {stage === 'resolve' && (
            <>
              {options.map(({ id, code }) => (
                <button key={id} type="button" disabled={busy} onClick={() => begin(id)}>
                  继续登记 {code}
                </button>
              ))}
              <button type="button" disabled={busy} onClick={() => begin('')}>
                另建新诉求
              </button>
            </>
          )}
          <label className="field">
            问题标题
            <input
              name="title"
              readOnly={busy || stage !== 'write'}
              minLength={2}
              maxLength={90}
              required
              defaultValue={sample.title.slice(0, 90)}
            />
          </label>
          <label className="field">
            证据与影响
            <textarea
              rows={7}
              name="reason"
              readOnly={busy || stage !== 'write'}
              minLength={2}
              maxLength={2000}
              required
              placeholder="指出具体轮次、出现的偏差，以及它对本次办理的影响。"
            />
          </label>
          {error && (
            <p className="err" role="alert">
              {error}
            </p>
          )}
          <div className={styles.actions}>
            <a className="btn ghost" href={samplePath(sample.id)}>
              取消
            </a>
            {stage !== 'resolve' && (
              <button type="submit" className="primary" disabled={busy}>
                {busy
                  ? '核对中…'
                  : stage === 'lookup'
                    ? '核对建单回执'
                    : stage === 'retry'
                      ? '按原内容重试'
                      : '创建问题单'}
                <ArrowRight size={16} />
              </button>
            )}
          </div>
        </form>
        <aside className="panel stack">
          <div className="spread">
            <h2>关联样本</h2>
            <span className="badge gray">v{sample.revision}</span>
          </div>
          <div>
            <strong>{sample.title}</strong>
            <p className="muted">
              {sample.id} · {sample.turns} 轮对话
            </p>
          </div>
          {quote && (
            <div className={styles.note}>
              <small>第 {quote.turn} 轮 · 用户原话</small>
              <p>{quote.text}</p>
            </div>
          )}
          <a className={styles.back} href={samplePath(sample.id)} target="_blank" rel="noreferrer">
            查看原始证据
            <ArrowUpRight size={15} />
          </a>
        </aside>
      </div>
    </div>
  )
}

function StatusBadge({ state }: { state: Status }) {
  const color = state === 'closed' ? 'good' : ['new', 'evidence'].includes(state) ? 'warn' : ''
  return <Badge tone={color}>{labels[state]}</Badge>
}

function moveLabel(from: Status, to: Move) {
  if (to === 'closed') return '验证并关闭'
  if (from === 'closed') return '重新打开'
  return '转为' + labels[to]
}

function IssueDetail({ issue, api, toast, refresh, go, hash }: Props & { issue: Issue }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [target, setTarget] = useState<Move>(moves[issue.state][0])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const source = samplePath(issue.sample_id)
  const proof = issue.verification
  const [stage, setStage] = useState<keyof typeof progressLabels>('write')
  const operation = useRef('')
  const reportDialog = useRef<HTMLDialogElement>(null)
  const [saved, setSaved] = useState<Run | null>(null)
  async function showReport(version: number, id: string) {
    setSaved(null)
    setBusy(true)
    try {
      const row = await api<Run & { sample_id: string }>(
        '/api/cases/' + encodeURIComponent(issue.id) + '/history/' + version + '/evaluation',
      )
      if (!reportDialog.current) return
      if (row.id !== id || row.sample_id !== issue.sample_id) throw Error('关闭依据已变化。')
      setSaved(row)
      reportDialog.current.showModal()
    } catch (error) {
      if (!reportDialog.current) return
      toast(describe(error), 'error')
      refresh()
    } finally {
      setBusy(false)
    }
  }
  const recheck = source + '/evaluate/case/' + encodeURIComponent(issue.id) + '/' + issue.version

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || stage === 'changed') return
    const note = field(new FormData(event.currentTarget), 'note')
    if (note.length < 2) {
      setError('请填写至少两个字的处理依据。')
      return
    }
    setBusy(true)
    setError('')
    try {
      const result = await recordProgress(
        api,
        issue.id,
        {
          state: target,
          note,
          version: issue.version,
          operation_id: operation.current,
          ...(target === 'closed' ? { evaluation_id: proof?.id ?? null } : {}),
        },
        stage,
      )
      if (!dialog.current?.open) return
      if (result.stage !== 'done') {
        setStage(result.stage as keyof typeof progressLabels)
        setError(result.message)
        return
      }
      dialog.current.close()
      toast(result.message, 'success')
      const next = 'cases/' + encodeURIComponent(issue.id)
      if (hash === next) refresh()
      else go(next)
    } catch (error) {
      setError(describe(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className={'panel stack ' + styles.detail}>
      <header>
        <div className="spread">
          <h2>{issue.title}</h2>
          <StatusBadge state={issue.state} />
        </div>
        <div className={styles.meta}>
          <span>{issue.id}</span>
          <span>v{issue.version}</span>
          <span>
            <UserRound size={13} />
            最近经办 {person(issue.owner)}
          </span>
        </div>
      </header>
      {issue.needs_handoff && (
        <p className="wb-callout warn">
          待接手 · 当前没有可继续经办的负责人。请核对原单，记录下一步进展后由你经办。
        </p>
      )}
      {!!issue.service_receipts?.length && (
        <div className="stack">
          {issue.service_receipts.map((row) => (
            <small key={row.receipt}>
              {row.separate ? '单独跟进' : '原事项跟进'} · 反馈回执 <code>{row.receipt}</code>
            </small>
          ))}
        </div>
      )}
      <div className={styles.note}>
        <small>证据与影响</small>
        <p>{issue.reason}</p>
      </div>
      <div className={styles.links}>
        <a href={source}>
          查看原始证据
          <ArrowUpRight size={14} />
        </a>
        {issue.state !== 'closed' && (
          <a href={recheck}>
            <ClipboardCheck size={15} />
            运行复验
          </a>
        )}
        <a href={'#optimization/case/' + encodeURIComponent(issue.id) + '/' + issue.version}>
          <Workflow size={15} />
          创建调优任务
        </a>
        {issue.delivery_requests?.map((request) => (
          <a key={request.id} href={'#delivery/work/item/' + encodeURIComponent(request.id)}>
            {request.current ? '待独立复验' : '历史复验'} · 问题单 v{request.version}
          </a>
        ))}
        {issue.optimization_runs?.map((run) => (
          <a key={run.id} href={'#optimization/' + encodeURIComponent(run.id)}>
            调优记录 {run.id.slice(-6)} · 问题单 v{run.issue_version}
          </a>
        ))}
      </div>
      {issue.state === 'verification' && (
        <div data-verification="" className={styles.note}>
          <small>本单最近评测</small>
          {proof ? (
            <>
              <p>
                样本 v{proof.revision} · 金标 v{proof.gold_version} ·{' '}
                {proof.mode === 'io' ? '仅输入输出' : '全轨迹'}
                {proof.partial ? ' · 部分字段，需完整复验' : ''} · 通过 {proof.passed} / {proof.total}
              </p>
              <code>{proof.id}</code> <a href={'#' + reportLocation('', proof.id)}>核对历史报告</a>
            </>
          ) : (
            <p>当前没有可核对的正式报告，请运行复验。</p>
          )}
        </div>
      )}
      <div className={`row ${styles.moves}`}>
        {moves[issue.state].map((next, i) => (
          <button
            type="button"
            key={next}
            data-move={next}
            className={i === 0 ? 'primary' : ''}
            onClick={() => {
              operation.current = crypto.randomUUID()
              setStage('write')
              setTarget(next)
              setError('')
              dialog.current?.querySelector('form')?.reset()
              dialog.current?.showModal()
            }}
          >
            {moveLabel(issue.state, next)}
            {i === 0 && <ArrowRight size={15} />}
          </button>
        ))}
      </div>
      <section className={styles.history}>
        <h3>
          <History size={17} />
          处理历史
        </h3>
        <ol>
          {issue.history.map((item) => (
            <li key={item.version}>
              <div className="spread">
                <strong>{labels[item.state]}</strong>
                <small>
                  {time(item.at)} · {person(item.actor)}
                </small>
              </div>
              <p>{item.note}</p>
              {item.evaluation_id && (
                <div className="row">
                  <small data-closure="">
                    关闭依据 · <code>{item.evaluation_id}</code>
                  </small>
                  <button
                    type="button"
                    className="ghost"
                    disabled={busy}
                    onClick={() => showReport(item.version, item.evaluation_id!)}
                  >
                    查看关闭报告
                  </button>
                  <a href={'#' + reportLocation('', item.evaluation_id)}>核对历史报告</a>
                </div>
              )}
            </li>
          ))}
        </ol>
      </section>
      <dialog
        ref={reportDialog}
        className={styles.proof}
        aria-label="关闭报告"
        onClose={() => setSaved(null)}
      >
        {saved && (
          <div className={evidenceStyles.root}>
            <div className="spread">
              <h2>关闭报告 · {issue.sample_id}</h2>
              <button type="button" className="ghost" onClick={() => reportDialog.current?.close()}>
                关闭
              </button>
            </div>
            <small>
              样本 v{saved.revision} · {time(saved.created_at)} · <code>{saved.id}</code>
            </small>
            <Findings report={saved.report} />
          </div>
        )}
      </dialog>
      <dialog
        ref={dialog}
        aria-labelledby="move-title"
        onCancel={(event) => {
          if (busy) event.preventDefault()
        }}
      >
        <form className="stack" onSubmit={submit}>
          <div className="spread">
            <h2 id="move-title">{moveLabel(issue.state, target)}</h2>
            <button
              type="button"
              className="ghost"
              aria-label="关闭"
              disabled={busy}
              onClick={() => dialog.current?.close()}
            >
              <X size={17} />
            </button>
          </div>
          {target === 'closed' && (
            <div className="wb-callout">
              {proof ? (
                <>
                  核对报告 <code>{proof.id}</code>，样本 v{proof.revision}，金标 v{proof.gold_version}。
                </>
              ) : (
                '暂无可核对的正式报告。'
              )}
              所有检查点都可判且通过后才能关闭。
            </div>
          )}
          <label className="field">
            本次处理依据
            <textarea
              rows={4}
              name="note"
              required
              minLength={2}
              maxLength={1000}
              readOnly={busy || stage !== 'write'}
            />
          </label>
          {error && (
            <p role="alert" className="err">
              {error}
            </p>
          )}
          <div className={styles.actions}>
            {error && stage !== 'lookup' && stage !== 'retry' && (
              <button type="button" onClick={refresh}>
                刷新记录
              </button>
            )}
            <button type="button" disabled={busy} onClick={() => dialog.current?.close()}>
              取消
            </button>
            {stage !== 'changed' && (
              <button className="primary" disabled={busy}>
                {busy ? '核对中…' : progressLabels[stage]}
              </button>
            )}
          </div>
        </form>
      </dialog>
    </article>
  )
}

function LinkedIssue(props: Props & { id: string }) {
  const state = useResource<Issue[]>(
    props.api,
    '/api/cases?id=' + encodeURIComponent(props.id) + '&limit=1',
  )
  if (!state.data)
    return (
      <div className="panel">
        <Pending {...state} />
      </div>
    )
  const issue = state.data.find((item) => item.id === props.id)
  return issue ? (
    <IssueDetail {...props} issue={issue} />
  ) : (
    <div className="panel empty">
      未找到问题单，或当前工作区无权查看。<a href="#cases">返回列表</a>
    </div>
  )
}

function Cases(props: Props & { id: string; params: URLSearchParams }) {
  const { api, go, id, params } = props
  const search = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLElement>(null)
  const value = params.get('state') ?? ''
  const filter = Object.hasOwn(labels, value) ? value : ''
  const q = (params.get('q') ?? '').trim().slice(0, 90)
  const start = Number(params.get('offset'))
  const offset = Number.isSafeInteger(start) && start > 0 ? start : 0
  const handoff = params.get('handoff') === 'true'
  function query(state: string, search: string, skip: number, waiting = handoff) {
    const searchParams = new URLSearchParams()
    if (state) searchParams.set('state', state)
    if (search) searchParams.set('q', search)
    if (waiting) searchParams.set('handoff', 'true')
    if (skip) searchParams.set('offset', String(skip))
    return searchParams.size ? '?' + searchParams : ''
  }
  function list(state: string, search: string, skip: number, waiting = handoff) {
    const suffix = query(state, search, skip, waiting)
    go(suffix ? 'cases/' + suffix : 'cases')
  }
  const suffix = query(filter, q, offset)
  const request = useResource<Issue[]>(
    api,
    '/api/cases' + (suffix ? suffix + '&' : '?') + 'limit=' + (pageSize + 1),
  )
  const issues = request.data?.slice(0, pageSize)
  const selected = id ? issues?.find((item) => item.id === id) : issues?.[0]
  const filtered = !!(q || filter || offset || handoff)
  useEffect(() => {
    // Restore selection within the list without moving the page or keyboard focus.
    const nav = listRef.current
    const current = nav?.querySelector('a[aria-current]')
    if (!nav || !current) return
    const item = current.getBoundingClientRect()
    const box = nav.getBoundingClientRect()
    if (item.bottom > box.bottom) nav.scrollTop += Math.min(item.top - box.top, item.bottom - box.bottom)
  }, [selected?.id])
  return (
    <>
      <PageHeader
        title="问题跟进"
        description="核对原始证据，记录处理进展，复验通过后再关闭。"
        actions={
          <a className="btn primary" href="#samples">
            <Plus size={16} />
            从样本建单
          </a>
        }
      />
      <div className={styles.workspace}>
        <aside className={'panel ' + styles.list} aria-label="问题单列表">
          <div className="stack">
            <form
              role="search"
              className={styles.search}
              onSubmit={(event) => {
                event.preventDefault()
                list(filter, field(new FormData(event.currentTarget), 'q'), 0)
              }}
            >
              <input
                ref={search}
                name="q"
                aria-label="检索问题"
                type="search"
                defaultValue={q}
                maxLength={90}
                placeholder="标题、编号或完整反馈回执"
              />
              <button className="ghost" aria-label="搜索" type="submit">
                <Search size={16} />
              </button>
            </form>
            <select
              id="filter"
              value={filter}
              aria-label="问题状态"
              onChange={(event) => list(event.target.value, search.current?.value.trim() ?? q, 0)}
            >
              <option value="">全部状态</option>
              {Object.entries(labels).map(([code, label]) => (
                <option key={code} value={code}>
                  {label}
                </option>
              ))}
            </select>
            <label className={styles.follow + ' customer-choice'}>
              <input
                type="checkbox"
                defaultChecked={handoff}
                onChange={(event) =>
                  list(filter, search.current?.value.trim() ?? q, 0, event.currentTarget.checked)
                }
              />
              只看待接手
            </label>
          </div>
          {!issues ? (
            <Pending {...request} />
          ) : issues.length ? (
            <nav aria-label="选择问题单" ref={listRef}>
              {issues.map((item) => {
                const receipt =
                  item.service_receipts?.find((row) => row.receipt === q) ?? item.service_receipts?.[0]
                return (
                  <a
                    key={item.id}
                    data-state={item.state}
                    aria-current={item.id === selected?.id ? 'page' : undefined}
                    href={'#cases/' + encodeURIComponent(item.id) + suffix}
                  >
                    <div className="spread">
                      <small>{item.sample_id}</small>
                      <StatusBadge state={item.state} />
                    </div>
                    <span>
                      {item.title}
                      <ChevronRight size={14} />
                    </span>
                    <small>{item.id}</small>
                    {receipt && (
                      <small>
                        {receipt.separate ? '单独跟进' : '原事项跟进'} · {receipt.receipt}
                      </small>
                    )}
                    <small>
                      {time(item.updated_at)} · {item.needs_handoff && '待接手 · '}
                      {person(item.owner)}
                    </small>
                  </a>
                )
              })}
            </nav>
          ) : (
            filtered && (
              <div className={styles.empty}>
                没有匹配的问题单<button onClick={() => list('', '', 0, false)}>清除筛选</button>
              </div>
            )
          )}
          {(offset > 0 || (request.data?.length ?? 0) > pageSize) && (
            <div className={styles.pages}>
              <button disabled={!offset} onClick={() => list(filter, q, Math.max(0, offset - pageSize))}>
                上一页
              </button>
              <small>第 {1 + Math.floor(offset / pageSize)} 页</small>
              <button
                disabled={(request.data?.length ?? 0) <= pageSize}
                onClick={() => list(filter, q, offset + pageSize)}
              >
                下一页
              </button>
            </div>
          )}
        </aside>
        {selected ? (
          <IssueDetail key={selected.id} {...props} issue={selected} />
        ) : id && issues ? (
          <LinkedIssue {...props} id={id} />
        ) : (
          issues && (
            <section className={'panel ' + styles.empty}>
              <Inbox size={32} />
              <h2>{filtered ? '没有匹配的问题单' : '暂无问题单'}</h2>
              <p>
                {filtered ? '可尝试其他关键词或状态。' : '从样本登记偏差，或等待服务对象提交跟进请求。'}
              </p>
              {filtered ? (
                <button onClick={() => list('', '', 0, false)}>查看全部问题</button>
              ) : (
                <a href="#samples">
                  前往样本库 <ArrowRight size={14} />
                </a>
              )}
            </section>
          )
        )}
      </div>
    </>
  )
}

type Receipt = { receipt: string; followup: boolean; initial_progress?: string }
type Outcome = {
  unavailable?: boolean
  scope?: string
  notice?: string
  outcome: string
  receipt: Receipt | null
  progress?: string
  submission?: 'matched' | 'other' | 'missing'
}
type Submission = {
  effort: string
  comment: string
  followup: boolean
  separate: boolean
  operation: string
}
type LiveProgress = { loading?: boolean; expired?: boolean; error?: string; progress?: string }
type PendingFeedback = { body: Submission; expected?: string; rejected?: boolean; validationError?: string }

const efforts = [
  ['轻松', Smile],
  ['一般', Meh],
  ['费劲', Frown],
  ['跳过', Minus],
] as const

function Service({ api, token }: Pick<Props, 'api'> & { token: string }) {
  const path = '/api/service/' + encodeURIComponent(token)
  const reader = useMemo<Api>(() => feedbackReader(api), [api])
  const result = useResource<Outcome>(reader, path)
  const [checked, setChecked] = useState<Outcome>()
  const [pending, setPending] = useState<PendingFeedback>()
  const [previous, setPrevious] = useState<Receipt>()
  const [missing, setMissing] = useState(false)
  const [unavailable, setUnavailable] = useState(false)
  const [followup, setFollowup] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const locked = busy || !!pending || !!previous || unavailable
  const done = checked?.receipt ?? result.data?.receipt
  const [live, setLive] = useState<LiveProgress>()
  const check = useRef<(() => void) | undefined>(undefined)
  const receiptId = done?.followup ? done.receipt : undefined
  useEffect(() => {
    if (!receiptId) return
    const observer = watchFeedbackProgress(api, path, receiptId, setLive)
    check.current = observer.refresh
    return () => {
      check.current = undefined
      observer.dispose()
    }
  }, [api, path, receiptId])

  const progress = live
    ? live.progress
    : (checked?.progress ??
      result.data?.progress ??
      (done?.followup ? '暂时无法核实，请向原服务渠道查询，勿重复提交。' : ''))
  const previousOnly = !checked && !!result.data?.notice

  function stop(attempt?: PendingFeedback) {
    setUnavailable(true)
    setPending(undefined)
    setError(unavailableFeedback(attempt))
  }

  async function reconcile(attempt: PendingFeedback) {
    setPending(attempt)
    setBusy(true)
    setError('')
    setMissing(false)
    try {
      const latest = await api<Outcome>(path, {
        headers: { 'X-FDG-Feedback-Operation': attempt.body.operation },
      })
      if (
        latest.submission === 'missing' &&
        latest.receipt === null &&
        !attempt.expected &&
        !attempt.rejected
      ) {
        if (attempt.validationError) {
          setPending(undefined)
          setError(attempt.validationError)
        } else {
          setMissing(true)
          setError('尚未查到本次反馈。可再次核对，或按原内容重试。')
        }
      } else if (latest.receipt?.receipt && (latest.submission === 'other' || attempt.rejected)) {
        setPrevious(latest.receipt)
        setPending(undefined)
        setError('此链接已有一份反馈，本次内容未登记。请保留下方填写的内容，从原服务渠道获取新链接。')
      } else if (
        latest.submission === 'matched' &&
        latest.receipt?.receipt &&
        latest.receipt.followup === attempt.body.followup &&
        (!attempt.expected || latest.receipt.receipt === attempt.expected)
      ) {
        setChecked(latest)
        setPending(undefined)
      } else setError('无法核对本次反馈，请先核对提交结果，勿重复提交。')
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) stop(attempt)
      else setError('暂时无法核对本次反馈，勿重复提交。' + describe(e))
    } finally {
      setBusy(false)
    }
  }

  async function send(body: Submission) {
    setBusy(true)
    setError('')
    try {
      rememberFeedback(result.data?.scope, body.operation)
      const reply = await api<Receipt>(path, { method: 'POST', body })
      await reconcile({ body, expected: reply.followup === body.followup ? reply.receipt : undefined })
    } catch (e) {
      // A rejected retry alone cannot prove the earlier request was never saved.
      if (e instanceof ApiError && e.status === 422 && pending) {
        await reconcile({ ...pending, validationError: describe(e) })
      } else if (e instanceof ApiError && [400, 401, 403, 404, 422].includes(e.status)) {
        if (e.status === 404) stop(pending)
        else setError(describe(e))
        setBusy(false)
      } else await reconcile({ body, rejected: e instanceof ApiError && e.status === 409 })
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (locked) return
    const data = new FormData(event.currentTarget)
    void send({
      effort: field(data, 'effort'),
      comment: field(data, 'comment'),
      followup: data.has('followup'),
      separate: data.has('separate'),
      operation: crypto.randomUUID(),
    })
  }

  if (!result.data)
    return (
      <div className="panel">
        <Pending {...result} />
      </div>
    )
  if (result.data.unavailable || live?.expired)
    return (
      <section className={'panel ' + styles.thanks}>
        <h1>反馈链接已失效</h1>
        <p className="err" role="alert">
          {live?.expired ? '无法核对最新进度，请向原服务渠道核实，勿重复提交。' : result.data.notice}
        </p>
        <p>重试只查询结果，不会提交反馈。</p>
        <button
          type="button"
          onClick={() => {
            setChecked(undefined)
            setLive(undefined)
            result.reload()
          }}
        >
          重试
        </button>
      </section>
    )
  if (done)
    return (
      <section className="panel customer-receipt" role="status">
        <header>
          {previousOnly ? <CircleDashed size={26} /> : <CheckCircle2 size={26} />}
          <span>{previousOnly ? '反馈记录' : '已登记'}</span>
          <h1>
            {previousOnly ? '此链接已有反馈' : done.followup ? '已登记继续跟进的请求' : '感谢你的反馈'}
          </h1>
        </header>
        {previousOnly && (
          <p className="err" role="alert">
            {result.data.notice}
          </p>
        )}
        {done.followup && (
          <div className="customer-progress" aria-busy={!!live?.loading}>
            {live?.loading ? (
              <span>正在核对最新进度…</span>
            ) : live?.error ? (
              <span className="err" role="alert">
                {live.error}
              </span>
            ) : (
              <strong>
                {previousOnly ? '此前反馈进度' : '跟进进度'} · {progress}
              </strong>
            )}
            <button type="button" onClick={() => check.current?.()} disabled={live?.loading}>
              刷新进度
            </button>
          </div>
        )}
        {!previousOnly && (
          <p>
            {done.followup
              ? '链接有效期内可随时查询进度，无须重复提交。'
              : '本次反馈不会改变已记录的业务结果。'}
          </p>
        )}
        <small>
          {previousOnly ? '此前反馈回执' : '回执'}　{done.receipt}
        </small>
      </section>
    )
  return (
    <form className={'panel customer-form ' + styles.feedback} onSubmit={submit} aria-busy={busy}>
      <header>
        <span>
          <CircleDashed size={16} />
          {unavailable ? '反馈记录' : '办理结果'}
        </span>
        <h1>{unavailable ? '反馈链接已失效' : result.data.outcome}</h1>
      </header>
      {!locked && !error && result.data.notice && (
        <p className="err" role="alert">
          {result.data.notice}
        </p>
      )}
      {(previous || unavailable) && (
        <p className="err" role="alert">
          {error}
        </p>
      )}
      {previous && (
        <>
          <small>此前登记的反馈</small>
          <small>回执　{previous.receipt}</small>
        </>
      )}
      <fieldset disabled={locked}>
        <legend>这次办理费劲吗？</legend>
        <div className={styles.options + ' customer-efforts'}>
          {efforts.map(([name, Icon]) => (
            <label key={name}>
              <input name="effort" type="radio" value={name} defaultChecked={name === '跳过'} />
              <Icon size={22} aria-hidden="true" />
              {name}
            </label>
          ))}
        </div>
      </fieldset>
      <label className="field">
        想补充的情况（选填）
        <textarea
          rows={4}
          name="comment"
          maxLength={500}
          readOnly={locked}
          placeholder="无需重复叙述办理过程，请勿填写证件或联系方式。"
        />
      </label>
      <div>
        <label className={styles.follow + ' customer-choice'}>
          <input
            type="checkbox"
            name="followup"
            disabled={locked}
            checked={followup}
            onChange={(event) => setFollowup(event.currentTarget.checked)}
          />
          还需要帮助，请继续跟进这件事
        </label>
        {followup && (
          <label className={styles.follow + ' customer-choice'}>
            <input type="checkbox" name="separate" disabled={locked} />
            这是另一件事，请单独跟进
          </label>
        )}
        <small>
          {unavailable
            ? '本页仅保留本次填写的内容，关闭后不会保存草稿。'
            : '可以跳过评价直接请求帮助。反馈不会改变办理结果。'}
        </small>
      </div>
      {error && !previous && !unavailable && (
        <p className="err" role="alert">
          {error}
        </p>
      )}
      {!pending && !previous && !unavailable && (
        <button className="primary" type="submit" disabled={busy}>
          {busy ? '提交中…' : '提交'}
        </button>
      )}
      {pending && (
        <>
          <button type="button" disabled={busy} onClick={() => reconcile(pending)}>
            核对提交结果
          </button>
          {missing && (
            <button type="button" disabled={busy} onClick={() => send(pending.body)}>
              按原内容重试
            </button>
          )}
        </>
      )}
    </form>
  )
}

export default function Followup(props: Props) {
  const [path, query] = props.hash.split('?', 2)
  const [, key = '', source = ''] = path.split('/')
  const id = segment(key)
  if (props.view === 'service')
    return (
      <div className={styles.service + ' customer-view'}>
        <div className={styles.serviceBrand}>
          <MessageCircle size={18} />
          服务反馈
        </div>
        {id && !source ? (
          <Service key={id} api={props.api} token={id} />
        ) : (
          <p role="alert" className="panel">
            链接不可用，请从原服务渠道重新获取。
          </p>
        )}
      </div>
    )
  if (key === 'new' && segment(source))
    return <NewIssue key={source} {...props} sampleId={segment(source)} />
  if ((key && !id) || key === 'new' || source)
    return (
      <div className="panel empty">
        问题链接不可用。<a href="#cases">返回列表</a>
      </div>
    )
  return <Cases key={props.hash} {...props} id={id} params={new URLSearchParams(query)} />
}
