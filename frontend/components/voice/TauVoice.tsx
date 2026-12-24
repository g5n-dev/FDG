'use client'

import { AudioLines, Download, FileChartColumn, Upload } from 'lucide-react'
import { useRef, useState, type FormEvent } from 'react'
import { describe } from '../../lib/api'
import type { Api } from '../../lib/types'
import { Pending, time, useResource } from '../evidence/shared'
import { display } from './model'
import v from './Voice.module.css'
import s from './TauVoice.module.css'

type Cell = {
  domain: string
  locale: string
  tasks: number
  scored_tasks: number
  expected_trials: number
  scored_trials: number
  passed_trials: number
  error_trials: number
  unscored_trials: number
  missing_trials: number
  observed_score: number | null
  complete: boolean
  pass_hat_k: Record<string, number>
}
type TaskSummary = Omit<Cell, 'domain' | 'locale'> & { cells: Cell[] }
type Interaction = {
  response_latency_mean: number | null
  yield_latency_mean: number | null
  response_rate: number | null
  yield_rate: number | null
  agent_interruption_rate: number | null
  selectivity_backchannel: number | null
  selectivity_vocal_tic: number | null
  selectivity_non_directed: number | null
  counts: {
    n_simulations: number
    response_total: number
    yield_total: number
    backchannel_total: number
    vocal_tic_total: number
    non_directed_total: number
    agent_interrupts_count: number
  }
}
type Entry = { id: string; name: string; created_at: string }
type Run = Entry & {
  report: {
    task: TaskSummary | null
    interaction: Interaction | null
    submitted_trajectories?: number
    tick_duration_seconds?: number
  }
}

const limit = 12 * 1024 * 1024
const percent = (value: number | null) => (value == null ? '—' : display(100 * value, '%'))
const seconds = (value: number | null) => (value == null ? '—' : display(1000 * value, 'ms'))

async function parseFile(file: File) {
  const contents = await file.text()
  try {
    const value: unknown = JSON.parse(contents)
    if (value && typeof value === 'object' && !Array.isArray(value)) return value
  } catch {
    throw Error(file.name + ' 无法解析，请检查 JSON 格式。')
  }
  throw Error(file.name + ' 的顶层应为 JSON 对象。')
}

function TaskResults({ task }: { task: TaskSummary }) {
  return (
    <section className={v.stack} aria-label="端到端任务结果">
      <div className={v.spread}>
        <h2>
          <FileChartColumn />
          端到端任务成功率
        </h2>
        <span className={'badge ' + (task.complete ? 'good' : 'warn')}>
          {task.complete ? '导入范围已核对' : '导入范围仍有缺项'}
        </span>
      </div>
      <div className={v.stats + ' ' + s.metrics}>
        <div>
          <small>观测成功率</small>
          <b>{percent(task.observed_score)}</b>
        </div>
        <div>
          <small>已评分任务 / 全部</small>
          <b>
            {task.scored_tasks} / {task.tasks}
          </b>
        </div>
        <div>
          <small>已评分试次 / 计划</small>
          <b>
            {task.scored_trials} / {task.expected_trials}
          </b>
        </div>
        <div>
          <small>成功试次</small>
          <b>{task.passed_trials}</b>
        </div>
      </div>
      <small>
        基础设施错误 {task.error_trials} 次 · 未评分 {task.unscored_trials} 次 · 缺失 {task.missing_trials}{' '}
        次。成功率按任务及语言与领域组合逐级等权平均，仅反映导入范围。官方榜单另需完整基准集和官方核验。
      </small>
      {Object.keys(task.pass_hat_k).length > 0 && (
        <div className={v.line}>
          <strong>重复执行稳定性</strong>
          <small>pass^k 表示随机选取同一任务的 k 次试验全部成功的概率。</small>
          <div className={v.turn}>
            {Object.entries(task.pass_hat_k).map(([k, value]) => (
              <span key={k}>
                pass^{k} <b>{percent(value)}</b>
              </span>
            ))}
          </div>
        </div>
      )}
      <div className="table-wrap">
        <table className={v.table} aria-label="按语言和领域统计">
          <thead>
            <tr>
              <th scope="col">语言 · 领域</th>
              <th scope="col">观测成功率</th>
              <th scope="col">已评分任务 / 全部</th>
              <th scope="col">已评分试次 / 计划</th>
              <th scope="col">错误 / 未评分 / 缺失</th>
            </tr>
          </thead>
          <tbody>
            {task.cells.map((cell) => (
              <tr key={JSON.stringify([cell.locale, cell.domain])}>
                <td>
                  <strong>
                    {cell.locale} · {cell.domain}
                  </strong>
                </td>
                <td data-title="观测成功率">{percent(cell.observed_score)}</td>
                <td data-title="已评分任务 / 全部">
                  {cell.scored_tasks} / {cell.tasks}
                </td>
                <td data-title="已评分试次 / 计划">
                  {cell.scored_trials} / {cell.expected_trials}
                </td>
                <td data-title="错误 / 未评分 / 缺失">
                  {cell.error_trials} / {cell.unscored_trials} / {cell.missing_trials}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function InteractionResults({ data }: { data: Interaction }) {
  const { counts } = data
  return (
    <section className={v.stack} aria-label="全双工交互结果">
      <h2>
        <AudioLines />
        全双工交互 · {counts.n_simulations} 通
      </h2>
      <div className={v.stats + ' ' + s.metrics}>
        <div>
          <small>平均响应时延</small>
          <b>{seconds(data.response_latency_mean)}</b>
        </div>
        <div>
          <small>平均让话时延</small>
          <b>{seconds(data.yield_latency_mean)}</b>
        </div>
        <div>
          <small>响应率 · {counts.response_total} 轮</small>
          <b>{percent(data.response_rate)}</b>
        </div>
        <div>
          <small>让话率 · {counts.yield_total} 次打断</small>
          <b>{percent(data.yield_rate)}</b>
        </div>
      </div>
      <div className={v.line}>
        <strong>Agent 抢话 {counts.agent_interrupts_count} 次</strong>
        <small>
          每 100 个可响应用户轮次的抢话次数为{' '}
          {data.agent_interruption_rate == null ? '—' : display(100 * data.agent_interruption_rate)}
          。同一轮可能发生多次。
        </small>
      </div>
      <div className={v.three}>
        {(
          [
            ['简短应和时继续说话', data.selectivity_backchannel, counts.backchannel_total],
            ['正确忽略口头语', data.selectivity_vocal_tic, counts.vocal_tic_total],
            ['正确忽略非指向性发言', data.selectivity_non_directed, counts.non_directed_total],
          ] as const
        ).map(([label, rate, count]) => (
          <div className={v.line} key={label}>
            <small>
              {label} · {count} 次
            </small>
            <b>{percent(rate)}</b>
          </div>
        ))}
      </div>
    </section>
  )
}

function Report({ run }: { run: Run }) {
  function download() {
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(run.report, null, 2)], { type: 'application/json' }),
    )
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = 'fdg-tau-voice-' + run.id + '.json'
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 500)
  }
  return (
    <div className={v.stack}>
      <div className={v.spread}>
        <h2>{run.name}</h2>
        <button onClick={download}>
          <Download size={16} />
          导出汇总 JSON
        </button>
      </div>
      {run.report.task && <TaskResults task={run.report.task} />}
      {run.report.interaction && (
        <>
          <small>
            上传 {run.report.submitted_trajectories} 通，含有效时间片{' '}
            {run.report.interaction.counts.n_simulations} 通。 每个时间片{' '}
            {seconds(run.report.tick_duration_seconds ?? null)}。
          </small>
          <InteractionResults data={run.report.interaction} />
        </>
      )}
    </div>
  )
}

export default function TauVoice({ api, path }: { api: Api; path: string }) {
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const operation = useRef('')
  const pending = useRef(false)
  const history = useResource<{ items: Entry[] }>(api, path)
  const entries = history.data?.items ?? []
  const id = selected || entries[0]?.id
  const detail = useResource<Run>(api, id ? path + '/' + encodeURIComponent(id) : null)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current) return
    const form = event.currentTarget
    const data = new FormData(form)
    const files = (key: string) =>
      data.getAll(key).filter((item): item is File => item instanceof File && !!item.name)
    const results = files('results')
    const trajectories = files('trajectories')
    const name = String(data.get('name') ?? '').trim()
    pending.current = true
    setBusy(true)
    setError('')
    try {
      if (!name) throw Error('请填写评测名称。')
      if (!results.length && !trajectories.length) throw Error('请选择任务结果或交互轨迹。')
      if (results.length > 1 && trajectories.length)
        throw Error('附带交互轨迹时，请选择一个对应的任务结果文件。')
      const all = [...results, ...trajectories]
      if (all.reduce((total, file) => total + file.size, 0) > limit)
        throw Error('文件总量超过 12 MiB，请缩小本次评测范围。')
      operation.current ||= crypto.randomUUID()
      const parsed = await Promise.all(all.map(parseFile))
      const body = {
        id: operation.current,
        name,
        results: parsed.slice(0, results.length),
        trajectories: parsed.slice(results.length),
      }
      if (new Blob([JSON.stringify(body)]).size > limit)
        throw Error('请求超过 12 MiB，请缩小本次评测范围。')
      const run = await api<Run>(path, { method: 'POST', body })
      setSelected(run.id)
      history.reload()
      form.reset()
      operation.current = ''
    } catch (error) {
      setError(describe(error))
    } finally {
      setBusy(false)
      pending.current = false
    }
  }

  return (
    <div className={v.stack}>
      <form
        className={'panel ' + v.stack + ' ' + s.importer}
        aria-label="导入 τ-Voice 评测"
        onSubmit={submit}
        onChange={() => {
          operation.current = ''
        }}
      >
        <div className={s.importHead}>
          <h2>
            <Upload />
            τ-Voice 端到端评测
          </h2>
          <small>离线计算 · 每次请求最多 12 MiB</small>
        </div>
        <small>
          文件将上传至当前工作区，请先移除凭据及无关个人信息。仅保存批次信息、内容指纹和汇总结果。
        </small>
        <fieldset className={s.inputs} disabled={busy}>
          <label>
            评测名称
            <input name="name" maxLength={100} required placeholder="模型、版本和评测批次" />
          </label>
          <label>
            任务结果
            <input name="results" type="file" accept=".json,application/json" multiple />
            <small>选择一个或多个 results.json，每个文件对应一种语言和一个领域。</small>
          </label>
          <label>
            交互轨迹
            <input name="trajectories" type="file" accept=".json,application/json" multiple />
            <small>
              选择 simulations 目录中含 ticks 的 JSON，单独导入按 200 ms
              一帧计算，其他时长请搭配单个任务结果。
            </small>
          </label>
        </fieldset>
        {error && (
          <p role="alert" className="err">
            {error}
          </p>
        )}
        <div className={v.end}>
          <button className="primary" disabled={busy}>
            {busy ? '正在计算…' : '计算并保存报告'}
          </button>
        </div>
      </form>
      {!history.data ? (
        <Pending {...history} />
      ) : (
        entries.length > 0 && (
          <section className={'panel ' + v.stack + ' ' + s.report} aria-label="τ-Voice 评测报告">
            <label className={s.history}>
              历史评测
              <select disabled={busy} value={id} onChange={(event) => setSelected(event.target.value)}>
                {entries.map((entry) => (
                  <option key={entry.id} value={entry.id}>
                    {time(entry.created_at)} · {entry.name}
                  </option>
                ))}
              </select>
            </label>
            {detail.data ? <Report run={detail.data} /> : <Pending {...detail} />}
          </section>
        )
      )}
    </div>
  )
}
