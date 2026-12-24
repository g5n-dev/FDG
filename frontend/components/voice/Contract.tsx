import { useRef, useState, type FormEvent } from 'react'
import { ArrowLeft, CalendarDays, FileSignature, ShieldCheck, Star, Timer } from 'lucide-react'
import type { WorkspaceProps } from '../../lib/types'
import { describe } from '../../lib/api'
import { base, route, type Projects, type Contract, type Context, display, target } from './model'
import { time } from '../evidence/shared'
import { DateRangeFields, type DateRange } from '../ui/DateRangeFields'
import dates from '../ui/DateRange.module.css'
import s from './Voice.module.css'

const defaults: Record<string, number> = {
  autonomous_rate: 80,
  resolution_rate: 90,
  transfer_rate: 20,
  response_p95_ms: 1500,
  silence_p95_ms: 3000,
  interruption_rate: 10,
}

// Use the contract's business calendar even when the reviewer is abroad.
function period(months: 1 | 3 | 12): DateRange {
  const parts = new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: 'numeric',
  }).formatToParts(new Date())
  const year = Number(parts.find((part) => part.type === 'year')!.value)
  const month = Number(parts.find((part) => part.type === 'month')!.value) - 1
  const start = Math.floor(month / months) * months
  return [
    new Date(Date.UTC(year, start, 1)).toISOString().slice(0, 10),
    new Date(Date.UTC(year, start + months, 0)).toISOString().slice(0, 10),
  ]
}

export function ContractForm({
  projects,
  old,
  api,
  user,
  go,
}: WorkspaceProps & { projects: Projects; old?: Contract }) {
  const [primary, setPrimary] = useState(
    old?.north_star.key ?? (user.mode === 'io' ? 'response_p95_ms' : 'autonomous_rate'),
  )
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      projects.metrics.map((d) => [
        d.key,
        String(
          [old?.north_star, ...(old?.guards ?? [])].find((g) => g?.key === d.key)?.threshold ??
            defaults[d.key],
        ),
      ]),
    ),
  )
  const [guards, setGuards] = useState(
    old?.guards.map((g) => g.key) ??
      ['transfer_rate', 'response_p95_ms', 'silence_p95_ms', 'interruption_rate'].filter(
        (k) => k !== primary,
      ),
  )
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const receipt = useRef({ data: '', id: '' })
  const rules = projects.metrics.filter(
    (m) => user.mode !== 'io' || !['autonomous_rate', 'resolution_rate'].includes(m.key),
  )
  const current = rules.find((m) => m.key === primary)!
  const [range, setRange] = useState<DateRange>(() => (old ? [old.start_date, old.end_date] : period(12)))
  const rangeError = range[0] && range[1] && range[1] < range[0] ? '考核结束日不能早于开始日。' : undefined
  function threshold(m: typeof current) {
    return (
      <label className={s.threshold}>
        <span>{m.op === 'gte' ? '≥' : '≤'}</span>
        <input
          type="number"
          aria-label={m.label + '目标值'}
          min={0}
          max={m.unit === '%' ? 100 : 7200000}
          step={0.01}
          required
          value={values[m.key]}
          onChange={(e) => setValues({ ...values, [m.key]: e.target.value })}
        />
        <span>{m.unit}</span>
      </label>
    )
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (busy || rangeError) return
    const fields = Object.fromEntries(new FormData(e.currentTarget))
    const goal = (key: string) => ({ key, threshold: Number(values[key]) })
    const body = {
      ...fields,
      previous: old?.version ?? 0,
      north_star: goal(primary),
      guards: guards.filter((k) => k !== primary).map(goal),
      ...Object.fromEntries(
        ['min_calls', 'min_coverage', 'response_limit_ms', 'silence_limit_ms', 'interruption_limit'].map(
          (k) => [k, Number(fields[k])],
        ),
      ),
    }
    const data = JSON.stringify(body)
    if (receipt.current.data !== data) receipt.current = { data, id: crypto.randomUUID() }
    setError('')
    setBusy(true)
    try {
      const created = await api<Contract>(old ? base + '/' + old.project_id + '/contracts' : base, {
        method: 'POST',
        body: { ...body, operation: receipt.current.id },
      })
      go(route(created))
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy(false)
    }
  }
  const back = old ? '#' + route(old) + '/contract' : '#voice'
  return (
    <div className={s.stack}>
      <a className={s.back} href={back}>
        <ArrowLeft size={15} />
        返回语音客服
      </a>
      <div>
        <h1>{old ? '新增合同版本' : '新建语音项目'}</h1>
        <p className="muted">
          {old
            ? '保留旧版目标、通话和复测记录。新版本单独核算。'
            : '先确定项目合同中的核心结果，再设定服务质量底线。'}
        </p>
      </div>
      <form className={s.stack} onSubmit={save}>
        <section className={'panel ' + s.stack}>
          <h2>
            <FileSignature />
            项目与合同
          </h2>
          <div className={s.two}>
            <label className="field">
              项目名称
              <input
                required
                name="name"
                maxLength={100}
                defaultValue={old?.name}
                placeholder="例如 智能客服 · 综合服务热线"
              />
            </label>
            <label className="field">
              合同编号
              <input
                required
                name="contract_no"
                maxLength={100}
                defaultValue={old?.contract_no}
                placeholder="项目合同或补充协议编号"
              />
            </label>
          </div>
          <div className={dates.group}>
            <div className={dates.caption}>
              <div className={dates.summary}>
                <CalendarDays size={16} aria-hidden />
                考核日期 <small>上海时间 · 含首尾两日</small>
              </div>
              <div className={dates.shortcuts}>
                <button type="button" onClick={() => setRange(period(1))}>
                  本月
                </button>
                <button type="button" onClick={() => setRange(period(3))}>
                  本季度
                </button>
                <button type="button" onClick={() => setRange(period(12))}>
                  今年
                </button>
                {old && (
                  <button type="button" onClick={() => setRange([old.start_date, old.end_date])}>
                    恢复原日期
                  </button>
                )}
              </div>
            </div>
            <DateRangeFields
              type="date"
              labels={['考核开始日', '考核结束日']}
              names={['start_date', 'end_date']}
              value={range}
              onChange={setRange}
              required
              error={rangeError}
            />
          </div>
          <label className="field">
            条款编号与原文
            <textarea
              name="clause"
              required
              maxLength={1500}
              rows={3}
              defaultValue={old?.clause}
              placeholder="摘录合同中的业务目标、验收范围和约定口径。请勿填写个人信息。"
            />
          </label>
        </section>
        <div className={`${s.two} ${s.contractGoals}`}>
          <section className={'panel ' + s.stack}>
            <h2>
              <Star />
              北极星目标
            </h2>
            <label className="field">
              主指标
              <select
                value={primary}
                onChange={(e) => {
                  setPrimary(e.target.value)
                  setGuards(guards.filter((k) => k !== e.target.value))
                }}
              >
                {rules.map((m) => (
                  <option key={m.key} value={m.key}>
                    {m.label}
                  </option>
                ))}
              </select>
            </label>
            <div className={s.spread}>
              <b>合同目标值</b>
              {threshold(current)}
            </div>
            <div className="wb-callout">{current.definition}</div>
            <div className={s.two}>
              <label className="field">
                最少可判通话数
                <input
                  required
                  name="min_calls"
                  type="number"
                  min={1}
                  max={1000000}
                  defaultValue={old?.min_calls ?? 30}
                />
              </label>
              <label className="field">
                最低证据覆盖率（%）
                <input
                  required
                  name="min_coverage"
                  type="number"
                  min={0}
                  max={100}
                  defaultValue={old?.min_coverage ?? 90}
                />
              </label>
            </div>
            <small>
              各项单独检查样本数和覆盖率。缺证不计入达标分子或可判分母。所有预填值都需要按合同核对。
            </small>
          </section>
          <section className={'panel ' + s.stack}>
            <h2>
              <ShieldCheck />
              合同护栏
            </h2>
            {rules
              .filter((m) => m.key !== primary)
              .map((m) => (
                <div key={m.key} className={s.spread}>
                  <label className={s.check}>
                    <input
                      type="checkbox"
                      checked={guards.includes(m.key)}
                      onChange={(e) =>
                        setGuards(e.target.checked ? [...guards, m.key] : guards.filter((k) => k !== m.key))
                      }
                    />
                    {m.label}
                  </label>
                  {guards.includes(m.key) && threshold(m)}
                </div>
              ))}
            <small>所有已选护栏须同时达标。P95 取从小到大排序后第 ⌈0.95 × 可判通话数⌉ 个值。</small>
          </section>
        </div>
        <section className={'panel ' + s.stack}>
          <h2>
            <Timer />
            单通时间质检
          </h2>
          <div className={s.three}>
            {(
              [
                ['response_limit_ms', '每轮响应上限（ms）', 1500],
                ['silence_limit_ms', '连续静默上限（ms）', 3000],
                ['interruption_limit', '每通允许抢话次数', 0],
              ] as const
            ).map(([k, label, initial]) => (
              <label className="field" key={k}>
                {label}
                <input
                  type="number"
                  required
                  name={k}
                  min={k === 'interruption_limit' ? 0 : 1}
                  max={k === 'interruption_limit' ? 1000 : 7200000}
                  defaultValue={old?.[k] ?? initial}
                />
              </label>
            ))}
          </div>
          <small>超出上限的时间段进入质检清单。合同达标结论按上方主指标和护栏计算。</small>
        </section>
        {error && (
          <p role="alert" className="err">
            {error}
          </p>
        )}
        <div className={s.end}>
          <a className="btn" href={back}>
            取消
          </a>
          <button className="primary" disabled={busy || !!rangeError}>
            {busy ? '正在保存…' : old ? '保存为新版本' : '创建项目并关联目标'}
          </button>
        </div>
      </form>
    </div>
  )
}

export function ContractView({ board, link }: Context) {
  const { contract: c, report: r } = board
  return (
    <section className={'panel ' + s.stack}>
      <div className={s.spread}>
        <h2>
          <FileSignature />
          {c.contract_no} · v{c.version}
        </h2>
        {c.version === board.versions[0].version ? (
          <a className="btn" href={link + '/revise'}>
            新增合同版本
          </a>
        ) : (
          <span className="badge">历史版本</span>
        )}
      </div>
      <div className={s.quote}>{c.clause}</div>
      <p>
        考核期 {c.start_date} 至 {c.end_date}，按上海时间的通话开始日归属，含首尾两日。每项至少{' '}
        {c.min_calls} 通可判，覆盖率至少 {c.min_coverage}%。
      </p>
      {[r.north_star, ...r.guards].map((m, i) => (
        <div key={m.key} className={s.line}>
          <b>
            {i === 0 ? '北极星 · ' : ''}
            {m.label} {target(m)}
          </b>
          <p>
            {m.definition} 本期可判 {m.known} / {m.total}，当前值 {display(m.value, m.unit)}。
          </p>
        </div>
      ))}
      <p>
        每轮响应上限 {c.response_limit_ms} ms，连续静默上限 {c.silence_limit_ms} ms，每通允许抢话{' '}
        {c.interruption_limit} 次。人工标注用于校核转写和质检，合同指标保留原始导入时点与回执。
      </p>
      <small>
        {c.actor} 于 {time(c.created_at)} 创建此版本。历史通话不会随合同修订移入新版本。
      </small>
    </section>
  )
}
