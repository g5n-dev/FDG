'use client'

import {
  ArrowLeft,
  ArrowRight,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock3,
  GitBranch,
  GitCompareArrows,
  Headphones,
  ListFilter,
  LoaderCircle,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { describe } from '../../lib/api'
import { Pending, time, useResource } from '../evidence/shared'
import { display, type Context } from './model'
import { Pagination, useMonitor, type CallRow, type Task } from './Replay'
import s from './ReplayTree.module.css'

type Props = Context & { id: string }
type Turn = CallRow['turns'][number] & { reply: string }
type Transcript = Omit<CallRow, 'turns'> & { turns: Turn[] }
type Choice = Pick<Transcript, 'id' | 'title' | 'external_id' | 'revision' | 'risks'> & {
  turns: number
  wrong: number
}
type Change = {
  id: string
  title: string
  turn: number
  before: string
  after: string
  expected: string
  effect: 'fixed' | 'regressed' | 'changed'
}
type Evidence = {
  items: Choice[]
  total: number
  selected: Transcript[]
  changes: Change[]
  changed_total: number
}
type Jobs = { tasks: Task[] }
type Branch = {
  id: string
  title: string
  caption: string
  label: string
  children: Branch[]
  round?: number
  members?: number[]
  missing?: boolean
  fork?: boolean
}
const statuses = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
}
const axes = { intent: '预测意图', reply: '坐席回复', timing: '响应结论', text: '客户原文' }
type Axis = keyof typeof axes
const effects = { fixed: '修复', regressed: '退化', changed: '预测变化' }
const isActive = (task: Task) => task.status === 'running' || task.status === 'queued'
const watchJobs = (data: Jobs) => data.tasks.some(isActive)
const apiRoot = (ctx: Context) => ctx.path + '/replays'
const taskPath = (ctx: Context, id: string) => apiRoot(ctx) + '/' + encodeURIComponent(id)
const taskLink = (ctx: Context, id: string) => ctx.link + '/replay/' + encodeURIComponent(id)
const annotation = (ctx: Context, id: string, turn: number) =>
  ctx.link + '/annotate/' + encodeURIComponent(id) + '/' + turn
const letter = (n: number) => String.fromCharCode(65 + n)
const labelFor = (job: Task) =>
  job.plan.auto_optimize ? '自动优化' : job.plan.candidate ? '手工候选' : '原规则'
const short = (value: string, cap = 52) =>
  value.length > cap ? Array.from(value).slice(0, cap).join('') + '…' : value

// A flat projection keeps the DOM shallow for thousand-turn calls. Every open
// fork owns a vertical connector until the final child of that fork.
function flatten(roots: Branch[], folded: Set<string>) {
  const stack = roots
    .map((node, i) => ({ node, rails: [] as boolean[], last: i === roots.length - 1 }))
    .reverse()
  const items: typeof stack = []
  const seen = new Set<string>()
  while (stack.length) {
    const entry = stack.pop()!
    const { node, last, rails } = entry
    if (seen.has(node.id)) continue
    seen.add(node.id)
    items.push(entry)
    if (folded.has(node.id)) continue
    for (let n = node.children.length - 1; n >= 0; n--) {
      // A run with no fork needs only one track, regardless of its length.
      const childRails =
        node.children.length === 1 && last && rails.length ? rails : [...rails.slice(-4), !last]
      stack.push({ node: node.children[n], rails: childRails, last: n === node.children.length - 1 })
    }
  }
  return items
}

function Diagram({
  roots,
  selected,
  choose,
  title,
}: {
  roots: Branch[]
  selected: string
  choose: (node: Branch) => void
  title: string
}) {
  const [folded, setFolded] = useState<Set<string>>(() => new Set())
  const [page, setPage] = useState<{ key: string; start: number }>()
  const scroll = useRef<HTMLDivElement>(null)
  const entries = useMemo(() => flatten(roots, folded), [roots, folded])
  const current = entries.findIndex((e) => e.node.id === selected)
  // Bound mounted rows even when jumping directly to a late turn.
  const size = 80
  const start =
    page?.key === selected && page.start < entries.length
      ? page.start
      : Math.max(0, Math.floor(current / size) * size)
  function jump(offset: number) {
    setPage({ key: selected, start: offset })
    if (scroll.current) scroll.current.scrollTop = 0
  }
  useEffect(() => {
    const panel = scroll.current
    const row = panel?.querySelector<HTMLElement>('button[aria-current=true]')
    if (panel && row) {
      const box = row.getBoundingClientRect(),
        parent = panel.getBoundingClientRect()
      if (box.top < parent.top || box.bottom > parent.bottom)
        panel.scrollTop += box.top - parent.top - Math.max(0, (parent.height - box.height) / 2)
    }
  }, [selected])
  function toggle(id: string) {
    const copy = new Set(folded)
    if (copy.has(id)) copy.delete(id)
    else copy.add(id)
    setFolded(copy)
  }
  return (
    <section className={s.diagram}>
      <div className={s.heading}>
        <b>
          <GitBranch />
          {title}
        </b>
        <button
          type="button"
          className="ghost"
          onClick={() =>
            setFolded(
              folded.size ? new Set() : new Set(roots.filter((r) => r.children.length).map((r) => r.id)),
            )
          }
          disabled={!roots.some((r) => r.children.length)}
        >
          {folded.size ? '全部展开' : '收起分支'}
        </button>
      </div>
      <div className={s.tree} ref={scroll}>
        {start > 0 && (
          <button type="button" className="ghost" onClick={() => jump(Math.max(0, start - size))}>
            查看前一组节点
          </button>
        )}
        <ul aria-label={title}>
          {entries.slice(start, start + size).map(({ node, rails, last }, i) => (
            <li
              key={node.id}
              className={s.branch}
              data-current={node.id === selected}
              data-missing={node.missing}
            >
              {rails.map((rail, i) => (
                <i key={i} aria-hidden data-through={rail} />
              ))}
              <i
                aria-hidden
                className={s.elbow}
                data-last={
                  last &&
                  !(
                    node.children.length &&
                    !folded.has(node.id) &&
                    entries[start + i + 1]?.rails.length === rails.length
                  )
                }
              />
              <div
                className={s.joint}
                data-stem={
                  !!node.children.length &&
                  !folded.has(node.id) &&
                  entries[start + i + 1]?.rails.length > rails.length
                }
              >
                {node.children.length ? (
                  <button
                    type="button"
                    aria-label={
                      (folded.has(node.id) ? '展开' : '收起') +
                      ' ' +
                      node.label +
                      ' ' +
                      short(node.title, 24)
                    }
                    aria-expanded={!folded.has(node.id)}
                    onClick={() => toggle(node.id)}
                  >
                    {folded.has(node.id) ? <ChevronRight /> : <ChevronDown />}
                  </button>
                ) : (
                  <span />
                )}
              </div>
              <button
                type="button"
                className={s.node}
                aria-current={node.id === selected}
                title={short(node.title, 180)}
                onClick={() => choose(node)}
              >
                <span>
                  <em>{node.label}</em>
                  {node.fork && <GitBranch />}
                  <strong>{short(node.title)}</strong>
                </span>
                <small>{node.caption}</small>
              </button>
            </li>
          ))}
        </ul>
        {entries.length > start + size && (
          <button type="button" className="ghost" onClick={() => jump(start + size)}>
            继续查看分支 · 剩余 {entries.length - start - size} 个节点
          </button>
        )}
      </div>
    </section>
  )
}

function valueOf(turn: Turn, axis: Axis) {
  if (axis === 'intent') return turn.intent || '未识别意图'
  if (axis === 'reply') return turn.reply || '未见坐席回复'
  if (axis === 'timing')
    return turn.flags.length
      ? [...turn.flags].sort().join('、')
      : turn.response_ms === null
        ? '未见坐席回复'
        : '按时响应'
  return turn.text || '无客户原文'
}

// Partition only among siblings. Identical later replies must never merge paths
// after their earlier rounds have diverged. Missing turns end a path exactly once.
function align(rows: Transcript[], axis: Axis) {
  const depth = Math.max(0, ...rows.map((r) => r.turns.length))
  const root: Branch = {
    id: 'root',
    title: '',
    caption: '',
    label: '',
    members: rows.map((_, i) => i),
    children: [],
  }
  const levels: Branch[][] = []
  let layer = [root]
  let first = -1
  for (let i = 0; i < depth; i++) {
    const next: Branch[] = []
    for (const parent of layer) {
      if (parent.missing) continue
      const groups = new Map<string, number[]>()
      for (const index of parent.members!) {
        const t = rows[index].turns[i]
        const key = t ? 'value:' + valueOf(t, axis) : 'missing'
        if (!groups.has(key)) groups.set(key, [])
        groups.get(key)!.push(index)
      }
      const fork = groups.size > 1
      if (fork && first === -1) first = i
      for (const [key, members] of groups) {
        const missing = key === 'missing'
        const node: Branch = {
          id: i + '-' + members.join(''),
          round: i,
          members,
          missing,
          fork,
          title: missing ? '缺失轮次' : key.slice(6),
          label: '第 ' + (i + 1) + ' 轮',
          caption:
            members.map(letter).join(' · ') + '　' + (missing ? '无此客户轮次' : members.length + ' 通'),
          children: [],
        }
        parent.children.push(node)
        next.push(node)
      }
    }
    levels.push(next)
    layer = next
  }
  return { roots: root.children, first, levels }
}

function Picker({
  ctx,
  job,
  rows,
  apply,
  close,
}: {
  ctx: Context
  job: Task
  rows: Transcript[]
  apply: (ids: string[]) => void
  close: () => void
}) {
  const modal = useRef<HTMLDialogElement>(null)
  const [search, setSearch] = useState('')
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [choices, setChoices] = useState(() => new Map(rows.map((row) => [row.id, row.title])))
  const size = 12
  const url =
    taskPath(ctx, job.id) +
    '/tree?limit=' +
    size +
    '&offset=' +
    offset +
    '&q=' +
    encodeURIComponent(query) +
    (rows[0] ? '&calls=' + encodeURIComponent(rows[0].id) : '')
  const data = useResource<Evidence>(ctx.api, url)
  useEffect(() => {
    const dialog = modal.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])
  function toggle(row: { id: string; title: string }) {
    const copy = new Map(choices)
    if (copy.has(row.id)) copy.delete(row.id)
    else if (copy.size < 6) copy.set(row.id, row.title)
    setChoices(copy)
  }
  return (
    <dialog
      ref={modal}
      className={s.picker}
      aria-label="选择对比通话"
      onCancel={(e) => {
        e.preventDefault()
        close()
      }}
    >
      <div className={s.heading}>
        <h2>选择对比通话</h2>
        <button type="button" className="ghost" aria-label="关闭" onClick={close}>
          <X />
        </button>
      </div>
      <form
        className={s.search}
        onSubmit={(e) => {
          e.preventDefault()
          setQuery(search.trim())
          setOffset(0)
        }}
      >
        <input
          type="search"
          value={search}
          maxLength={100}
          placeholder="搜索通话标题或外部编号"
          aria-label="搜索通话"
          onChange={(e) => setSearch(e.target.value)}
        />
        <button>
          <Search />
          搜索
        </button>
      </form>
      <div className={s.chips}>
        {Array.from(choices).map(([id, title], i) => (
          <button type="button" onClick={() => toggle({ id, title })} key={id} aria-label={'移除 ' + title}>
            {letter(i)} · {short(title, 14)}
            <X />
          </button>
        ))}
        {!choices.size && <small>请选择 2–6 通对话。</small>}
      </div>
      <div className={s.choices}>
        {!data.data ? (
          <Pending {...data} />
        ) : data.data.items.length ? (
          data.data.items.map((row) => (
            <label key={row.id}>
              <input
                type="checkbox"
                aria-label={row.title + ' ' + row.external_id}
                checked={choices.has(row.id)}
                disabled={!choices.has(row.id) && choices.size >= 6}
                onChange={() => toggle(row)}
              />
              <span>
                <b>{row.title}</b>
                <small>
                  {row.external_id} · {row.turns} 轮 · {row.revision ? '标注 v' + row.revision : '原始转写'}
                </small>
              </span>
              {!!row.risks && <span className="badge warn">时间异常</span>}
              {!!row.wrong && <span className="badge bad">有错判</span>}
            </label>
          ))
        ) : (
          <small>未找到匹配通话，请调整关键词。</small>
        )}
      </div>
      {data.data && <Pagination offset={offset} size={size} total={data.data.total} change={setOffset} />}
      <div className={s.heading}>
        <small>已选 {choices.size} / 6 通</small>
        <div className={s.buttons}>
          <button type="button" onClick={() => setChoices(new Map())}>
            清空选择
          </button>
          <button
            type="button"
            className="primary"
            disabled={choices.size < 2 || choices.size > 6}
            onClick={() => apply(Array.from(choices.keys()))}
          >
            对比所选通话
          </button>
        </div>
      </div>
    </dialog>
  )
}

// Compare Unicode code points at the shared edges. This stays linear even
// for long turns and does not infer semantics from repeated fragments.
type Edges = { prefix: number; suffix: number }
function sharedEdges(values: string[]): Edges {
  const texts = values.map((t) => Array.from(t))
  const limit = texts.length > 1 ? Math.min(...texts.map((t) => t.length)) : 0
  let prefix = 0,
    suffix = 0
  while (prefix < limit && texts.every((t) => t[prefix] === texts[0][prefix])) prefix++
  while (
    suffix < limit - prefix &&
    texts.every((t) => t[t.length - 1 - suffix] === texts[0][texts[0].length - 1 - suffix])
  )
    suffix++
  return { prefix, suffix }
}
function Speech({ label, text, edges }: { label: string; text: string; edges: Edges }) {
  const [expanded, setExpanded] = useState(false)
  const chars = Array.from(text)
  const end = expanded ? chars.length : Math.min(chars.length, 220)
  const from = edges.prefix,
    to = chars.length - edges.suffix
  const highlight = edges.prefix + edges.suffix > 0 && to > from && from < end
  return (
    <div className={s.speech}>
      <small>{label}</small>
      <p>
        {highlight ? (
          <>
            {chars.slice(0, from).join('')}
            <mark>{chars.slice(from, Math.min(to, end)).join('')}</mark>
            {chars.slice(to, end).join('')}
          </>
        ) : (
          chars.slice(0, end).join('')
        )}
        {end < chars.length ? '…' : ''}
      </p>
      {chars.length > 220 && (
        <button type="button" className="ghost" onClick={() => setExpanded(!expanded)}>
          {expanded ? '收起原文' : '展开原文'}
        </button>
      )}
    </div>
  )
}

function EvidenceCard({
  ctx,
  row,
  edges,
  job,
  round,
  index,
  selected,
}: {
  ctx: Context
  row: Transcript
  edges: { text: Edges; reply: Edges }
  job: Task
  round: number
  index: number
  selected: boolean
}) {
  const t = row.turns[round]
  const intent = job.plan.checks.includes('intent'),
    timing = job.plan.checks.includes('timing')
  return (
    <article className={s.evidence} data-selected={selected}>
      <div className={s.name}>
        <em>{letter(index)}</em>
        <b>{row.title}</b>
      </div>
      <small>
        {row.external_id} · {row.revision ? '标注 v' + row.revision : '原始转写'}
        {t && ' · 原第 ' + t.turn + ' 轮'}
      </small>
      {t ? (
        <>
          <div className={s.tags}>
            {intent && <span className="badge">预测 · {t.intent || '未识别'}</span>}
            {timing && (
              <span className="badge gray">
                {t.response_ms === null ? '未见回复' : '响应 ' + display(t.response_ms, 'ms')}
              </span>
            )}
            {timing &&
              t.flags.map((f) => (
                <span className="badge warn" key={f}>
                  {f}
                </span>
              ))}
          </div>
          <Speech label="客户" edges={edges.text} text={t.text || '无原文'} />
          <Speech label="坐席" edges={edges.reply} text={t.reply || '未见坐席回复'} />
          {intent && (
            <small>
              人工意图 · {t.expected || '未确认'}
              {t.candidate !== null && '　候选 · ' + (t.candidate || '未识别')}
            </small>
          )}
          {!!t.followups?.length && <small>追加诉求 · {t.followups.join('、')}</small>}
          {!!t.related_turns.length && <small>关联原第 {t.related_turns.join('、')} 轮</small>}
        </>
      ) : (
        <div className={s.missing}>缺失轮次 · 本通共 {row.turns.length} 个客户轮次</div>
      )}
      <div className={s.buttons}>
        <a href={ctx.link + '/call/' + encodeURIComponent(row.id)}>
          <Headphones />
          原通话
        </a>
        {t && (
          <a href={annotation(ctx, row.id, t.turn)}>
            定位标注
            <ArrowRight />
          </a>
        )}
      </div>
    </article>
  )
}

function Aligned({ ctx, job, rows, axis }: { ctx: Context; job: Task; rows: Transcript[]; axis: Axis }) {
  const tree = useMemo(() => align(rows, axis), [rows, axis])
  const [selected, setSelected] = useState<Branch>()
  const [reveal, setReveal] = useState(0)
  const focus = selected || tree.levels[Math.max(0, tree.first)]?.[0]
  const round = focus?.round ?? 0
  const peers = tree.levels[round]
  function jump(target: number) {
    const anchor = focus?.members?.[0]
    const nodes = tree.levels[target]
    setSelected(nodes.find((n) => anchor != null && n.members?.includes(anchor)) ?? nodes[0])
    setReveal((v) => v + 1)
  }
  if (rows.length < 2)
    return <div className={s.empty}>至少需要两通对话。请调整所选通话或选择覆盖更多样本的任务。</div>
  if (!focus) return <div className={s.empty}>所选通话没有可对齐的客户发言。</div>
  const distinct = (Object.keys(axes) as Axis[]).filter((key) => {
    if (key === 'intent' && !job.plan.checks.includes('intent')) return false
    if (key === 'timing' && !job.plan.checks.includes('timing')) return false
    return new Set(rows.flatMap((r) => (r.turns[round] ? [valueOf(r.turns[round], key)] : []))).size > 1
  })
  const aligned = rows.flatMap((r) => r.turns[round] ?? [])
  const edges = {
    text: sharedEdges(aligned.map((t) => t.text)),
    reply: sharedEdges(aligned.map((t) => t.reply || '')),
  }
  const missing = rows.length - aligned.length
  return (
    <>
      <div className={s.insight}>
        <GitCompareArrows />
        <div>
          <b>{tree.first < 0 ? '所选维度没有分歧' : '首个分歧 · 第 ' + (tree.first + 1) + ' 轮'}</b>
          <small>
            按客户发言顺序对齐，共 {tree.levels.length} 轮。相同父节点下按{axes[axis]}
            分支，后续相同内容不会合并已分开的路径。
          </small>
        </div>
        {tree.first >= 0 && (
          <button type="button" onClick={() => jump(tree.first)}>
            定位首个分歧
          </button>
        )}
      </div>
      <div className={s.split}>
        <Diagram
          key={reveal}
          roots={tree.roots}
          selected={focus.id}
          choose={setSelected}
          title="对话分支"
        />
        <section className={s.side}>
          <div className={s.heading}>
            <h2>第 {round + 1} 轮对照</h2>
            <div className={s.buttons}>
              <button
                type="button"
                aria-label="上一客户轮次"
                disabled={round === 0}
                onClick={() => jump(round - 1)}
              >
                <ChevronLeft />
              </button>
              <select aria-label="对齐轮次" value={round} onChange={(e) => jump(Number(e.target.value))}>
                {tree.levels.map((_, n) => (
                  <option key={n} value={n}>
                    第 {n + 1} 轮
                  </option>
                ))}
              </select>
              <button
                type="button"
                aria-label="下一客户轮次"
                disabled={round === tree.levels.length - 1}
                onClick={() => jump(round + 1)}
              >
                <ChevronRight />
              </button>
            </div>
          </div>
          <div className={s.tags}>
            {distinct.map((key) => (
              <span key={key} className="badge warn">
                {axes[key]}不同
              </span>
            ))}
            {!!missing && <span className="badge bad">{missing} 通缺失轮次</span>}
            {!distinct.length && !missing && <span className="badge good">本轮内容与结论一致</span>}
          </div>
          <small>
            已选路径 {focus.members?.map(letter).join('、')} · {peers.length} 条路径　蓝框为当前分支的通话。
          </small>
          <div className={s.cards}>
            {rows.map((r, i) => (
              <EvidenceCard
                key={r.id + ':' + round}
                ctx={ctx}
                row={r}
                edges={edges}
                job={job}
                round={round}
                index={i}
                selected={!!focus.members?.includes(i)}
              />
            ))}
          </div>
        </section>
      </div>
    </>
  )
}

type Preferences = { selected: string[]; axis: Axis }
function Compare({
  ctx,
  job,
  prefs,
  save,
}: {
  ctx: Context
  job: Task
  prefs?: Preferences
  save: (prefs: Preferences) => void
}) {
  const selected = prefs?.selected ?? []
  const setSelected = (ids: string[]) => save({ selected: ids, axis })
  const [pick, setPick] = useState(false)
  const axis = prefs?.axis ?? (job.plan.checks.includes('intent') ? 'intent' : 'reply')
  const setAxis = (axis: Axis) => save({ selected, axis })
  const available = (Object.keys(axes) as Axis[]).filter(
    (key) => (key !== 'intent' && key !== 'timing') || job.plan.checks.includes(key),
  )
  const url =
    taskPath(ctx, job.id) +
    '/tree?limit=12' +
    (selected.length ? '&calls=' + selected.map(encodeURIComponent).join(',') : '')
  const result = useResource<Evidence>(ctx.api, url)
  if (!result.data)
    return (
      <div className="panel">
        <Pending {...result} />
        {result.error && selected.length > 0 && (
          <button type="button" onClick={() => setSelected([])}>
            恢复默认选择
          </button>
        )}
      </div>
    )
  const { data } = result
  const rows = selected.length
    ? selected.flatMap((id) => data.selected.filter((row) => row.id === id))
    : data.selected
  return (
    <section className={'panel ' + s.stack}>
      <div className={s.heading}>
        <h2>
          <GitCompareArrows />
          对比通话{' '}
          <small>
            已选 {rows.length} / {data.total} 通
          </small>
        </h2>
        <div className={s.buttons}>
          <label className={s.axis}>
            <ListFilter />
            分支维度
            <select aria-label="分支维度" value={axis} onChange={(e) => setAxis(e.target.value as Axis)}>
              {available.map((key) => (
                <option key={key} value={key}>
                  {axes[key]}
                </option>
              ))}
            </select>
          </label>
          <button type="button" onClick={() => setPick(true)}>
            选择通话
          </button>
        </div>
      </div>
      <div className={s.chips}>
        {rows.map((row, i) => (
          <span key={row.id}>
            <em>{letter(i)}</em>
            {row.title}
            <small>{row.turns.length} 轮</small>
          </span>
        ))}
      </div>
      <Aligned
        key={axis + ':' + rows.map((r) => r.id).join(',')}
        ctx={ctx}
        job={job}
        axis={axis}
        rows={rows}
      />
      {pick && (
        <Picker
          ctx={ctx}
          job={job}
          rows={rows}
          close={() => setPick(false)}
          apply={(ids) => {
            setSelected(ids)
            setPick(false)
          }}
        />
      )}
    </section>
  )
}

function lineage(tasks: Task[]) {
  const nodes = new Map<string, Branch>()
  for (const job of tasks) {
    nodes.set(job.id, {
      id: job.id,
      label: labelFor(job),
      title: job.name,
      caption:
        statuses[job.status] +
        ' · ' +
        time(job.created_at) +
        ' · ' +
        job.id.slice(-5) +
        (job.summary ? ' · 修复 ' + job.summary.fixed + ' / 退化 ' + job.summary.regressed : ''),
      children: [],
    })
  }
  const roots: Branch[] = []
  for (const job of tasks) {
    const branch = nodes.get(job.id)!
    const parent = job.parent_id && nodes.get(job.parent_id)
    if (parent && parent !== branch) parent.children.push(branch)
    else roots.push(branch)
  }
  return roots
}

function Progression({ task }: { task: Task }) {
  const stats = task.summary
  const hasCandidate =
    !!task.plan.candidate || !!task.suggested_rules?.length || stats?.candidate_accuracy != null
  const hasIntent = task.plan.checks.includes('intent')
  const options = task.suggested_rules ?? task.plan.candidate
  return (
    <>
      <div className={s.flow} aria-label="优化过程">
        <div>
          <small>
            {task.baseline_source === 'parent_candidate' ? '父任务候选' : '原规则 v' + task.rule_version}
          </small>
          <b>
            {hasIntent && stats
              ? display(stats.accuracy, '%')
              : hasIntent
                ? isActive(task)
                  ? '等待评测'
                  : '未产生结果'
                : '未评测意图'}
          </b>
          <small>{stats && hasIntent ? '人工确认 ' + stats.known + ' 轮' : '冻结时基线'}</small>
        </div>
        <ArrowRight />
        <div>
          <small>{task.plan.auto_optimize ? 'AI 候选' : '候选规则'}</small>
          <b>
            {hasCandidate
              ? stats
                ? display(stats.candidate_accuracy, '%')
                : isActive(task)
                  ? '等待对照'
                  : '未产生结果'
              : isActive(task) && task.plan.auto_optimize
                ? '搜索中'
                : '无候选'}
          </b>
          <small>
            {options?.length
              ? options.length + ' 条规则 · 未发布'
              : task.plan.auto_optimize
                ? '仅沙盒搜索'
                : '未指定候选'}
          </small>
        </div>
        <ArrowRight />
        <div data-regressed={!!stats?.regressed}>
          <small>全量对照</small>
          <b>
            {stats && hasCandidate
              ? stats.fixed + ' 修复 · ' + stats.regressed + ' 退化'
              : isActive(task)
                ? '待完成'
                : '无对照'}
          </b>
          <small>
            {stats ? '本次 ' + stats.calls + ' 通 · ' + stats.turns + ' 轮' : statuses[task.status]}
          </small>
        </div>
      </div>
      {task.status === 'completed' && hasIntent && stats && stats.known < task.plan.min_labeled && (
        <div className={s.alert}>
          已标注 {stats.known} 轮，最低要求 {task.plan.min_labeled}{' '}
          轮。当前准确率仅供复核，不能据此判定通过。
        </div>
      )}
      {task.optimization && (
        <p className={s.note}>
          {stats && task.suggested_rules?.length
            ? '已在沙盒内搜索规则优先级和关键词归属，并对本次全部样本完成候选对照。'
            : task.optimization}
        </p>
      )}
      {options?.length ? (
        <details className={s.rules}>
          <summary>查看候选规则 · {options.length} 条</summary>
          {options.map((row) => (
            <div key={row.intent}>
              <b>{row.intent}</b>
              <span>{row.keywords.join('、')}</span>
            </div>
          ))}
        </details>
      ) : null}
    </>
  )
}

function Changes({ ctx, task }: { ctx: Context; task: Task }) {
  const [filter, setFilter] = useState<Change['effect'] | 'all'>('all')
  const [offset, setOffset] = useState(0)
  const result = useResource<Evidence>(ctx.api, taskPath(ctx, task.id) + '/tree?limit=1')
  if (!result.data) return <Pending {...result} />
  const { changes, changed_total } = result.data
  const visible = changes.filter((c) => filter === 'all' || c.effect === filter)
  const compare =
    !!task.plan.candidate || !!task.suggested_rules?.length || task.summary?.candidate_accuracy != null
  return (
    <section className={s.stack}>
      <div className={s.heading}>
        <b>变异轮次 · {changed_total} 轮</b>
        {!!changes.length && (
          <select
            aria-label="筛选变异轮次"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value as typeof filter)
              setOffset(0)
            }}
          >
            <option value="all">全部变异</option>
            {Object.entries(effects).map(([k, v]) => (
              <option value={k} key={k}>
                {v}
              </option>
            ))}
          </select>
        )}
      </div>
      {changed_total > changes.length && (
        <small>
          这里只列前 {changes.length} 个变异轮次，筛选作用于当前明细。完整结果可在任务详情查看。
        </small>
      )}
      {!visible.length ? (
        <div className={s.empty}>
          {!compare
            ? '本次没有候选规则，可从此任务发起新一轮沙盒优化。'
            : changes.length
              ? '没有符合筛选的轮次。'
              : '候选规则未改变任何客户轮次的预测。'}
        </div>
      ) : (
        visible.slice(offset, offset + 10).map((c) => (
          <div className={s.change} key={c.id + '-' + c.turn}>
            <div className={s.heading}>
              <b>
                {c.title} · 第 {c.turn} 轮
              </b>
              <span
                className={
                  'badge ' + (c.effect === 'fixed' ? 'good' : c.effect === 'regressed' ? 'bad' : 'warn')
                }
              >
                {c.effect === 'changed' ? (c.expected ? '仍错判' : '待确认') : effects[c.effect]}
              </span>
            </div>
            <div className={s.tags}>
              <span>原预测 · {c.before || '未识别'}</span>
              <ArrowRight />
              <span>候选 · {c.after || '未识别'}</span>
            </div>
            <div className={s.heading}>
              <small>人工意图 · {c.expected || '未确认，无法判定优劣'}</small>
              <div className={s.buttons}>
                <a href={ctx.link + '/call/' + encodeURIComponent(c.id)}>原通话</a>
                <a href={annotation(ctx, c.id, c.turn)}>
                  定位标注
                  <ArrowRight />
                </a>
              </div>
            </div>
          </div>
        ))
      )}
      <Pagination offset={offset} size={10} total={visible.length} change={setOffset} />
    </section>
  )
}

function OptimizeAction({ ctx, task }: { ctx: Context; task: Task }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const operation = useRef('')
  const inFlight = useRef(false)
  const mounted = useRef<HTMLButtonElement>(null)
  async function run() {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    try {
      operation.current ||= crypto.randomUUID()
      const answer = await ctx.api<Task>(taskPath(ctx, task.id) + '/optimize', {
        method: 'POST',
        body: { operation: operation.current },
      })
      if (mounted.current) {
        ctx.toast('已新建沙盒优化分支。', 'success')
        ctx.go(ctx.link.slice(1) + '/tree/' + encodeURIComponent(answer.id))
      }
    } catch (err) {
      setError(describe(err))
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }
  return (
    <div className={s.optimize}>
      <div className={s.heading}>
        <small>
          {task.suggested_rules?.length || task.plan.candidate?.length
            ? '沿用本任务候选规则'
            : task.baseline_source === 'parent_candidate'
              ? '沿用父任务候选'
              : '使用当前生效规则'}
          ，按最新可见样本重新对照。不会发布规则或发送通知。
        </small>
        <button type="button" ref={mounted} className="primary" disabled={busy} onClick={run}>
          <Sparkles />
          {busy ? '正在创建…' : '一键再优化'}
        </button>
      </div>
      {error && (
        <p role="alert" className={s.error}>
          {error}
        </p>
      )}
    </div>
  )
}

function Optimize({
  ctx,
  task,
  tasks,
  choose,
}: {
  ctx: Context
  task: Task
  tasks: Task[]
  choose: (id: string) => void
}) {
  const roots = useMemo(() => lineage(tasks), [tasks])
  return (
    <section className={'panel ' + s.stack}>
      <div className={s.heading}>
        <h2>
          <GitBranch />
          任务谱系 <small>{tasks.length} 个任务</small>
        </h2>
        <small>按任务父子关系展开，最多显示最近 200 个可见任务。</small>
      </div>
      <div className={s.split}>
        <Diagram roots={roots} selected={task.id} choose={(n) => choose(n.id)} title="评测与优化分支" />
        <section className={s.side}>
          <div className={s.heading}>
            <h2>
              {task.name}
              <span
                className={
                  'badge ' +
                  (task.status === 'completed' ? 'good' : task.status === 'failed' ? 'bad' : 'gray')
                }
              >
                {statuses[task.status]}
              </span>
              {task.verdict && (
                <span
                  className={
                    'badge ' + (task.verdict === 'fail' ? 'bad' : task.verdict === 'pass' ? 'good' : 'warn')
                  }
                >
                  {{ pass: '评测通过', fail: '评测未通过', unknown: '证据不足' }[task.verdict]}
                </span>
              )}
            </h2>
            <a href={taskLink(ctx, task.id)}>
              任务详情
              <ArrowRight />
            </a>
          </div>
          <small>
            {time(task.created_at)} · {task.id}
          </small>
          {task.stale && (
            <div className={s.alert}>
              <Clock3 />
              当前样本或规则已变更。新任务将使用最新快照。
            </div>
          )}
          <Progression task={task} />
          {isActive(task) ? (
            <div className={s.note} role="status">
              <LoaderCircle className="spin" />
              任务执行中，结果会自动更新。
            </div>
          ) : task.status === 'completed' ? (
            // These two are siblings in one children array, so their keys must
            // differ: equal keys let React keep both mounted across a task
            // change and leave the previous task's button on screen.
            <OptimizeAction key={'optimize:' + task.id} ctx={ctx} task={task} />
          ) : (
            <small>请先在任务详情中重试，完成评测后即可发起下一轮优化。</small>
          )}
          {task.status === 'completed' ? (
            <Changes key={'changes:' + task.id} ctx={ctx} task={task} />
          ) : task.status === 'failed' ? (
            <p className={s.error}>{task.error || '本轮运行失败，请查看任务详情。'}</p>
          ) : null}
        </section>
      </div>
    </section>
  )
}

function Explorer({ ctx, tasks, job }: { ctx: Context; tasks: Task[]; job: Task }) {
  const [focus, setFocus] = useState(job.id)
  const [preferences, setPreferences] = useState<Record<string, Preferences>>({})
  const [mode, setMode] = useState<'compare' | 'optimize'>(
    job.status !== 'completed' || (job.parent_id && job.plan.auto_optimize) ? 'optimize' : 'compare',
  )
  const current = tasks.find((t) => t.id === focus) ?? job
  const completed = tasks.filter((t) => t.status === 'completed')
  const compare = current.status === 'completed' ? current : completed[0]
  return (
    <>
      <div className={s.heading}>
        <div className={s.tabs} aria-label="树图视图">
          <button type="button" aria-pressed={mode === 'compare'} onClick={() => setMode('compare')}>
            <GitCompareArrows />
            多轮对比
          </button>
          <button type="button" aria-pressed={mode === 'optimize'} onClick={() => setMode('optimize')}>
            <GitBranch />
            优化分支
          </button>
        </div>
        {mode === 'compare' && compare && (
          <div className={s.buttons}>
            <select
              aria-label="选择已完成任务"
              value={compare.id}
              onChange={(e) => setFocus(e.target.value)}
            >
              {completed.map((t) => (
                <option value={t.id} key={t.id}>
                  {t.name} · {time(t.created_at)} · {t.id.slice(-5)}
                </option>
              ))}
            </select>
            <a href={taskLink(ctx, compare.id)}>
              任务详情
              <ArrowRight />
            </a>
          </div>
        )}
      </div>
      {mode === 'optimize' ? (
        <Optimize ctx={ctx} task={current} tasks={tasks} choose={setFocus} />
      ) : compare ? (
        <Compare
          key={compare.id}
          ctx={ctx}
          job={compare}
          prefs={preferences[compare.id]}
          save={(p) => setPreferences((old) => ({ ...old, [compare.id]: p }))}
        />
      ) : (
        <div className={'panel ' + s.empty}>暂无已完成任务。待评测完成后可对齐通话并查看分歧。</div>
      )}
    </>
  )
}

export default function ReplayTree(ctx: Props) {
  const jobs = useMonitor(ctx.api, apiRoot(ctx) + '/tree', watchJobs)
  const { id } = ctx
  const list = jobs.data?.tasks
  const fallback = useResource<{ task: Task }>(
    ctx.api,
    id && list && !list.some((t) => t.id === id) ? taskPath(ctx, id) + '?limit=1' : null,
  )
  const tasks = fallback.data ? [fallback.data.task, ...(list ?? [])] : (list ?? [])
  const job = id
    ? tasks.find((t) => t.id === id)
    : (tasks.find((t) => t.status === 'completed') ?? tasks[0])
  return (
    <div className={s.root}>
      <div className={s.heading}>
        <a href={ctx.link + '/replay'}>
          <ArrowLeft />
          全部回放任务
        </a>
        <button
          type="button"
          className="ghost"
          onClick={() => {
            jobs.reload()
            fallback.reload()
          }}
        >
          <RefreshCw />
          刷新树图
        </button>
      </div>
      {jobs.error && jobs.data && (
        <p role="alert" className={s.error}>
          {jobs.error}
        </p>
      )}
      {!list ? (
        <Pending {...jobs} />
      ) : id && !job ? (
        <Pending {...fallback} />
      ) : !job ? (
        <section className={'panel ' + s.empty}>
          <GitBranch />
          <b>暂无可对比的回放任务</b>
          <p>运行一次包含多通对话的评测后，即可对齐轮次、追溯分歧并创建新的优化分支。</p>
          <a className="btn primary" href={ctx.link + '/replay'}>
            前往回放任务
            <ArrowRight />
          </a>
        </section>
      ) : (
        <Explorer key={job.id} job={job} tasks={tasks} ctx={ctx} />
      )}
    </div>
  )
}
