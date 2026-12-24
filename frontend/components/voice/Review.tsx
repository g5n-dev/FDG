import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  AudioLines,
  ArrowRight,
  Clock3,
  ClipboardCheck,
  GitCompare,
  Play,
  Plus,
  Save,
  ScanSearch,
  Trash2,
} from 'lucide-react'
import { ApiError, describe } from '../../lib/api'
import { Pending, time, useResource } from '../evidence/shared'
import { DeltaLegend, MetricDelta } from '../ui/MetricDelta'
import {
  result,
  tone,
  display,
  type Context,
  type Metric,
  type Report,
  type State,
  type Score,
  type IntentInfo,
  type Rule,
} from './model'
import s from './Voice.module.css'

type Turn = {
  turn: number
  text: string
  intent: string
  expected: string
  inherited: number | null
  keywords: string[]
  response_ms: number | null
  exchanges?: {
    start_ms: number
    text: string
    intent: string
    response_ms: number | null
    marked: boolean
  }[]
  related_turns: number[]
  flags: string[]
  start_ms: number
  end_ms: number
}
type Interval = { start_ms: number; end_ms: number; turn?: number; duration_ms?: number }
type QA = {
  project_id: string
  contract_version: number
  title: string
  revision: number
  tags: string[]
  sample_id: string
  history: { revision: number }[]
  rule_version: number
  turns: Turn[]
  gaps: Interval[]
  overlaps: Interval[]
  longest_ms: number
  risks: number
  status: State
  limits: { response_limit_ms: number; silence_limit_ms: number; interruption_limit: number }
  comparison: {
    cer: number | null
    edits: number | null
    characters: number
    role_accuracy: number | null
    matched_ms: number
    voiced_ms: number
    reason: string
  } | null
}
const fmt = (ms: number) =>
  String(Math.floor(ms / 60000)).padStart(2, '0') + ':' + ((ms % 60000) / 1000).toFixed(3).padStart(6, '0')
function Scores({ items }: { items: [string, string][] }) {
  return (
    <div className={s.stats}>
      {items.map(([label, value]) => (
        <div key={label}>
          <small>{label}</small>
          <b>{value}</b>
        </div>
      ))}
    </div>
  )
}

export function Quality({ api, id, board, link }: Context & { id: string }) {
  const [revision, setRevision] = useState('')
  const state = useResource<QA>(
    api,
    '/api/voice/calls/' + encodeURIComponent(id) + '/quality' + (revision ? '?revision=' + revision : ''),
  )
  const data = state.data
  if (!data) return <Pending {...state} />
  if (data.project_id !== board.contract.project_id || data.contract_version !== board.contract.version)
    return <div role="alert">该通话不属于这个项目或合同版本。</div>
  const a = data.comparison
  const judged = data.turns.filter((t) => t.expected && t.text),
    correct = judged.filter((t) => t.intent === t.expected)
  return (
    <div className={s.stack}>
      <section className={'panel ' + s.stack}>
        <div className={s.spread}>
          <h2>
            <ClipboardCheck />
            {data.title}
          </h2>
          <div className="row">
            <select
              aria-label="质检标注版本"
              value={String(data.revision)}
              onChange={(e) => setRevision(e.target.value)}
            >
              {data.history.map((h) => (
                <option key={h.revision} value={String(h.revision)}>
                  {h.revision ? '标注 v' + h.revision : '原始转写'}
                </option>
              ))}
            </select>
            <a className="btn" href={link + '/call/' + id}>
              通话回放
            </a>
            <a className="btn primary" href={link + '/annotate/' + id}>
              <AudioLines size={15} />
              音轨标注
            </a>
          </div>
        </div>
        <Scores
          items={[
            ['时间质检', data.risks ? data.risks + ' 项异常' : '通过'],
            ['最长静默', display(data.longest_ms, 'ms')],
            ['抢话次数', String(data.overlaps.length)],
            ['意图匹配', judged.length ? correct.length + ' / ' + judged.length : '待标注'],
          ]}
        />
        <p>
          每轮响应不超过 {data.limits.response_limit_ms} ms，连续静默不超过 {data.limits.silence_limit_ms}{' '}
          ms，允许抢话 {data.limits.interruption_limit} 次。客户轮次未见回复也计入异常。
        </p>
        {data.tags.length > 0 && (
          <div className="row">
            {data.tags.map((t) => (
              <span className="badge" key={t}>
                {t}
              </span>
            ))}
          </div>
        )}
        {data.gaps.map((g) => (
          <div className="wb-callout warn" key={g.start_ms}>
            静默超时　{fmt(g.start_ms)} – {fmt(g.end_ms)}　共 {g.duration_ms} ms
          </div>
        ))}
        {data.overlaps.map((g) => (
          <div className="wb-callout warn" key={g.start_ms}>
            第 {g.turn} 轮 · 坐席抢话　{fmt(g.start_ms)} – {fmt(g.end_ms)}　重叠 {g.end_ms - g.start_ms} ms
          </div>
        ))}
      </section>
      <section className={'panel ' + s.stack}>
        <div className={s.spread}>
          <h2>
            <Clock3 />
            逐轮判定与意图关联
          </h2>
          <a href={link + '/intents'}>
            评测规则 v{data.rule_version}
            <ArrowRight size={14} />
          </a>
        </div>
        {data.turns.map((t) => (
          <article id={'turn-' + t.turn} className={s.line} key={t.turn}>
            <div className={s.spread}>
              <b>
                第 {t.turn} 轮　
                <small>
                  {fmt(t.start_ms)} – {fmt(t.end_ms)}
                </small>
              </b>
              <div className="row">
                {t.related_turns.map((n) => (
                  <button
                    key={n}
                    className="ghost"
                    onClick={() =>
                      document.getElementById('turn-' + n)?.scrollIntoView({ block: 'center' })
                    }
                  >
                    关联第 {n} 轮
                  </button>
                ))}
                {t.flags.map((f) => (
                  <span className="badge warn" key={f}>
                    {f}
                  </span>
                ))}
              </div>
            </div>
            {t.exchanges?.length ? (
              <>
                {t.exchanges.map((x) => (
                  <p key={x.start_ms}>
                    <b>
                      {fmt(x.start_ms)} · {x.intent || '未命中'}
                    </b>
                    　{x.text}　
                    {t.expected && !x.marked && t.exchanges?.some((part) => part.marked) && (
                      <span className="badge warn">本次发言待标注</span>
                    )}
                    <span
                      className={
                        x.response_ms == null || x.response_ms > data.limits.response_limit_ms ? 'warn' : ''
                      }
                    >
                      {x.response_ms == null
                        ? '这次发言后未获回复'
                        : '响应 ' + display(x.response_ms, 'ms')}
                    </span>
                  </p>
                ))}
                <small>
                  各次发言分别核对回复。修改人工意图会覆盖整轮，若需分别确认，请在音轨标注中拆分轮次。
                </small>
              </>
            ) : (
              <p>{t.text || '坐席发言'}</p>
            )}
            <div className={s.turn}>
              {!t.exchanges?.length && (
                <span>
                  响应 <b>{display(t.response_ms, 'ms')}</b>
                </span>
              )}
              <span>
                机筛 <b>{t.intent || '未命中'}</b>{' '}
                {t.inherited
                  ? '沿用第 ' + t.inherited + ' 轮'
                  : t.keywords.length
                    ? '· 命中「' + t.keywords.join('、') + '」'
                    : ''}
              </span>
              <span>
                人工 <b>{t.expected || '未标注'}</b>
              </span>
              {t.expected && t.text && (
                <span className={'badge ' + (t.expected === t.intent ? 'good' : 'warn')}>
                  {t.expected === t.intent ? '匹配' : '不匹配'}
                </span>
              )}
            </div>
          </article>
        ))}
        <small>优先匹配当前轮的客户原话。没有直接命中时，只沿人工指定的前序轮次继承最近的机器意图。</small>
      </section>
      <section className={'panel ' + s.stack}>
        <h2>
          <GitCompare />
          原始转写与人工修订
        </h2>
        {a ? (
          <>
            <Scores
              items={[
                ['字错率 CER', display(a.cer, '%')],
                ['编辑距离 / 参考字数', (a.edits ?? '—') + ' / ' + a.characters],
                ['角色时间一致率', display(a.role_accuracy, '%')],
                ['一致 / 有声时长', a.matched_ms + ' / ' + a.voiced_ms + ' ms'],
              ]}
            />
            <p>
              以本次人工修订为参考，忽略大小写、标点和空白。角色按时间片对比双方发声集合，静默不参与。
              {a.reason}
            </p>
          </>
        ) : (
          <p>保存标注后可查看字错率和角色时间一致率。原始转写不与自身比较。</p>
        )}
        <div className={s.spread}>
          <small>本报告按选中修订和当前意图规则计算，不改写合同原始回执。</small>
          <a href={'#cases/new/' + data.sample_id}>
            新建问题单 <ArrowRight size={14} />
          </a>
        </div>
      </section>
    </div>
  )
}

type Trial = {
  before: Score
  after: Score
  fixed: number
  regressed: number
  changed: number
  preview: string
  changes: { id: string; title: string; turn: number; before: string; after: string; expected: string }[]
}
function scorecard(score: Score) {
  return (
    <Scores
      items={[
        ['人工已判 / 客户轮次', score.known + ' / ' + score.total],
        ['准确率', display(score.accuracy, '%')],
        ['精确率', display(score.precision, '%')],
        ['微平均 F1', display(score.f1, '%')],
      ]}
    />
  )
}
type LabProps = Context & { initialIntent: string }
export function IntentLab(props: LabProps) {
  const state = useResource<IntentInfo>(props.api, props.path + '/intents')
  return state.data ? <Editor {...props} info={state.data} /> : <Pending {...state} />
}
function Editor({ api, path, link, info, refresh, toast, initialIntent }: LabProps & { info: IntentInfo }) {
  const [rules, setRules] = useState(() =>
    info.rules.map((r) => ({ intent: r.intent, words: r.keywords.join('，') })),
  )
  const [trial, setTrial] = useState<Trial>()
  const [summary, setSummary] = useState('')
  const [focus, setFocus] = useState(initialIntent)
  const intentNames = [
    ...new Set(
      [...info.rules.map((x) => x.intent), ...info.errors.map((x) => x.expected), initialIntent].filter(
        Boolean,
      ),
    ),
  ]
  const original = info.rules.map((r) => ({ intent: r.intent, words: r.keywords.join('，') }))
  const changed = JSON.stringify(rules) !== JSON.stringify(original)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const id = useRef('')
  function update(next: typeof rules) {
    setRules(next)
    setSummary('')
    setTrial(undefined)
    setError('')
    id.current = ''
  }
  async function suggest() {
    setBusy(true)
    setError('')
    try {
      const response = await api<{
        revision: number
        rules: Rule[]
        trial: Trial
        summary: string
        target_fixed: number
        target_errors: number
      }>(path + '/intents/suggest' + (focus ? '?intent=' + encodeURIComponent(focus) : ''))
      if (response.revision !== info.revision) {
        setError('规则已更新，请刷新项目后重试。')
        return
      }
      update(response.rules.map((r) => ({ intent: r.intent, words: r.keywords.join('，') })))
      setTrial(response.trial)
      setSummary(
        (focus
          ? '「' +
            focus +
            '」修复 ' +
            response.target_fixed +
            ' / ' +
            response.target_errors +
            ' 个错判轮次。'
          : '') + response.summary,
      )
    } catch (e) {
      setError(describe(e))
    } finally {
      setBusy(false)
    }
  }
  async function submit(apply: boolean) {
    const candidate: Rule[] = rules.map((r) => ({
      intent: r.intent.trim(),
      keywords: r.words
        .split(/[,，;；、\n]/)
        .map((w) => w.trim())
        .filter(Boolean),
    }))
    const unique = (words: string[]) => new Set(words.map((x) => x.toLowerCase())).size === words.length
    if (
      candidate.some((x) => !x.intent || !x.keywords.length) ||
      !unique(candidate.map((r) => r.intent)) ||
      !unique(candidate.flatMap((r) => r.keywords))
    ) {
      setError('请填全意图和关键词。意图名和关键词均不能重复。')
      return
    }
    const body = { previous: info.revision, rules: candidate }
    setBusy(true)
    setError('')
    try {
      if (apply && trial) {
        if (!id.current) id.current = crypto.randomUUID()
        const response = await api<{ revision: number }>(path + '/intents/publish', {
          method: 'POST',
          body: { ...body, preview: trial.preview, operation: id.current },
        })
        toast('已启用本项目意图规则 v' + response.revision, 'success')
        refresh()
      } else {
        setTrial(undefined)
        setTrial(await api<Trial>(path + '/intents/preview', { method: 'POST', body }))
      }
    } catch (e) {
      setError(describe(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={s.stack}>
      <section className={'panel ' + s.stack}>
        <h2>
          <ScanSearch />
          意图评测 · 规则 v{info.revision}
        </h2>
        {scorecard(info.score)}
        <small>
          仅比较已标注意图的客户轮次。未命中计入漏判，未标注排除。准确率按全部已判轮次计算，精确率按其中机器已命中的轮次计算。
        </small>
        {!info.score.known && (
          <div className="wb-callout">
            尚无人工意图参考。先进入通话标注客户意图，再评估规则。当前只能预览机器分类变化。
          </div>
        )}
        {info.errors.length > 0 && (
          <details>
            <summary>查看不匹配示例（最多 20 项）</summary>
            {info.errors.map((e, i) => (
              <p key={i}>
                <a href={link + '/quality/' + e.id}>{e.title}</a>　{e.intent || '未命中'} → 人工{' '}
                {e.expected}
              </p>
            ))}
          </details>
        )}
      </section>
      <section className={'panel ' + s.stack}>
        <div className={s.spread}>
          <h2>
            <GitCompare />
            意图规则调优
          </h2>
          {info.history.length > 0 && (
            <select
              disabled={busy}
              aria-label="从历史版本恢复草稿"
              value=""
              onChange={(e) => {
                const h = info.history.find((x) => x.revision === Number(e.target.value))
                if (h) update(h.rules.map((x) => ({ intent: x.intent, words: x.keywords.join('，') })))
              }}
            >
              <option value="">从历史版本恢复草稿</option>
              {info.history.map((h) => (
                <option key={h.revision} value={h.revision}>
                  v{h.revision} · {time(h.created_at)}
                </option>
              ))}
            </select>
          )}
        </div>
        <p>
          每行一个意图，关键词用逗号分隔。按从上到下的顺序取首个命中。回放只使用当前合同版本的可见客户轮次。
        </p>
        <div className={s.spread}>
          <label>
            优化目标　
            <select
              aria-label="优化目标意图"
              value={focus}
              disabled={busy || changed}
              onChange={(e) => {
                setFocus(e.target.value)
                setError('')
              }}
            >
              <option value="">全部意图</option>
              {intentNames.map((n) => (
                <option key={n}>{n}</option>
              ))}
            </select>
          </label>
          <a href={link + '/progress/' + encodeURIComponent(focus)}>
            查看迭代进度 <ArrowRight size={14} />
          </a>
          <small>
            自动寻找对目标意图有修复、且全部已标注轮次无新增错判的顺序或关键词调整。手工编辑的候选按全项目回放。
          </small>
          {changed ? (
            <button onClick={() => update(original)} disabled={busy}>
              还原当前规则
            </button>
          ) : (
            <button onClick={suggest} disabled={busy || !info.score.known}>
              <ScanSearch size={15} />
              自动寻找改进规则
            </button>
          )}
        </div>
        {summary && (
          <div className="wb-callout" role="status">
            {summary} 可在下方核对回放结果。
          </div>
        )}
        <fieldset className={s.ruleList} disabled={busy}>
          {rules.map((r, i) => (
            <div className={s.rule} key={i}>
              <input
                aria-label={'意图名称 ' + (i + 1)}
                placeholder="意图名称"
                value={r.intent}
                maxLength={80}
                onChange={(e) =>
                  update(rules.map((x, j) => (i === j ? { ...x, intent: e.target.value } : x)))
                }
              />
              <input
                aria-label={'关键词 ' + (i + 1)}
                placeholder="关键词，以逗号分隔"
                value={r.words}
                onChange={(e) =>
                  update(rules.map((x, j) => (i === j ? { ...x, words: e.target.value } : x)))
                }
              />
              <button
                aria-label={'上移规则 ' + (i + 1)}
                disabled={!i}
                onClick={() => {
                  const next = [...rules]
                  next.splice(i, 1)
                  next.splice(i - 1, 0, r)
                  update(next)
                }}
              >
                上移
              </button>
              <button
                aria-label={'移除规则 ' + (i + 1)}
                className="ghost"
                disabled={rules.length === 1}
                onClick={() => update(rules.filter((_, j) => i !== j))}
              >
                <Trash2 size={15} />
              </button>
            </div>
          ))}
        </fieldset>
        <div className={s.spread}>
          <button
            disabled={rules.length >= 40 || busy}
            onClick={() => update([...rules, { intent: '', words: '' }])}
          >
            <Plus size={14} />
            新增意图
          </button>
          <button className="primary" disabled={busy} onClick={() => submit(false)}>
            <Play size={15} />
            回放候选规则
          </button>
        </div>
        {error && (
          <p className="err" role="alert">
            {error}
          </p>
        )}
        {trial && (
          <div className={s.stack}>
            <h2>候选回放结果</h2>
            {scorecard(trial.after)}
            <p>
              分类变化 {trial.changed} 轮，已判中修复 {trial.fixed} 轮，退化 {trial.regressed} 轮。
              {trial.fixed < trial.regressed
                ? '已拦截净退化。'
                : '启用仅更新本版合同的本地机筛规则，业务目标需另行复测。'}
            </p>
            {trial.changes.map((c) => (
              <div key={c.id + '/' + c.turn} className={s.spread}>
                <a href={link + '/quality/' + c.id}>
                  {c.title} · 第 {c.turn} 轮
                </a>
                <span>
                  {c.before || '未命中'} → {c.after || '未命中'}　人工 {c.expected || '未标注'}
                </span>
              </div>
            ))}
            {trial.changed > 50 && <small>仅展示前 50 项变化。</small>}
            <div>
              <button
                className="primary"
                disabled={busy || trial.fixed < trial.regressed}
                onClick={() => submit(true)}
              >
                <Save size={15} />
                启用本项目规则
              </button>
            </div>
          </div>
        )}
      </section>
    </div>
  )
}

type Cycle = {
  id: string
  project_id: string
  version: number
  closed_at: string | null
  active: boolean
  restricted: boolean
  status: State | 'collecting'
  created_at: string
  action: string
  min_new_calls: number
  baseline: Report | null
  observation: Report | null
}
type CycleLookup = { operation: string } | { cycle_id: string }
type CycleReceipt = CycleLookup & { cycle: Cycle | null }

function CycleChanges({
  baseline,
  observation,
  ready,
}: {
  baseline: Report
  observation: Report
  ready: boolean
}) {
  // The frozen metric status already includes the contract's count and coverage gates.
  const measured = (m: Metric) => m.status === 'pass' || m.status === 'fail'
  return (
    <div className={s.cycleChanges}>
      <DeltaLegend candidate="复测观察组" />
      {[observation.north_star, ...observation.guards].map((metric) => {
        const primary = metric === observation.north_star
        const prior = primary ? baseline.north_star : baseline.guards.find((g) => g.key === metric.key)
        const comparable =
          prior !== undefined &&
          prior.key === metric.key &&
          prior.unit === metric.unit &&
          prior.op === metric.op &&
          prior.definition === metric.definition &&
          prior.threshold === metric.threshold
        const judged = comparable && ready && measured(prior) && measured(metric)
        return (
          <div
            key={metric.key}
            role="group"
            aria-label={metric.label + '复测变化'}
            className={s.cycleChange}
          >
            <div>
              <strong>{metric.label}</strong>
              <small>
                {comparable
                  ? `可判 ${prior.known} / ${prior.total} → ${metric.known} / ${metric.total} 通`
                  : '缺少同口径基线'}
              </small>
            </div>
            <span>
              {display(comparable ? prior.value : null, metric.unit)} → {display(metric.value, metric.unit)}
            </span>
            <MetricDelta
              baseline={comparable ? prior.value : null}
              candidate={metric.value}
              unit={metric.unit}
              direction={judged ? metric.op : undefined}
            />
            {primary ? (
              <span className="badge">主指标</span>
            ) : (
              <span className={tone(metric.status)}>{result(metric.status)}</span>
            )}
          </div>
        )
      })}
    </div>
  )
}

function pendingCycle(key: string): CycleLookup | undefined {
  try {
    const value = sessionStorage.getItem(key)
    if (value && /^cycle_[A-Za-z0-9_-]{1,120}$/.test(value)) return { cycle_id: value }
    if (value && /^[a-f0-9-]{36}$/.test(value)) return { operation: value }
  } catch {
    // Keep the in-memory check usable when browser storage is unavailable.
  }
}

export function Cycles({ api, path, board, refresh, toast, link, user }: Context) {
  const url = path + '/cycles'
  const [trail, setTrail] = useState<string[]>([])
  const before = trail.at(-1)
  const list = useResource<{
    items: Cycle[]
    scope_restricted?: boolean
    before?: string
    active_cycle?: Cycle | null
  }>(api, before ? url + '?before=' + encodeURIComponent(before) : url)
  const [action, setAction] = useState('')
  const [minimum, setMinimum] = useState(String(board.contract.min_calls))
  const storageKey = JSON.stringify(['fdg.voice.cycle', user.tenant, user.id, path])
  const [pending, setPending] = useState(() => pendingCycle(storageKey))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const operation = useRef({ payload: '', id: '' })
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const latest = before && (
    <button disabled={busy} onClick={() => setTrail([])}>
      返回最新复测
    </button>
  )
  if (!list.data)
    return (
      <div className={s.stack}>
        {latest}
        <Pending {...list} />
      </div>
    )
  const { items, before: next, active_cycle: pinned } = list.data
  const active = pinned ?? items.find((c) => c.active)
  const rows = pinned ? [pinned, ...items] : items

  function remember(lookup?: CycleLookup) {
    setPending(lookup)
    try {
      // No action text, call material or aggregate is kept across reloads.
      if (lookup)
        sessionStorage.setItem(storageKey, 'operation' in lookup ? lookup.operation : lookup.cycle_id)
      else sessionStorage.removeItem(storageKey)
    } catch {
      // Private browsing may disable storage.
    }
  }

  async function reconcile(lookup: CycleLookup, write?: { url: string; body: unknown }) {
    if (busy) return
    setBusy(true)
    setError('')
    toast('')
    remember(lookup)
    try {
      let rejection = ''
      if (write) {
        try {
          await api(write.url, { method: 'POST', body: write.body })
        } catch (e) {
          if (e instanceof ApiError && e.status >= 400 && e.status < 500) rejection = describe(e)
        }
      }
      if (!mounted.current) return
      const receipt = await api<CycleReceipt>(url + '/receipt', { method: 'POST', body: lookup })
      if (!mounted.current) return
      const cycle = receipt.cycle
      const starting = 'operation' in lookup
      const matches = starting
        ? 'operation' in receipt && receipt.operation === lookup.operation
        : 'cycle_id' in receipt && receipt.cycle_id === lookup.cycle_id && cycle?.id === lookup.cycle_id
      if (
        !matches ||
        (cycle !== null &&
          (!cycle?.id ||
            cycle.project_id !== board.contract.project_id ||
            cycle.version !== board.contract.version ||
            typeof cycle.active !== 'boolean' ||
            (cycle.active ? cycle.closed_at !== null : !cycle.closed_at)))
      ) {
        throw Error('返回的复测记录与本次操作不符。')
      }
      remember()
      if (!cycle) {
        setError(rejection || '未查到启动记录，请核对调优措施后重试。')
        return
      }
      if (!starting && cycle.active) {
        setError(rejection || '本次复测仍在进行，未确认结束。请核对后重试。')
        return
      }
      if (starting && !cycle.active) {
        toast('原复测已结束，未重新启动。复测编号 ' + cycle.id)
      } else if (cycle.restricted) {
        toast('已核对复测状态，证据范围已变化，请查看隔离提示。')
      } else {
        toast(starting ? '已冻结基线，新增通话会自动复测。' : '复测已结束。', 'success')
      }
      refresh()
    } catch (e) {
      if (!mounted.current) return
      if (e instanceof ApiError && (e.status === 403 || e.status === 401)) {
        toast(describe(e), 'error')
        refresh()
        return
      }
      setError('暂时无法核实操作结果，请先核对本次复测。' + describe(e))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  function start(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (pending || busy) return
    const f = new FormData(e.currentTarget)
    const body = { action: f.get('action'), min_new_calls: Number(f.get('min_new_calls')) }
    const payload = JSON.stringify(body)
    if (operation.current.payload !== payload) operation.current = { payload, id: crypto.randomUUID() }
    const lookup = { operation: operation.current.id }
    void reconcile(lookup, { url, body: { ...body, ...lookup } })
  }
  return (
    <div className={s.stack}>
      <section className={'panel ' + s.stack}>
        <div className={s.spread}>
          <h2>
            <ClipboardCheck />
            按合同目标复测
          </h2>
          <button disabled={busy} onClick={refresh}>
            刷新结果
          </button>
        </div>
        <p>
          先落实整改措施，再冻结当前基线。同版通话按导入顺序分组，首次补录的旧通话也可能进入观察组。同一项目内，录音和业务事实相同的通话只计一次。换合同版本或修改转写不会增加复测样本。
        </p>
        {list.data.scope_restricted ? (
          <p role="status">
            工作区当前仅会话可见，无法核对本版合同的业务指标。恢复业务回执权限后，请刷新结果，再继续复测。
          </p>
        ) : !active && !before ? (
          <form className={s.stack} onSubmit={start}>
            <label className="field">
              已实施的调优措施
              <textarea
                required
                name="action"
                value={action}
                onChange={(e) => setAction(e.target.value)}
                rows={2}
                minLength={2}
                maxLength={1000}
                placeholder="例如 先识别维修进度诉求并查单，再判断是否需要转人工"
              />
            </label>
            <div className={s.spread}>
              <label className="field">
                最少新增可判通话数
                <input
                  name="min_new_calls"
                  type="number"
                  min={1}
                  max={1000000}
                  required
                  value={minimum}
                  onChange={(e) => setMinimum(e.target.value)}
                />
              </label>
              <button className="primary" disabled={busy || !!pending || !board.report.total}>
                冻结基线并启动复测
              </button>
            </div>
          </form>
        ) : active ? (
          <a href={link + '/import'}>
            导入整改后的通话 <ArrowRight size={15} />
          </a>
        ) : (
          <p>当前没有进行中的复测。返回最新复测后可启动新一期。</p>
        )}
        {error && (
          <p role="alert" className="err">
            {error}
          </p>
        )}
        {pending && !busy && !list.data.scope_restricted && (
          <div className={s.spread}>
            <span>上次操作待核对。只读取原复测记录，不会重复提交。</span>
            <button onClick={() => void reconcile(pending)}>核对本次复测</button>
          </div>
        )}
        <small>观察组同时受合同最低证据要求约束。前后变化用于复核，不代表因果关系或正式验收。</small>
      </section>
      {(before || next) && (
        <nav aria-label="复测历史翻页" className={'panel ' + s.spread}>
          <span role="status">
            第 {trail.length + 1} 页 · {items.length} 次复测{pinned ? '，另置顶当前复测' : ''}
          </span>
          <div className="row">
            {latest}
            {trail.length > 1 && (
              <button disabled={busy} onClick={() => setTrail(trail.slice(0, -1))}>
                较新一页
              </button>
            )}
            {next && (
              <button disabled={busy} onClick={() => setTrail([...trail, next])}>
                查看更早复测
              </button>
            )}
          </div>
        </nav>
      )}
      {rows.map((c) => (
        <section key={c.id} className={'panel ' + s.stack}>
          <div className={s.spread}>
            <h2>
              {c.active ? '复测进行中' : '复测已结束'} · {time(c.created_at)}
            </h2>
            <span className={c.status === 'collecting' ? 'badge' : tone(c.status)}>
              {c.status === 'collecting' ? '采集中' : result(c.status)}
            </span>
          </div>
          <b>{c.action}</b>
          <small>
            复测编号 <span style={{ overflowWrap: 'anywhere' }}>{c.id}</span>
          </small>
          {!list.data?.scope_restricted && !c.restricted && c.baseline && c.observation ? (
            <>
              <Scores
                items={[
                  [
                    '基线 · ' + c.baseline.north_star.label,
                    display(c.baseline.north_star.value, c.baseline.north_star.unit),
                  ],
                  ['观察组', display(c.observation.north_star.value, c.observation.north_star.unit)],
                  ['已新增通话', String(c.observation.total)],
                  ['可判 / 最少', c.observation.north_star.known + ' / ' + c.min_new_calls],
                ]}
              />
              <CycleChanges
                baseline={c.baseline}
                observation={c.observation}
                ready={
                  (c.status === 'pass' || c.status === 'fail') &&
                  c.observation.north_star.known >= c.min_new_calls
                }
              />
            </>
          ) : (
            <p>证据范围已变化，该组历史指标已隔离。</p>
          )}
          {c.active && !list.data?.scope_restricted && (
            <details>
              <summary>结束本次复测</summary>
              <p>结束后不再计入新增通话，保留当前结果和历史。</p>
              <button
                disabled={busy || !!pending}
                onClick={() =>
                  void reconcile(
                    { cycle_id: c.id },
                    { url: '/api/voice/cycles/' + c.id + '/close', body: {} },
                  )
                }
              >
                确认结束复测
              </button>
            </details>
          )}
        </section>
      ))}
    </div>
  )
}
