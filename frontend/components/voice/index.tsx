'use client'
import dynamic from 'next/dynamic'
import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  AudioLines,
  BookOpen,
  CheckCircle2,
  CircleAlert,
  Clock3,
  ChevronRight,
  Download,
  FileSignature,
  Headphones,
  ListFilter,
  Plus,
  Search,
  ShieldCheck,
  Star,
  Upload,
} from 'lucide-react'
import type { WorkspaceProps } from '../../lib/types'
import { describe } from '../../lib/api'
import { PageHeader } from '../ui/PageHeader'
import { Pending, useResource } from '../evidence/shared'
import { ContractForm, ContractView } from './Contract'
import {
  base,
  route,
  display,
  target,
  tone,
  result,
  type DemoKind,
  type Issue,
  type Projects,
  type Contract,
  type Board,
  type Context,
  type Metric,
} from './model'
import { Cycles, IntentLab, Quality } from './Review'
import s from './Voice.module.css'
const Replay = dynamic(() => import('./Replay'))
const ReplayTree = dynamic(() => import('./ReplayTree'))
const SharedReplay = dynamic(() => import('./SharedReplay'))
const ReplayAssistant = dynamic(() => import('./ReplayAssistant'))
const Progress = dynamic(() => import('./Progress'))
const Flows = dynamic(() => import('./Flows'))
const Work = dynamic(() => import('./Work'))
const ImportCall = dynamic(() => import('./Calls').then((x) => x.ImportCall))
const CallDetail = dynamic(() => import('./Calls').then((x) => x.CallDetail))
const Annotate = dynamic(() => import('./Annotate'))
const Assessments = dynamic(() => import('./Assessments'))
type Call = {
  id: string
  title: string
  external_id: string
  started_at: string
  audio_available: boolean
  duration_ms: number
  response_ms: number | null
  silence_ms: number
  interruptions: number
  revision: number
  intents: string[]
  tags: string[]
  issues: Issue[]
  risks: number
  signal: 'ok' | 'unknown' | 'miss'
  resolved: number | null
  transferred: number | null
}
const tabs = [
  ['', '通话与质检'],
  ['replay', '评测任务'],
  ['assessments', 'TTS 与 Agent 评测'],
  ['tree', '变异点树'],
  ['assistant', '智能助手'],
  ['progress', '意图迭代'],
  ['flows', '处理流程'],
  ['intents', '意图评测与调优'],
  ['cycles', '整改复测'],
  ['contract', '合同与口径'],
]

const issueNames = {
  late: '响应超时',
  silence: '长静默',
  overlap: '坐席抢话',
  unanswered: '未见回复',
} as const
const quickFilters = { all: '全部', risk: '时间异常', ...issueNames, unlabeled: '待标注' } as const
const demoNames = { service: '智能客服', qa: '智能质检' }

function SignalArtwork({ service }: { service: boolean }) {
  return (
    <svg
      className={s.signal}
      viewBox="0 0 260 88"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeLinecap="round"
    >
      {service
        ? Array.from({ length: 15 }, (_, i) => (
            <path
              key={i}
              d={`M2 ${42 + i * 0.4} C55 ${46 - i * 1.5} 65 ${6 + i * 6} 99 44 S145 ${103 - i * 7} 175 44 S216 ${5 + i * 5} 258 44`}
              strokeWidth="1.3"
            />
          ))
        : Array.from({ length: 43 }, (_, i) => {
            const peak = (center: number, width: number) => Math.max(0, 1 - Math.abs(i - center) / width)
            const height =
              (3 + 16 * peak(9, 7) + 35 * peak(23, 9) + 21 * peak(35, 6)) * (i % 3 === 0 ? 0.62 : 1)
            return <path key={i} d={`M${4 + i * 6} ${44 - height} v${2 * height}`} strokeWidth="2.5" />
          })}
    </svg>
  )
}

function Intro({
  api,
  go,
  user,
  projects,
  focus,
}: WorkspaceProps & { projects: Projects; focus?: DemoKind }) {
  const [busy, setBusy] = useState<DemoKind>()
  const [error, setError] = useState('')
  const first = focus || (user.industry === '智能质检' ? 'qa' : 'service')
  const order: DemoKind[] = [first, first === 'service' ? 'qa' : 'service']
  async function demo(kind: DemoKind) {
    if (busy) return
    setBusy(kind)
    setError('')
    try {
      const p = await api<Contract>(base + (kind === 'qa' ? '/demo/qa' : '/demo'), {
        method: 'POST',
        body: {},
      })
      go(route(p))
    } catch (e) {
      setError(describe(e))
    } finally {
      setBusy(undefined)
    }
  }
  return (
    <div className={s.stack}>
      <PageHeader
        title="语音客服与智能质检"
        description="选择合成通话练习，或为自己的项目配置合同目标。"
        inGrid
        actions={
          <a className="btn primary" href="#voice/new">
            <Plus size={16} />
            新建语音项目
          </a>
        }
      />
      <div className={s.two}>
        {order.map((kind) => {
          const service = kind === 'service'
          const existing = projects.items.find((p) => p.demo_kind === kind)
          const Icon = service ? Headphones : ShieldCheck
          return (
            <section key={kind} className={s.welcome} data-scene={kind}>
              <SignalArtwork service={service} />
              <div className={s.heroIcon}>
                <Icon size={26} />
              </div>
              <h2>{demoNames[kind]}</h2>
              <p>
                {service
                  ? '核对咨询、退费、投诉与回访改期，追踪客户诉求、转人工记录和解决回执。'
                  : '逐轮复核响应超时、长静默、抢话和未回复，比较首响与后续轮次的服务表现。'}
              </p>
              <small>
                {service
                  ? '6 通合成录音 · ' + (user.mode === 'io' ? '按会话评估首响' : '目标为自主解决率 ≥ 80%')
                  : '8 通合成对话 · 4 通录音 · 首响 P95 ≤ 1,500 ms'}
              </small>
              {existing ? (
                <a className="btn" href={'#' + route(existing)}>
                  打开{demoNames[kind]}演示
                  <ArrowRight size={16} />
                </a>
              ) : (
                <button
                  className={first === kind ? 'primary' : ''}
                  disabled={!!busy}
                  onClick={() => demo(kind)}
                >
                  {busy === kind ? '正在载入…' : '载入' + demoNames[kind] + '演示'}
                  <ArrowRight size={16} />
                </button>
              )}
            </section>
          )
        })}
      </div>
      <small>
        首次载入会在当前工作区创建独立演示项目。合同、通话和预置复核均为模拟数据，处理流程默认未启用。
      </small>
      {error && (
        <p className="err" role="alert">
          {error}
        </p>
      )}
      {projects.items.length > 0 && (
        <a href={'#' + route(projects.items[0])}>
          <ArrowLeft size={15} />
          返回已有项目
        </a>
      )}
      <div className={s.steps}>
        {(
          [
            [FileSignature, '关联合同目标', '确定北极星、验收门槛和考核期，保留合同版本。'],
            [AudioLines, '校核音轨和转写', '切分选段，修正文字和发言角色，关联跨轮意图。'],
            [ShieldCheck, '评测和调优', '按意图和时间异常筛选通话，回放规则并观察后续结果。'],
          ] as const
        ).map(([Icon, name, desc]) => (
          <section key={name}>
            <h2>
              <Icon />
              {name}
            </h2>
            <p>{desc}</p>
          </section>
        ))}
      </div>
    </div>
  )
}

function North({ board, link }: Context) {
  const { contract, report } = board
  const m = report.north_star
  const gap = m.gap && m.gap < 0.01 ? '不足 0.01' : display(m.gap)
  const progress = (item: Metric) =>
    Math.max(
      0,
      Math.min(
        100,
        (100 * (item.value ?? 0)) /
          (item.unit === '%' ? 100 : Math.max(item.threshold * 1.3, item.value ?? 0, 1)),
      ),
    )
  return (
    <div className={s.summary}>
      <section className={s.north}>
        <div className={s.spread}>
          <span className={s.eyebrow}>
            <Star size={15} />
            北极星目标
          </span>
          <span className={tone(m.status)}>{result(m.status)}</span>
        </div>
        <h2>{m.label}</h2>
        <div className={s.value}>
          {display(m.value, m.unit)}
          <span>目标 {target(m)}</span>
        </div>
        <div className={s.gauge} aria-hidden>
          <span style={{ width: progress(m) + '%' }} />
          <b style={{ left: progress({ ...m, value: m.threshold }) + '%' }} />
        </div>
        <div className={s.spread}>
          <span>
            {m.status === 'unknown'
              ? '尚未满足证据门槛'
              : m.status === 'pass'
                ? '本项达到合同目标'
                : '还差 ' + gap + (m.unit === '%' ? ' 个百分点' : ' ms')}
          </span>
          <small>
            可判 {m.known} / {m.total} 通
          </small>
        </div>
        <p>{m.definition}</p>
      </section>
      <section className={'panel ' + s.guards}>
        <div className={s.spread}>
          <h2>
            <ShieldCheck />
            合同护栏
          </h2>
          <a href={link + '/contract'}>
            核对条款 <ChevronRight size={14} />
          </a>
        </div>
        {report.guards.map((g) => (
          <div className={s.guard} key={g.key}>
            <span>
              {g.label}
              <small>
                可判 {g.known}/{g.total}
              </small>
            </span>
            <b>{display(g.value, g.unit)}</b>
            <small>{target(g)}</small>
            <span className={tone(g.status)}>{result(g.status)}</span>
          </div>
        ))}
        {!report.guards.length && <p>本版合同只考核北极星指标。</p>}
        <small>
          各项至少 {contract.min_calls} 通可判，覆盖率至少 {contract.min_coverage}
          %。按本版合同全部通话统计。
        </small>
      </section>
    </div>
  )
}
type IntentGroup = { intent: string | null; total: number; miss: number; unknown: number; risk: number }
const signals: Record<string, [string, string]> = {
  autonomous_rate: ['自主解决', '未自主解决'],
  resolution_rate: ['已解决', '未解决'],
  transfer_rate: ['未转人工', '已转人工'],
  interruption_rate: ['无抢话', '有抢话'],
  response_p95_ms: ['首响限内', '首响超时'],
  silence_p95_ms: ['静默限内', '静默超时'],
}
function Listing({ api, path, board, link }: Context) {
  const [scope, setScope] = useState('all')
  const [metric, setMetric] = useState(board.report.north_star.key)
  const [intent, setIntent] = useState('')
  const [query, setQuery] = useState({ q: '', tag: '' })
  const [offset, setOffset] = useState(0)
  const info = useResource<{ items: IntentGroup[] }>(api, path + '/intent-breakdown?metric=' + metric)
  const filters = useRef<HTMLFormElement>(null)
  const [ok, bad] = signals[metric]
  const groups = info.data?.items ?? []
  function drill(group: IntentGroup, area: string) {
    const form = filters.current
    if (form) {
      for (const field of form.querySelectorAll('input')) field.value = ''
    }
    setQuery({ q: '', tag: '' })
    setIntent(group.intent ?? ' ')
    setScope(area)
    setOffset(0)
    form?.scrollIntoView({ block: 'start' })
  }
  const params = new URLSearchParams({
    ...query,
    scope,
    metric,
    intent: intent.trim(),
    unmatched: String(intent === ' '),
    offset: String(offset),
    limit: '25',
  })
  const page = useResource<{ items: Call[]; total: number }>(api, path + '/calls?' + params)
  const m = [board.report.north_star, ...board.report.guards].find((x) => x.key === metric)!
  const data = page.data
  return (
    <section className={'panel ' + s.stack}>
      <div className={s.spread}>
        <h2>
          <Headphones />
          通话明细 {data && <small>共 {data.total} 通</small>}
        </h2>
        <div className="row">
          <a href={link + '/intents'}>
            调优意图规则 <ArrowRight size={14} />
          </a>
        </div>
      </div>
      {board.quality_counts && (
        <div className={s.stack}>
          <div className={s.chips} role="group" aria-label="按时间质检结果筛选">
            {(Object.keys(quickFilters) as (keyof typeof quickFilters)[]).map((key) => (
              <button
                key={key}
                aria-pressed={scope === key}
                onClick={() => {
                  setScope(key)
                  setIntent('')
                  setOffset(0)
                  for (const field of filters.current?.querySelectorAll('input') ?? []) field.value = ''
                  setQuery({ q: '', tag: '' })
                }}
              >
                {quickFilters[key]} <strong>{board.quality_counts[key]}</strong>
              </button>
            ))}
          </div>
          <small>
            按整版合同统计通话数。每通可有多类异常，响应超时检查所有客户轮次。点击数字可重置其他筛选。
          </small>
        </div>
      )}
      {!!groups.length && (
        <details className={s.breakdown}>
          <summary>
            按意图追查{m.label} · {groups.length} 组
          </summary>
          <small>
            按整版合同统计。每通电话在同一意图内只算一次，不同意图间可能重叠。点击数字会重置搜索条件并筛选明细。
          </small>
          {groups.map((group) => {
            const title = group.intent ?? '未命中意图'
            return (
              <div className={s.bucket} key={group.intent ?? ' '}>
                <strong>{title}</strong>
                {(
                  [
                    ['all', '全部', group.total],
                    ['miss', bad, group.miss],
                    ['unknown', '缺证', group.unknown],
                    ['risk', '时间异常', group.risk],
                  ] as const
                ).map(([key, label, count]) => (
                  <button
                    key={key}
                    className="ghost"
                    disabled={!count}
                    aria-label={title + ' · ' + label + ' ' + count + ' 通'}
                    onClick={() => drill(group, key)}
                  >
                    {label} <b>{count}</b>
                  </button>
                ))}
              </div>
            )
          })}
        </details>
      )}
      <form
        ref={filters}
        className={s.filters}
        onSubmit={(e) => {
          e.preventDefault()
          const f = new FormData(e.currentTarget)
          setQuery({ q: String(f.get('q')), tag: String(f.get('tag')).trim() })
          setOffset(0)
        }}
      >
        <label>
          <ListFilter size={14} />
          筛选指标
          <select
            aria-label="筛选指标"
            value={metric}
            onChange={(e) => {
              setMetric(e.target.value)
              setOffset(0)
            }}
          >
            {[board.report.north_star, ...board.report.guards].map((g) => (
              <option key={g.key} value={g.key}>
                {g.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          质检范围
          <select
            value={scope}
            onChange={(e) => {
              setScope(e.target.value)
              setOffset(0)
            }}
          >
            <option value="all">全部通话</option>
            <option value="miss">指标不利通话</option>
            <option value="unknown">指标缺证</option>
            <option value="risk">时间质检异常</option>
            {Object.entries(issueNames).map(([key, name]) => (
              <option key={key} value={key}>
                {name}
              </option>
            ))}
            <option value="unlabeled">尚未标注</option>
          </select>
        </label>
        <label>
          机器意图
          <select
            value={intent}
            onChange={(e) => {
              setIntent(e.target.value)
              setOffset(0)
            }}
          >
            <option value="">全部意图</option>
            {groups.map(({ intent: x }) => (
              <option key={x ?? ' '} value={x ?? ' '}>
                {x ?? '未命中意图'}
              </option>
            ))}
          </select>
        </label>
        <label>
          对话或片段标签
          <input name="tag" placeholder="精确标签" maxLength={40} />
        </label>
        <label>
          查找通话
          <input name="q" placeholder="标题或通话编号" maxLength={100} />
        </label>
        <button type="submit">
          <Search size={15} />
          筛选
        </button>
      </form>
      {info.error && <p className="err">{info.error}</p>}
      <small>
        按{m.label}标出{m.unit === 'ms' ? '超过目标时长' : '拉低达标表现'}
        的单通记录。筛选不会改变上方合同分母。
      </small>
      {!data ? (
        <Pending {...page} />
      ) : !data.items.length ? (
        <div className={s.empty}>
          {!board.report.total ? '本版合同还没有通话。导入通话后会自动评测。' : '没有符合当前条件的通话。'}
        </div>
      ) : (
        <>
          <div className="table-wrap">
            <table className={s.table}>
              <thead>
                <tr>
                  <th>通话 / 编号</th>
                  <th>机器意图</th>
                  <th>首响 / 静默</th>
                  <th>所选指标</th>
                  <th>时间质检</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <a className={s.call} href={link + '/call/' + c.id}>
                        {!!c.audio_available && <AudioLines size={16} aria-hidden />}
                        {c.title}
                      </a>
                      <small>
                        {c.external_id} · {display(Math.round(c.duration_ms / 100) / 10)} 秒 ·{' '}
                        {c.revision ? '标注 v' + c.revision : '待标注'}
                      </small>
                      {c.tags.length > 0 && <small>{c.tags.join(' · ')}</small>}
                    </td>
                    <td data-title="机器意图">{c.intents.join('、') || '未命中'}</td>
                    <td data-title="首响 / 静默">
                      {display(c.response_ms, 'ms')}
                      <small>{display(c.silence_ms, 'ms')}</small>
                    </td>
                    <td data-title="所选指标">
                      <span className={'badge ' + { ok: 'good', unknown: 'gray', miss: 'warn' }[c.signal]}>
                        {{ ok, unknown: '缺证', miss: bad }[c.signal]}
                      </span>
                    </td>
                    <td data-title="时间质检">
                      <a href={link + '/quality/' + c.id} className={c.risks ? s.risk : s.good}>
                        {c.risks ? c.risks + ' 项异常' : '通过'}
                      </a>
                      {!!c.issues?.length && (
                        <small>{c.issues.map((issue) => issueNames[issue]).join(' · ')}</small>
                      )}
                    </td>
                    <td>
                      <div className={s.actions}>
                        <a href={link + '/annotate/' + c.id}>标注</a>
                        <a href={link + '/quality/' + c.id}>评测</a>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {data.total > 25 && (
            <div className="row">
              <button disabled={!offset} onClick={() => setOffset(offset - 25)}>
                上一页
              </button>
              <span>
                {offset + 1}–{offset + data.items.length} / {data.total}
              </span>
              <button disabled={offset + 25 >= data.total} onClick={() => setOffset(offset + 25)}>
                下一页
              </button>
            </div>
          )}
        </>
      )}
    </section>
  )
}
function exportReport(board: Board) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(board, null, 2)], { type: 'application/json' }))
  const a = document.createElement('a')
  a.href = url
  a.download = 'FDG-' + board.contract.project_id + '-v' + board.contract.version + '.json'
  a.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 2000)
}
function Project(
  props: WorkspaceProps & {
    projects: Projects
    projectId: string
    version: number
    tab: string
    id: string
  },
) {
  const { api, go, session, projects, projectId, version, tab, id } = props
  const path = base + '/' + encodeURIComponent(projectId) + '/contracts/' + version
  const response = useResource<Board>(api, path)
  const projectTabs = useRef<HTMLElement>(null)
  useEffect(() => {
    const strip = projectTabs.current
    const active = strip?.querySelector('a[aria-current]')
    if (tab !== 'assessments' || !strip || !active || strip.scrollWidth <= strip.clientWidth) return
    const frame = strip.getBoundingClientRect()
    const item = active.getBoundingClientRect()
    strip.scrollLeft += item.left + item.width / 2 - (frame.left + frame.width / 2)
  }, [tab, response.data])
  if (!response.data)
    return (
      <>
        <a href="#voice" className={s.back}>
          返回项目列表
        </a>
        <Pending {...response} />
      </>
    )
  const board = response.data,
    c = board.contract
  const link = '#' + route(c)
  const context = { ...props, board, path, link }
  let initialIntent = ''
  try {
    initialIntent = decodeURIComponent(id)
  } catch {
    return (
      <p className="err" role="alert">
        无效的意图链接。<a href={link}>返回合同</a>
      </p>
    )
  }
  if (tab === 'revise') return <ContractForm {...props} old={c} />
  const heading: Record<string, string> = {
    import: '导入通话',
    call: '通话回放',
    annotate: '音轨标注与质检',
    quality: '通话质检报告',
  }
  if (heading[tab])
    return (
      <div className={s.stack}>
        <div className={s.spread}>
          <div>
            <a className={s.back} href={link}>
              <ArrowLeft size={15} />
              {c.name} · {c.contract_no} · v{version}
            </a>
            <h1>{heading[tab]}</h1>
          </div>
          <a href={link + '/contract'}>
            <BookOpen size={15} />
            合同目标
          </a>
        </div>
        {tab === 'import' && !!c.demo && (
          <div className="wb-callout warn">
            当前为演示项目。请仅导入测试通话，真实业务请先<a href="#voice/new">新建语音项目</a>。
          </div>
        )}
        {tab === 'import' ? (
          <ImportCall {...{ api, go, projectId, version }} mode={session.user.mode} />
        ) : tab === 'call' ? (
          <CallDetail {...{ api, go, projectId, version, id, session }} />
        ) : tab === 'annotate' ? (
          <Annotate {...props} />
        ) : (
          <Quality {...context} id={id} />
        )}
      </div>
    )
  return (
    <div className={s.stack}>
      <div className={s.spread}>
        <div>
          <h1>{c.demo_kind ? demoNames[c.demo_kind] : '语音客服'}</h1>
          <p>
            {c.name} ·{' '}
            <span className={s.dateRange}>
              {c.start_date} 至 {c.end_date}
            </span>
          </p>
        </div>
        <div className={'row ' + s.projectActions}>
          <a className="btn" href="#voice/new">
            <Plus size={15} />
            新建语音项目
          </a>
          <button onClick={() => exportReport(board)}>
            <Download size={15} />
            导出指标
          </button>
          <a className="btn primary" href={link + '/import'}>
            <Upload size={15} />
            导入通话
          </a>
        </div>
      </div>
      <div className={s.context}>
        <div className="row">
          <select
            aria-label="切换语音项目"
            value={projectId}
            onChange={(e) => go(route(projects.items.find((p) => p.project_id === e.target.value)!))}
          >
            {projects.items.map((p) => (
              <option key={p.project_id} value={p.project_id}>
                {p.demo ? '演示 · ' : ''}
                {p.name}
              </option>
            ))}
          </select>
          <select
            aria-label="切换合同版本"
            value={version}
            onChange={(e) => go('voice/' + projectId + '/' + e.target.value)}
          >
            {board.versions.map((v) => (
              <option key={v.version} value={v.version}>
                {v.contract_no} · v{v.version}
              </option>
            ))}
          </select>
          {!!c.demo && <span className="badge warn">演示项目 · 合成样本</span>}
          {!!c.demo && (
            <a href={'#voice/demo/' + (c.demo_kind === 'qa' ? 'service' : 'qa')}>
              {c.demo_kind === 'qa' ? '智能客服演示' : '智能质检演示'} <ArrowRight size={14} />
            </a>
          )}
        </div>
        <span className={tone(board.report.verdict)}>
          {board.report.verdict === 'pass' ? (
            <CheckCircle2 size={14} />
          ) : board.report.verdict === 'fail' ? (
            <CircleAlert size={14} />
          ) : (
            <Clock3 size={14} />
          )}
          合同指标{result(board.report.verdict)}
        </span>
      </div>
      {!['flows', 'progress', 'work', 'replay', 'assistant', 'tree', 'assessments'].includes(tab) && (
        <North {...context} />
      )}
      <nav
        className={[
          s.tabs,
          session.user.mode === 'full' && s.deliveryTabs,
          tab === 'assessments' && s.assessmentTabs,
        ]
          .filter(Boolean)
          .join(' ')}
        aria-label="语音项目视图"
        ref={projectTabs}
      >
        {tabs.map(([key, name]) => (
          <a
            key={key}
            href={link + (key ? '/' + key : '')}
            aria-current={key === (tab === 'work' ? 'flows' : tab) ? 'page' : undefined}
          >
            {name}
          </a>
        ))}
        {session.user.mode === 'full' && (
          <>
            <a href={'#delivery/new/' + encodeURIComponent(projectId) + '/' + version}>交付合同与任务</a>
            <a href={'#delivery/work/' + encodeURIComponent(projectId)}>项目复验待办</a>
          </>
        )}
      </nav>
      {tab === 'replay' ? (
        <Replay {...context} id={id} />
      ) : tab === 'assessments' ? (
        <Assessments {...context} />
      ) : tab === 'tree' ? (
        <ReplayTree {...context} id={id} />
      ) : tab === 'assistant' ? (
        <ReplayAssistant {...context} />
      ) : tab === 'flows' ? (
        <Flows {...context} initialIntent={initialIntent} />
      ) : tab === 'work' ? (
        <Work {...context} intent={initialIntent} />
      ) : tab === 'progress' ? (
        <Progress {...context} initialIntent={initialIntent} />
      ) : tab === 'contract' ? (
        <ContractView {...context} />
      ) : tab === 'cycles' ? (
        <Cycles {...context} />
      ) : tab === 'intents' ? (
        <IntentLab {...context} initialIntent={initialIntent} />
      ) : (
        <Listing {...context} />
      )}
    </div>
  )
}
export default function Voice(props: WorkspaceProps) {
  return (
    <>
      <a className={s.modelLink} href="#modeling">
        <ArrowLeft size={15} /> 返回业务建模
      </a>
      <VoiceContent {...props} />
    </>
  )
}
function VoiceContent(props: WorkspaceProps) {
  const catalog = useResource<Projects>(props.api, base)
  if (!catalog.data) return <Pending {...catalog} />
  const projects = catalog.data
  const [, pid, v, tab = '', id = ''] = props.hash.split('/')
  if (tab === 'shared' && pid && v && id)
    return (
      <div className={s.page}>
        <SharedReplay
          api={props.api}
          path={
            base +
            '/' +
            encodeURIComponent(pid) +
            '/contracts/' +
            encodeURIComponent(v) +
            '/replays/shared/' +
            encodeURIComponent(id)
          }
        />
      </div>
    )
  const focus = pid === 'demo' && (v === 'qa' || v === 'service') ? v : undefined
  const preferred = props.user.industry === '智能质检' ? 'qa' : 'service'
  const latest = projects.items[0]
  const first = focus
    ? projects.items.find((p) => p.demo_kind === focus)
    : latest?.demo
      ? (projects.items.find((p) => p.demo_kind === preferred) ??
        projects.items.find((p) => p.demo_kind || !p.demo))
      : latest
  if (pid === 'new')
    return (
      <div className={s.page}>
        <ContractForm {...props} projects={projects} />
      </div>
    )
  return (
    <div className={s.page}>
      {(!pid || focus) && !first ? (
        <Intro {...props} projects={projects} focus={focus} />
      ) : (
        <Project
          {...props}
          projects={projects}
          projectId={pid && !focus ? pid : first!.project_id}
          version={v && !focus ? Number(v) : first?.version || 1}
          tab={tab}
          id={id}
        />
      )}
    </div>
  )
}
