'use client'

import { useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  AudioLines,
  ChevronRight,
  FileSearch,
  ListChecks,
  Search,
  SlidersHorizontal,
  Star,
  Workflow,
} from 'lucide-react'
import { Empty, Pending, useResource } from '../evidence/shared'
import { display, result, target, tone, type Context, type Report } from './model'
import s from './Progress.module.css'

const stages = {
  failed: '复测未通过',
  tune: '待调优',
  missing_rule: '缺规则',
  label: '待标注',
  insufficient: '证据不足',
  retest: '待复测',
  sample: '待采样',
  clean: '已判无错',
  passed: '复测通过',
}
type Stage = keyof typeof stages
const evidenceNames = {
  error: '漏识别',
  false_positive: '误报',
  unlabeled: '待标注',
  fixed: '已修复',
  retest: '新增复测',
  risk: '时间异常',
  adverse: '不利通话',
  missing: '缺证',
  correct: '识别正确',
}
type Example = {
  id: string
  title: string
  turn: number
  predicted: string
  expected: string
  kind: keyof typeof evidenceNames
  revision: number
}
type Item = {
  intent: string
  configured: boolean
  calls: number
  turns: number
  predicted: number
  confirmed: number
  correct: number
  errors: number
  false_positives: number
  unlabeled: number
  adverse: number
  missing: number
  risks: number
  fixed: number
  carried_retest?: number | null
  status: Stage
  action: string
  evidence: Example[]
  alternatives: number
  alternative_evidence: { id: string; title: string }[]
  retest: {
    calls: number
    turns: number
    correct: number
    errors: number
    false_positives: number
    unlabeled: number
    report: Report | null
  }
}
type Overview = { rule_version: number; total_calls: number; total_turns: number; items: Item[] }
type Flow = {
  intent: string
  revision: number
  active_version: number | null
  draft: object | null
  active: { name: string; trigger: 'confirmed' | 'predicted' } | null
  history?: { version: number }[]
}
type Flows = { intents: string[]; items: Flow[] }
type Row = Item & { flow?: Flow }
type Props = Context & { initialIntent: string }

function rowsFor(data: Overview, flows: Flows): Row[] {
  const byName = new Map(flows.items.map((flow) => [flow.intent, flow]))
  const rows: Row[] = data.items.map((item) => ({ ...item, flow: byName.get(item.intent) }))
  const seen = new Set(rows.map((row) => row.intent))
  for (const intent of new Set([...flows.intents, ...byName.keys()])) {
    if (!intent || seen.has(intent)) continue
    rows.push({
      intent,
      flow: byName.get(intent),
      configured: false,
      status: 'missing_rule',
      action: '此意图尚未配置机器识别规则。请核对流程的触发条件，再补充关键词与标注样本。',
      calls: 0,
      turns: 0,
      predicted: 0,
      confirmed: 0,
      correct: 0,
      errors: 0,
      false_positives: 0,
      unlabeled: 0,
      adverse: 0,
      missing: 0,
      risks: 0,
      fixed: 0,
      alternatives: 0,
      evidence: [],
      alternative_evidence: [],
      retest: { calls: 0, turns: 0, correct: 0, errors: 0, false_positives: 0, unlabeled: 0, report: null },
    })
  }
  const order = Object.keys(stages)
  return rows.sort(
    (a, b) =>
      order.indexOf(a.status) - order.indexOf(b.status) ||
      b.errors + b.false_positives - a.errors - a.false_positives ||
      b.alternatives - a.alternatives ||
      b.calls - a.calls,
  )
}

function hasDraft(flow?: Flow) {
  return !!flow?.draft
}
function pending(row: Row) {
  return (row.status !== 'passed' && row.status !== 'clean') || !row.flow?.active || hasDraft(row.flow)
}
function StageBadge({ status }: { status: Stage }) {
  const color =
    status === 'passed'
      ? 'good'
      : status === 'clean'
        ? 'gray'
        : status === 'failed' || status === 'tune'
          ? 'bad'
          : 'warn'
  return <span className={'badge ' + color}>{stages[status]}</span>
}
function flowName(row: Row) {
  if (!row.intent) return '待归类'
  if (row.flow?.active) return hasDraft(row.flow) ? '启用中 · 有草稿' : '已启用'
  if (row.flow?.draft) return '草稿'
  return row.flow?.history?.length ? '已暂停' : '未配置'
}
function name(row: Row) {
  return row.intent || '未识别轮次'
}

function Retest({ row, board }: { row: Row; board: Context['board'] }) {
  const { retest: r } = row
  if (!row.fixed && !row.carried_retest) return null
  return (
    <section className={s.block}>
      <h3>新增通话复测</h3>
      <p>
        {row.carried_retest
          ? `规则 v${row.carried_retest} 的未完成复测已转入本版，重新取样，旧版结果不计入。`
          : `本版已修复 ${row.fixed} 轮。`}
        发布后人工确认 {r.calls} 通、{r.turns} 轮，命中 {r.correct} 轮，漏识别{' '}
        {r.errors} 轮，误报 {r.false_positives} 轮，待标注 {r.unlabeled} 轮。
      </p>
      {r.report && (
        <div className={s.metrics}>
          {[r.report.north_star, ...r.report.guards].map((m) => (
            <div key={m.key}>
              <div>
                <b>{m.label}</b>
                <small>
                  可判 {m.known}/{m.total} 通
                </small>
              </div>
              <div>
                {display(m.value, m.unit)}
                <small>目标 {target(m)}</small>
              </div>
              <span className={tone(m.status)}>{result(m.status)}</span>
            </div>
          ))}
        </div>
      )}
      <small>
        仅统计本版启用后新增、由人工确认此意图的通话。每项至少 {board.contract.min_calls} 通可判，覆盖率至少{' '}
        {board.contract.min_coverage}
        %。复测通过仅说明当前规则与这批样本符合合同口径，客户问题仍需业务回执核验。
      </small>
    </section>
  )
}

function Evidence({ row, link }: { row: Row; link: string }) {
  return (
    <>
      {!!row.alternatives && (
        <section className={s.leads}>
          <h3>
            {row.predicted ? '被其他意图优先命中' : '首选未命中但有线索'} · {row.alternatives} 通
          </h3>
          <small>以下通话也命中了此意图的关键词。打开标注页核对真实诉求。</small>
          {row.alternative_evidence.map((item) => (
            <a key={item.id} href={link + '/annotate/' + encodeURIComponent(item.id)}>
              <AudioLines size={15} />
              {item.title}
              <ArrowRight size={14} />
            </a>
          ))}
        </section>
      )}
      {!!row.evidence.length && (
        <section className={s.block}>
          <h3>
            轮次证据 <small>选取 {row.evidence.length} 轮 · 点击核对标注</small>
          </h3>
          <div className={s.evidence}>
            {row.evidence.map((ev) => (
              <a
                key={ev.id + '/' + ev.turn}
                href={link + '/annotate/' + encodeURIComponent(ev.id) + '/' + ev.turn}
              >
                <div>
                  <b>
                    {ev.title} · 第 {ev.turn} 轮
                  </b>
                  <small>
                    机器 {ev.predicted || '未识别'}　人工 {ev.expected || '待确认'}
                  </small>
                </div>
                <span>{evidenceNames[ev.kind]}</span>
                <ChevronRight size={15} />
              </a>
            ))}
          </div>
        </section>
      )}
    </>
  )
}

function Details({ row, board, link }: { row: Row; board: Context['board']; link: string }) {
  const id = encodeURIComponent(row.intent)
  const active = row.flow?.active
  const needsRules = ['failed', 'missing_rule', 'tune'].includes(row.status)
  const unconfirmed = row.status === 'label' && row.evidence.find((ev) => ev.kind === 'unlabeled')
  const lead = row.status === 'sample' && row.alternative_evidence[0]
  return (
    <>
      <div className={s.selectedHead}>
        <div className={s.spread}>
          <h2>
            <FileSearch />
            {name(row)}
          </h2>
          <StageBadge status={row.status} />
        </div>
        <p>{row.action}</p>
        <div className={s.actions}>
          {unconfirmed && (
            <a
              className="btn primary"
              href={link + '/annotate/' + encodeURIComponent(unconfirmed.id) + '/' + unconfirmed.turn}
            >
              核对第 {unconfirmed.turn} 轮
            </a>
          )}
          {lead && (
            <a className="btn primary" href={link + '/annotate/' + encodeURIComponent(lead.id)}>
              核对线索
            </a>
          )}
          {!!row.intent && (
            <a className={'btn' + (needsRules ? ' primary' : '')} href={link + '/intents/' + id}>
              <SlidersHorizontal size={14} />
              定向调优
            </a>
          )}
          {['sample', 'retest', 'insufficient'].includes(row.status) && (
            <a className="btn" href={link + '/import'}>
              导入通话
            </a>
          )}
        </div>
      </div>
      {!!row.intent && (
        <section className={s.flow}>
          <div>
            <h3>
              <Workflow size={15} />
              业务流程 <span className={'badge ' + (active ? 'good' : 'gray')}>{flowName(row)}</span>
            </h3>
            <small>
              {active
                ? active.name +
                  ' · v' +
                  row.flow?.active_version +
                  ' · ' +
                  (active.trigger === 'confirmed' ? '人工确认后触发' : '机器命中后触发')
                : row.flow?.draft
                  ? '草稿尚未启用，请核对触发条件和处理步骤。'
                  : row.flow?.history?.length
                    ? '当前流程已暂停，请核对历史版本后再决定是否重新启用。'
                    : '请配置触发条件和后续处理步骤。'}
            </small>
          </div>
          <div className={s.actions}>
            <a
              className={'btn' + (!active && !needsRules && !lead && !unconfirmed ? ' primary' : '')}
              href={link + '/flows/' + id}
            >
              配置流程
            </a>
            {active && (
              <a className="btn" href={link + '/work/' + id}>
                跟踪处理
              </a>
            )}
          </div>
        </section>
      )}
      <section className={s.block}>
        <h3>
          关联通话{' '}
          <small>
            {row.calls} 通 · {row.turns} 个客户轮次
          </small>
        </h3>
        <div className={s.numbers}>
          {(
            [
              ['北极星不利', row.adverse],
              ['北极星缺证', row.missing],
              ['时间异常', row.risks],
            ] as const
          ).map(([label, count]) => (
            <div key={label}>
              <small>{label}</small>
              <b>
                {count} <span>通</span>
              </b>
            </div>
          ))}
        </div>
        <small>同一通话在本意图内只计一次。北极星按原始通话核算，时间异常采用最新标注的质检结果。</small>
        <div className={s.totals}>
          <span>
            {row.intent ? '机器命中' : '未识别'} <b>{row.predicted}</b>
          </span>
          <span>
            人工确认 <b>{row.confirmed}</b>
          </span>
          <span>
            识别正确 <b>{row.correct}</b>
          </span>
          <span>
            漏识别 <b>{row.errors}</b>
          </span>
          <span>
            误报 <b>{row.false_positives}</b>
          </span>
          <span>
            待标注 <b>{row.unlabeled}</b>
          </span>
        </div>
      </section>
      <Retest row={row} board={board} />
      <Evidence row={row} link={link} />
    </>
  )
}

const filters = {
  all: { label: '全部', match: () => true },
  open: { label: '待处理', match: pending },
  passed: { label: '已复测通过', match: (row: Row) => row.status === 'passed' },
  inactive: { label: '流程未启用', match: (row: Row) => !!row.intent && !row.flow?.active },
  leads: { label: '被覆盖线索', match: (row: Row) => row.alternatives > 0 },
}
type Filter = keyof typeof filters

function Browser({
  data,
  flows,
  board,
  link,
  initialIntent,
}: {
  data: Overview
  flows: Flows
  board: Context['board']
  link: string
  initialIntent: string
}) {
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const [selected, choose] = useState<string | null>(initialIntent || null)
  const detail = useRef<HTMLElement>(null)
  const selectedButton = useRef<HTMLButtonElement>(null)
  const root = useRef<HTMLDivElement>(null)
  const rows = rowsFor(data, flows)
  const named = rows.filter((r) => r.intent)
  const lookup = query.trim().toLocaleLowerCase()
  const visible = rows.filter(
    (row) => filters[filter].match(row) && name(row).toLocaleLowerCase().includes(lookup),
  )
  const current = visible.find((row) => row.intent === selected) ?? visible[0]
  const north = board.report.north_star
  useEffect(() => {
    const button = selectedButton.current
    const list = button?.parentElement
    if (!list || !button) return
    const bounds = list.getBoundingClientRect()
    const chosen = button.getBoundingClientRect()
    if (chosen.top < bounds.top) list.scrollTop -= bounds.top - chosen.top
    if (chosen.bottom > bounds.bottom) list.scrollTop += chosen.bottom - bounds.bottom
  }, [current?.intent, filter, query])
  function select(intent: string) {
    choose(intent)
    if (root.current && root.current.clientWidth < 845)
      requestAnimationFrame(() => detail.current?.scrollIntoView({ block: 'start' }))
  }
  return (
    <div className={s.root} ref={root}>
      <section className={s.summary}>
        <div>
          <h2>
            <ListChecks />
            意图迭代进度
          </h2>
          <small>
            规则 v{data.rule_version} · {data.total_calls} 通 · {data.total_turns} 个客户轮次
          </small>
        </div>
        <div>
          <strong>{named.filter(pending).length} 个意图待处理</strong>
          <small>
            复测通过 {named.filter((row) => row.status === 'passed').length}/{named.length}　流程启用{' '}
            {named.filter((row) => row.flow?.active).length}/{named.length}
          </small>
        </div>
        <div className={s.target}>
          <b>
            <Star size={14} />
            项目目标 · {north.label}
          </b>
          <small>
            当前 {display(north.value, north.unit)}　目标 {target(north)}
          </small>
        </div>
      </section>
      <div className={s.toolbar}>
        <div role="group" aria-label="筛选意图进度" className={s.filters}>
          {(Object.keys(filters) as Filter[]).map((key) => (
            <button
              key={key}
              onClick={() => setFilter(key)}
              aria-label={filters[key].label}
              aria-pressed={key === filter}
            >
              {filters[key].label}
              <span>{rows.filter(filters[key].match).length}</span>
            </button>
          ))}
        </div>
        <label className={s.search}>
          <Search size={15} />
          <input
            type="search"
            aria-label="搜索意图"
            placeholder="搜索意图"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
      </div>
      {initialIntent && !rows.some((row) => row.intent === initialIntent) && (
        <p className="wb-callout warn" role="status">
          当前合同版本没有该意图，请从列表中选择。
        </p>
      )}
      {!current ? (
        <Empty title="没有匹配的意图">
          <button
            onClick={() => {
              setFilter('all')
              setQuery('')
            }}
          >
            清除筛选
          </button>
        </Empty>
      ) : (
        <div className={s.workspace}>
          <section className={s.list} aria-label="意图与进度">
            <div className={s.columns}>
              <span>意图与样本</span>
              <span>识别复测</span>
              <span>业务流程</span>
            </div>
            <div className={s.rows}>
              {visible.map((row) => (
                <button
                  key={row.intent}
                  ref={row === current ? selectedButton : undefined}
                  className={s.row}
                  aria-pressed={row === current}
                  aria-label={'查看意图 ' + name(row)}
                  onClick={() => select(row.intent)}
                >
                  <span>
                    <b>{name(row)}</b>
                    <small>
                      {row.calls} 通 · {row.turns} 轮
                      {row.alternatives ? ' · ' + row.alternatives + ' 通线索' : ''}
                    </small>
                  </span>
                  <StageBadge status={row.status} />
                  <span className={row.flow?.active ? s.enabled : s.disabled}>{flowName(row)}</span>
                  <ChevronRight size={15} />
                </button>
              ))}
            </div>
          </section>
          <article
            key={current.intent}
            className={s.detail}
            ref={detail}
            aria-label={'意图详情 ' + name(current)}
          >
            <Details row={current} board={board} link={link} />
          </article>
        </div>
      )}
    </div>
  )
}

export default function Progress(props: Props) {
  const progress = useResource<Overview>(props.api, props.path + '/intents/progress')
  const flows = useResource<Flows>(props.api, props.path + '/flows')
  if (!progress.data) return <Pending {...progress} />
  if (!flows.data) return <Pending {...flows} />
  return (
    <Browser
      key={props.path + '/' + props.initialIntent}
      {...props}
      data={progress.data}
      flows={flows.data}
    />
  )
}
