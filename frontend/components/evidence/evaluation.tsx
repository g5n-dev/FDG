import { PageHeader } from '../ui/PageHeader'
import { ArrowRight, ChevronDown, Eye, GitCompareArrows, Play, ScrollText } from 'lucide-react'
import { useRef, useState } from 'react'
import { matchesReportQuery, reportLocation, reportView } from '../../../web/case-progress.js'
import { ApiError } from '../../lib/api'
import type { PageProps } from '../../lib/types'
import {
  display,
  Empty,
  errorText,
  methods,
  Pager,
  Pending,
  samplePath,
  scopeName,
  Scores,
  time,
  useResource,
  type Access,
  type Detail,
  type Gold,
  type PairedReport,
  type Report,
  type Run,
} from './shared'
import s from './evidence.module.css'

const states: Record<string, string> = {
  new: '待处理',
  diagnosis: '诊断中',
  evidence: '待补证',
  verification: '待验证',
  closed: '已关闭',
}
const outcomes = { pass: '通过', fail: '失败', unknown: '未知', error: '执行异常' }
const style = { pass: s.good, fail: s.bad, unknown: s.warn, error: s.fault }
const changes = {
  same: '保持',
  fixed: '修复',
  regressed: '新增错误',
  left: '仅 A 可判',
  right: '仅 B 可判',
  neither: '均不可判',
}
const fieldNames = (report: Report) => (report.fields ?? Object.keys(report.rules ?? {})).join('、')
const errors = (report: Report) => report.errors ?? report.checks.filter((c) => c.result === 'error').length
const unknown = (report: Report) => report.unknown ?? report.total - report.known - errors(report)
const percent = (rate: number | null) => (rate === null ? '不可计算' : Math.round(rate * 1000) / 10 + '%')
type InsightsData = {
  total: number
  before: string | null
  after: string | null
  case_id: string | null
  runs: (Run & { sample_id: string })[]
  gold: Omit<Gold, 'expectation' | 'evidence'>[]
  states: { state: string; n: number }[]
  feedback: { sample_id: string; effort: string; comment: string; followup: number; created_at: string }[]
}

function Values({ record }: { record: Record<string, unknown> }) {
  return (
    <div className={s.values}>
      {Object.entries(record).map(([key, value]) => (
        <div key={key}>
          <span>{key}</span> {display(value)}
        </div>
      ))}
    </div>
  )
}

export function Findings({ report }: { report: Report }) {
  const first = report.checks.find((c) => c.result === 'fail')
  const recovered = first && report.checks.find((c) => c.turn > first.turn && c.result === 'pass')
  return (
    <div className={s.stack}>
      <div className={s.spread}>
        <div className={s.row}>
          <b>金标 v{report.gold}</b>
          <span className={s.info}>{scopeName[report.mode]}</span>
          {report.partial && <span className={s.warn}>仅部分字段</span>}
        </div>
        <div className={s.row}>
          <span className={s.good}>通过 {report.passed}</span>
          <span className={s.bad}>失败 {report.failed ?? report.known - report.passed}</span>
          <span className={s.warn}>未知 {unknown(report)}</span>
          <span className={errors(report) ? s.fault : s.quiet}>执行异常 {errors(report)}</span>
        </div>
      </div>
      <Scores counts={report} />
      <div className={s.callout}>
        {first
          ? '首个可证偏差在第 ' + first.turn + ' 轮的「' + first.stage + '」。'
          : report.known
            ? '可判项均通过。'
            : '没有可判检查点。'}
        {recovered && '第 ' + recovered.turn + ' 轮的检查通过，先前的失败仍保留。'}
        {report.mode === 'io' && '当前范围无法核实内部状态。'}
        {unknown(report) > 0 && '缺少证据的检查点记为未知。'}
        {errors(report) > 0 && '判定器执行异常的检查点请单独复核。'}
        {report.known < report.total && '未判定的检查点仍计入覆盖率分母。'}
        {report.partial && '部分字段结果只能用于诊断，不能据此关闭问题。'}
      </div>
      <div className={s.table}>
        <table className={s.checks}>
          <thead>
            <tr>
              <th>检查点</th>
              <th>冻结期望</th>
              <th>实际观测</th>
              <th>结果</th>
            </tr>
          </thead>
          <tbody>
            {report.checks.map((c, i) => (
              <tr key={i}>
                <td>
                  第 {c.turn} 轮<small>{c.stage}</small>
                </td>
                <td>
                  <Values record={c.expected} />
                </td>
                <td>
                  <Values record={c.actual} />
                </td>
                <td>
                  <span className={style[c.result]}>{outcomes[c.result]}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <small>
        {Object.entries(report.rules ?? {})
          .map(([key, r]) => key + ' · ' + methods[r.method] + ' v' + r.revision)
          .join('　/　')}
      </small>
    </div>
  )
}

type Recomputed = { source_id: string; draft: boolean; same: boolean; report: Report }

type RecomputeContext = { api: PageProps['api']; reload: () => void }

function Recompute({ api, id, sample, reload }: RecomputeContext & { id: string; sample: string }) {
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<Recomputed>()
  const [error, setError] = useState('')

  async function run() {
    if (running) return
    setRunning(true)
    setError('')
    setResult(undefined)
    try {
      const response = await api<Recomputed>(
        '/api/samples/' +
          encodeURIComponent(sample) +
          '/evaluations/' +
          encodeURIComponent(id) +
          '/recompute',
        { method: 'POST' },
      )
      if (
        response.source_id !== id ||
        response.draft !== true ||
        typeof response.same !== 'boolean' ||
        !response.report
      )
        throw Error('复算结果与原报告不符，请重新核对。')
      setResult(response)
    } catch (err) {
      if (err instanceof ApiError && (err.status === 403 || err.status === 404)) reload()
      else setError(errorText(err))
    } finally {
      setRunning(false)
    }
  }
  return (
    <div className={s.stack}>
      <div className={s.row}>
        <button disabled={running} onClick={run}>
          按原条件复算
        </button>
        <small>只作核对，不新增运行记录。</small>
      </div>
      <div data-recompute="" aria-live="polite">
        {running && '正在核对原报告…'}
        {error && <p role="alert">{error}</p>}
        {result && (
          <div className={s.callout}>
            <b>复算结果{result.same ? '与原报告一致' : '与原报告不同'} · 未保存</b>
            {!result.same && <Findings report={result.report} />}
          </div>
        )}
      </div>
    </div>
  )
}

function RunList({ rows, replay }: { rows: (Run & { sample_id?: string })[]; replay?: RecomputeContext }) {
  const size = 10
  const [offset, setOffset] = useState(0)
  const [opened, setOpened] = useState('')
  return (
    <>
      <div>
        {rows.slice(offset, offset + size).map((r) => (
          <div key={r.id} className={s.run}>
            <button
              className={s.runToggle}
              aria-expanded={opened === r.id}
              onClick={() => setOpened(opened === r.id ? '' : r.id)}
            >
              <span>
                <b>
                  {r.sample_id ? r.sample_id + ' · ' : ''}金标 v{r.gold_version}
                </b>
                <small>
                  {r.created_at ? time(r.created_at) : '刚刚'} · 样本 v{r.revision}
                </small>
                <small>
                  {r.report.partial ? '仅部分字段 · ' : ''}
                  {fieldNames(r.report)}
                </small>
              </span>
              <span className={s.quiet}>{scopeName[r.report.mode]}</span>
              <span>
                通过 {r.report.passed} / {r.report.known}
              </span>
              <span>
                覆盖 {r.report.known} / {r.report.total}
              </span>
              <ChevronDown size={16} />
            </button>
            {opened === r.id && (
              <div className={s.runBody}>
                <Findings report={r.report} />
                {replay && r.sample_id && <Recompute {...replay} id={r.id} sample={r.sample_id} />}
                <div className={s.spread}>
                  <small>记录 {r.id}</small>
                  {replay && r.sample_id && (
                    <a href={samplePath(r.sample_id) + '/evaluate/' + r.gold_version}>
                      打开样本评测 <ArrowRight size={14} />
                    </a>
                  )}
                </div>
              </div>
            )}
          </div>
        ))}
      </div>
      <Pager offset={offset} size={size} more={offset + size < rows.length} change={setOffset} />
    </>
  )
}

function PairResult({ api, query }: { api: PageProps['api']; query: string }) {
  const state = useResource<PairedReport>(api, '/api/evaluations/compare?' + query)
  const pair = state.data
  if (!pair) return <Pending {...state} />
  return (
    <div className={s.stack}>
      <div className={s.callout}>
        <b>共同可判 {pair.common} 项</b>
        {pair.common ? (
          <div className={s.row}>
            <span>
              A 通过 {pair.left_pass} / {pair.common} · {percent(pair.left_rate)}
            </span>
            <span>
              B 通过 {pair.right_pass} / {pair.common} · {percent(pair.right_rate)}
            </span>
          </div>
        ) : (
          <p>通过率不可计算，两份报告没有共同可判的检查点。</p>
        )}
        <div className={s.row}>
          <span>仅 A 可判 {pair.only_left}</span>
          <span>仅 B 可判 {pair.only_right}</span>
          <span>均不可判 {pair.neither}</span>
        </div>
      </div>
      <div className={s.table}>
        <table className={s.pairTable}>
          <thead>
            <tr>
              <th>检查点</th>
              <th>报告 A</th>
              <th>报告 B</th>
              <th>变化</th>
            </tr>
          </thead>
          <tbody>
            {pair.items.map((c, i) => (
              <tr key={i}>
                <td>
                  第 {c.turn} 轮<small>{c.stage}</small>
                </td>
                <td>
                  <span className={style[c.left]}>{outcomes[c.left]}</span>
                </td>
                <td>
                  <span className={style[c.right]}>{outcomes[c.right]}</span>
                </td>
                <td>{changes[c.outcome]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function PairSelector({ api, rows }: { api: PageProps['api']; rows: Run[] }) {
  const [left, setLeft] = useState(rows[1].id)
  const [right, setRight] = useState(rows[0].id)
  const [query, setQuery] = useState('')
  const options = rows.map((r) => (
    <option key={r.id} value={r.id}>
      {r.id.slice(-6)} · {time(r.created_at)} · 金标 v{r.gold_version} · {scopeName[r.report.mode]} ·{' '}
      {fieldNames(r.report)}
    </option>
  ))
  return (
    <div className={s.pairSelector}>
      <div className={s.two}>
        <label>
          报告 A
          <select
            aria-label="报告 A"
            value={left}
            onChange={(event) => {
              setQuery('')
              setLeft(event.target.value)
            }}
          >
            {options}
          </select>
        </label>
        <label>
          报告 B
          <select
            aria-label="报告 B"
            value={right}
            onChange={(event) => {
              setQuery('')
              setRight(event.target.value)
            }}
          >
            {options}
          </select>
        </label>
      </div>
      <div className={s.spread}>
        <small>
          {left === right
            ? '请选择两份不同的报告。'
            : '需使用相同的样本修订、金标、字段和判定规则。只比较双方都可判的检查点。'}
        </small>
        <button
          disabled={left === right}
          onClick={() => setQuery(new URLSearchParams({ left, right }).toString())}
        >
          <GitCompareArrows size={15} />
          对比共同可判项
        </button>
      </div>
      <div data-comparison="" aria-live="polite">
        {query && <PairResult key={query} api={api} query={query} />}
      </div>
    </div>
  )
}

export function Evaluation({ detail, api, user, hash }: PageProps & { detail: Detail }) {
  const { sample, gold } = detail
  const [, , , origin, id, revision] = hash.split('/')
  const issue = origin === 'case' ? { id, version: Number(revision) } : undefined
  const [saved, setSaved] = useState('')
  const back = issue && (
    <div className={s.spread}>
      <small>
        问题单 {issue.id} · v{issue.version}
      </small>
      <a href={'#cases/' + encodeURIComponent(issue.id)}>返回原问题单</a>
    </div>
  )
  const full = user.mode === 'full' && sample.meta.source_mode !== 'io'
  const [mode, setMode] = useState<Access>(full ? 'full' : 'io')
  const [version, setVersion] = useState(Number(hash.split('/')[3]) || gold[0]?.revision)
  const [history, setHistory] = useState(detail.history)
  const [busy, setBusy] = useState<'preview' | 'save' | null>(null)
  const [error, setError] = useState('')
  // An interrupted or obsolete preview must not turn into a direct run.
  type Preview = { report: Report; draft: true; preview_digest: string }
  const [draft, setDraft] = useState<Preview | null>()
  const [excluded, setExcluded] = useState<string[]>([])
  const operation = useRef<{ payload: string; id: string } | null>(null)
  const pending = useRef(false)
  const current = gold.find((g) => g.revision === version) ?? gold[0]
  const names = Object.keys(current?.expectation ?? {})
  const fields = names.filter((name) => !excluded.includes(name))
  const invalid = !fields.length || (fields.length > 64 && fields.length < names.length)

  function changeCriteria() {
    setError('')
    setSaved('')
    setDraft(undefined)
  }

  async function evaluate(action: 'preview' | 'save') {
    if (pending.current || !current || invalid || (action === 'save' && draft === null)) return
    pending.current = true
    setError('')
    setBusy(action)
    const endpoint = '/api/samples/' + encodeURIComponent(sample.id) + '/evaluate'
    const body = {
      mode,
      gold_version: current.revision,
      sample_revision: sample.revision,
      issue,
      fields: fields.length > 64 ? undefined : fields,
    }
    try {
      if (action === 'preview') {
        setDraft(null)
        setSaved('')
        const data = await api<Preview>(endpoint + '/preview', { method: 'POST', body })
        if (data?.draft !== true || !data.report || !/^[a-f0-9]{64}$/.test(data.preview_digest))
          throw new Error('预览回执不完整，请重新预览。')
        setDraft(data)
        return
      }
      // A lost receipt must keep its operation ID. A completed run gets a fresh ID next time.
      const request = { ...body, preview_digest: draft?.preview_digest }
      const payload = JSON.stringify(request)
      if (operation.current?.payload !== payload) operation.current = { payload, id: crypto.randomUUID() }
      const data = await api<Pick<Run, 'id' | 'report' | 'created_at'> & { operation_id: string }>(
        endpoint,
        {
          method: 'POST',
          body: { ...request, operation_id: operation.current.id },
        },
      )
      if (
        data?.operation_id !== operation.current.id ||
        !/^eval_[\w-]{20}$/.test(data.id) ||
        data.report?.gold !== current.revision ||
        data.report?.mode !== mode ||
        !Array.isArray(data.report?.checks)
      )
        throw new Error('未能核对本次评测回执，请保持选项不变，再次运行评测核对原记录。')
      const run = { ...data, gold_version: current.revision, revision: sample.revision }
      operation.current = null
      setSaved(data.id)
      setDraft(undefined)
      setHistory((previous) => [run, ...previous.filter((r) => r.id !== data.id)].slice(0, 25))
    } catch (err) {
      if (draft && err instanceof ApiError && err.status === 409) setDraft(null)
      setError(errorText(err))
    } finally {
      pending.current = false
      setBusy(null)
    }
  }
  if (origin && !issue && !gold.some((g) => String(g.revision) === origin))
    return (
      <section className={s.panel}>
        <Empty title="指定的金标版本不可用">
          <a href="#insights">返回评测与分析</a>
        </Empty>
      </section>
    )
  if (!current)
    return (
      <section className={s.panel}>
        {back}
        <Empty title="尚无已冻结的金标">
          <p>先发起事实盲标，待金标负责人复核并冻结后再运行评测。</p>
          <a href={'#reviews/' + encodeURIComponent(sample.id)}>
            去选样与分发 <ArrowRight size={15} />
          </a>
        </Empty>
      </section>
    )

  return (
    <>
      {back}
      <section className={s.panel}>
        <div className={s.two}>
          <label>
            冻结金标
            <select
              name="gold"
              disabled={!!busy}
              value={current.revision}
              onChange={(e) => {
                setVersion(Number(e.target.value))
                setExcluded([])
                changeCriteria()
              }}
            >
              {gold.map((g) => (
                <option key={g.id} value={g.revision}>
                  v{g.revision} · {time(g.created_at)}
                </option>
              ))}
            </select>
          </label>
          <label>
            证据范围
            <select
              name="mode"
              disabled={!!busy || !full}
              value={mode}
              onChange={(e) => {
                setMode(e.target.value as Access)
                changeCriteria()
              }}
            >
              {full && <option value="full">全轨迹 · 对话与状态</option>}
              <option value="io">仅输入输出</option>
            </select>
          </label>
        </div>
        <fieldset className={s.fields} disabled={!!busy}>
          <legend>选择判定字段</legend>
          <div className={s.row}>
            {names.map((name) => (
              <label key={name} className={s.checkbox}>
                <input
                  type="checkbox"
                  name="field"
                  aria-label={name}
                  value={name}
                  checked={fields.includes(name)}
                  onChange={(event) => {
                    const included = event.target.checked
                    setExcluded((prev) => (included ? prev.filter((key) => key !== name) : [...prev, name]))
                    changeCriteria()
                  }}
                />
                <b>{name}</b>
                <span>{display(current.expectation[name])}</span>
              </label>
            ))}
          </div>
          <small>按冻结期望判定，每个检查点只计一次。预览不存档，部分字段报告不能用于关闭问题。</small>
          {invalid && (
            <p role="alert">
              {!fields.length ? '请至少选择一个判定字段。' : '仅测部分字段时，最多选择 64 项。'}
            </p>
          )}
        </fieldset>
        <details className={s.disclosure}>
          <summary>来源与证据引用 · {current.evidence.length} 处</summary>
          <div className={s.stack}>
            <small>来源 {current.source}</small>
            {current.evidence.map((ref, i) => (
              <div key={i}>
                {ref.turn ? '第 ' + ref.turn + ' 轮' : ref.key}
                {typeof ref.start === 'number' && (
                  <small>
                    　[{ref.start}, {ref.end})
                  </small>
                )}
                {ref.quote && <p>“{ref.quote}”</p>}
              </div>
            ))}
          </div>
        </details>
        {error && <p role="alert">{error}</p>}
        <div className={s.spread}>
          <a href="#rubrics">
            <ScrollText size={15} />
            核对判定规则
          </a>
          <div className={s.row}>
            <button disabled={!!busy || invalid} onClick={() => evaluate('preview')}>
              <Eye size={15} />
              {busy === 'preview' ? '试算中…' : '预览判定'}
            </button>
            <button
              className="primary"
              disabled={!!busy || invalid || draft === null}
              onClick={() => evaluate('save')}
            >
              <Play size={15} />
              {busy === 'save' ? '保存中…' : '运行评测'}
            </button>
          </div>
        </div>
      </section>
      {(draft || (history.length > 0 && (!issue || saved))) && (
        <section id="result" className={s.panel} aria-live="polite">
          <div className={s.spread}>
            <h2>
              {draft ? '预览 · 未保存' : saved === history[0].id ? '本次评测 · 已保存' : '最近一次评测'}
            </h2>
            <small>
              {draft
                ? '仅供试算，运行评测后才会保存。'
                : '样本 v' + history[0].revision + ' · ' + time(history[0].created_at)}
            </small>
          </div>
          {!draft && (
            <small>
              报告编号 · <code>{history[0].id}</code>
            </small>
          )}
          <Findings report={draft?.report ?? history[0].report} />
        </section>
      )}
      {history.length ? (
        <>
          <section id="history" className={s.panel}>
            <div className={s.spread}>
              <h2>历史评测</h2>
              <a href="#insights">
                评测与分析 <ArrowRight size={15} />
              </a>
            </div>
            {/* Siblings in one children array: distinct keys, or React keeps the
                previous run's selector mounted beside the new one. */}
            {history.length > 1 && <PairSelector key={'pair:' + history[0].id} rows={history} api={api} />}
            <RunList key={'runs:' + history[0].id} rows={history} />
          </section>
        </>
      ) : (
        <section className={s.panel}>
          <Empty title="暂无评测记录">
            <p>运行评测后，可按检查点核对期望、实际值和判定结果。</p>
          </Empty>
        </section>
      )}
    </>
  )
}

export function Insights({ api, user, hash, go }: PageProps) {
  const { mode, report, path, rules } = reportView(hash)
  const [query, setQuery] = useState(report)
  const dirty = query.trim() !== report
  const state = useResource<InsightsData>(api, path)
  const [goldOffset, paginate] = useState(0)
  const data = state.data
  if (!data)
    return (
      <section className={s.panel}>
        <Pending {...state} />
        {state.error && <a href="#insights">查看最新报告</a>}
      </section>
    )
  if (!matchesReportQuery(data, mode, report))
    return (
      <section className={s.panel}>
        <Pending error="报告与查询条件不符，请重试核对。" reload={state.reload} />
        <a href="#insights">查看最新报告</a>
      </section>
    )
  const rows = data.runs
  const counts = rows.reduce(
    (sum, { report }) => ({
      passed: sum.passed + report.passed,
      known: sum.known + report.known,
      total: sum.total + report.total,
      unknown: sum.unknown + unknown(report),
      errors: sum.errors + errors(report),
      partial: sum.partial + Number(!!report.partial),
    }),
    { passed: 0, known: 0, total: 0, unknown: 0, errors: 0, partial: 0 },
  )
  return (
    <div className="analysis-workspace">
      <PageHeader
        inGrid
        title="评测与分析"
        description="仅汇总本批检查点，同一样本的多次复验分别计入。"
        actions={
          <a className="btn primary" href="#samples">
            选择样本运行评测 <ArrowRight size={15} />
          </a>
        }
      />
      <section className={s.panel}>
        <div className={s.spread}>
          <h2>评测报告</h2>
          {(dirty || path !== '/api/insights') && (
            <a href="#insights" onClick={() => setQuery('')}>
              查看最新报告
            </a>
          )}
        </div>
        <form
          className="report-query"
          onSubmit={(event) => {
            event.preventDefault()
            const next = reportLocation(mode, query.trim())
            if (next === hash) state.reload()
            else go(next)
          }}
        >
          <label>
            评测范围
            <select
              aria-label="选择评测范围"
              value={mode}
              onChange={(e) => go(reportLocation(e.target.value, query.trim()))}
            >
              <option value="">全部范围</option>
              {user.mode === 'full' && <option value="full">全轨迹</option>}
              <option value="io">仅输入输出</option>
            </select>
          </label>
          <label>
            报告编号
            <input
              name="report"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              maxLength={100}
              placeholder="输入完整编号"
            />
          </label>
          <button className="primary" type="submit">
            查找报告
          </button>
        </form>
        {dirty && (
          <p className="report-note" role="status">
            报告编号已更改，请查找报告或切换评测范围。
          </p>
        )}
        <div className="report-results" hidden={dirty}>
          <div className="report-range">
            <small data-report-range="">
              匹配 {data.total} 条 · 本批 {rows.length} 条
            </small>
            {data.after && <a href={'#' + reportLocation(mode, '', '', data.after)}>更新一批</a>}
            {data.before && <a href={'#' + reportLocation(mode, '', data.before)}>更早一批</a>}
            {data.case_id && <a href={'#cases/' + encodeURIComponent(data.case_id)}>返回原问题单</a>}
          </div>
          <Scores counts={counts} />
          {rows.length ? (
            <>
              <div className={s.row}>
                <small>
                  {rows.length} 次运行 · {new Set(rows.map((r) => r.sample_id)).size} 条不同样本 · 其中{' '}
                  {counts.partial} 次仅测部分字段
                </small>
                <span className={s.warn}>未知 {counts.unknown}</span>
                <span className={counts.errors ? s.fault : s.quiet}>执行异常 {counts.errors}</span>
              </div>
              <small>比较不同证据范围时，请打开样本评测，在历史评测中对比共同可判项。</small>
              <RunList key={mode} rows={rows} replay={{ api, reload: state.reload }} />
            </>
          ) : (
            <Empty title={report ? '未找到可访问的匹配报告' : '当前范围内还没有评测报告'}>
              <p>{report ? '请核对完整编号和评测范围。' : '选择下方已冻结的金标即可开始评测。'}</p>
            </Empty>
          )}
        </div>
      </section>
      <section className={s.panel}>
        <div className={s.spread}>
          <h2>冻结金标</h2>
          <a href={rules}>
            查看金标规则 <ArrowRight size={14} />
          </a>
        </div>
        {data.gold.length ? (
          <>
            <div className={s.table}>
              <table className={s.registry}>
                <thead>
                  <tr>
                    <th>样本</th>
                    <th>版本</th>
                    <th>来源</th>
                    <th>冻结时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.gold.slice(goldOffset, goldOffset + 10).map((g) => (
                    <tr key={g.id}>
                      <td>
                        <a href={samplePath(g.sample_id)}>{g.sample_id}</a>
                      </td>
                      <td>v{g.revision}</td>
                      <td data-name="来源">{g.source}</td>
                      <td data-name="冻结时间">{time(g.created_at)}</td>
                      <td>
                        <a href={samplePath(g.sample_id) + '/evaluate/' + g.revision}>
                          打开评测 <ArrowRight size={14} />
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager
              offset={goldOffset}
              size={10}
              more={goldOffset + 10 < data.gold.length}
              change={paginate}
            />
          </>
        ) : (
          <Empty title="还没有冻结的金标">
            <a href="#reviews">发起独立盲标</a>
          </Empty>
        )}
      </section>
      <p className="report-note">下方为当前工作区的概况，不随报告筛选变化。</p>
      <div className={s.two}>
        <section className={s.panel}>
          <div className={s.spread}>
            <h2>问题处理状态</h2>
            <a href="#cases">
              查看问题 <ArrowRight size={14} />
            </a>
          </div>
          {data.states.length ? (
            <dl className={s.facts}>
              {data.states.map((x) => (
                <div key={x.state}>
                  <dt>{states[x.state] ?? x.state}</dt>
                  <dd>{x.n} 条</dd>
                </div>
              ))}
            </dl>
          ) : (
            <Empty title="当前没有问题单" />
          )}
        </section>
        <section className={s.panel}>
          <div className={s.spread}>
            <h2>服务对象反馈</h2>
            <small>
              最近 {data.feedback.length} 条 · 请求跟进 {data.feedback.filter((f) => f.followup).length} 条
            </small>
          </div>
          <div className={s.row}>
            {['轻松', '一般', '费劲', '跳过'].map((k) => (
              <span className={s.quiet} key={k}>
                {k} {data.feedback.filter((f) => f.effort === k).length}
              </span>
            ))}
          </div>
          <div className={s.observations}>
            {data.feedback
              .filter((f) => f.comment)
              .map((f, i) => (
                <div key={i}>
                  <p>{f.comment}</p>
                  <small>
                    {time(f.created_at)} · <a href={samplePath(f.sample_id)}>{f.sample_id}</a>
                  </small>
                </div>
              ))}
          </div>
        </section>
      </div>
    </div>
  )
}
