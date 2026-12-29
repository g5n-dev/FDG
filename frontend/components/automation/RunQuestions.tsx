import { useState } from 'react'
import { MessagesSquare, Send } from 'lucide-react'
import { dateObjective, historicalSummary, retryStatus, verifiedRun } from '../../../web/opt_intent.js'
import { active, approvalIssue, label, trafficStatus, type Run } from './model'
import s from './PlanningChat.module.css'

function nextStep(run: Run) {
  const retry = retryStatus(run)
  if (retry) return retry.message
  if (run.eligibility === 'superseded') return '请在交付待办中打开后继快照，旧计划已停止审批。'
  if (approvalIssue(run)) return '请在交付待办中核实依据并重建快照，旧计划无法批准。'
  if (active(run)) return '后台仍在执行，结果会自动刷新。'
  switch (run.state) {
    case 'ready':
      return '核对冻结的目标与预算后，可在上方启动后台迭代。'
    case 'candidate':
      return '请核对候选误报和正确确认，再点击「提交一次独立验收」。'
    case 'approval':
      return verifiedRun(run)
        ? '独立验收与历史复核均通过。请由另一位业务审批人核对计划。'
        : '缺少完整的验收或历史复核结果，请先复核，不能直接审批。'
    case 'handoff':
      return '请查看交接清单，核对原始证据后再新建任务。'
    case 'stable':
      return '当前开发集无需变更。如有新的反例，可补入样本后重新评估。'
    case 'stopped':
    case 'rejected':
    case 'review':
      return '请核对运行记录和停止原因。需要调整目标或预算时，请另建任务。'
    default:
      return '请在审批与实验页核对当前版本和操作记录。'
  }
}

function answer(run: Run, question: string) {
  const q = question.replace(/\s/g, '')
  const traffic = trafficStatus(run)
  const receipt = traffic && `当前${traffic.label}。${traffic.message}`
  if (/帮我.*(?:审批|验收|停止|执行)|批准|上线|发布|分流|重跑|重启|启动|取消任务|停止任务/.test(q))
    return '这里仅查询任务，不会代为操作。' + (receipt || nextStep(run))
  if (run.config.compare_only)
    return '跨来源任务只做比较，没有搜索或验收。请在下方按来源核对结果，需要调优时按单一来源新建任务。'
  if (run.config.objective === dateObjective)
    return '日期与时刻继承需要人工交接，不消耗搜索预算。请按下方样本和金标版本，逐轮核对原话与日期判定，再从交付待办提交日期专用复验。'
  if (/预算|额度|用量|回放.*(?:多少|几条)|剩余|还剩/.test(q)) {
    const limit = run.config.max_replays
    return `回放已用 ${run.used} 条，上限 ${limit} 条，剩余 ${Math.max(0, limit - run.used)} 条。已执行 ${run.rounds.length} / ${run.config.max_rounds} 轮。剩余额度不代表任务可以继续。`
  }
  if (/历史|误报|修复|修正|证据|效果/.test(q)) {
    const observed = run.observed
    const original = observed
      ? `历史原话可判 ${observed.known} 条，其中误报 ${observed.false_claims} 条，另有 ${observed.unknown} 条待核实。`
      : '未保存历史原话判定。'
    return (
      original +
      (run.historical_check
        ? '历史复核结果为' + historicalSummary(run.historical_check) + '。'
        : '尚无历史复核结果，模拟改善不能算作历史修复。')
    )
  }
  if (
    /进度|状态|哪一步|到哪|下一步|接下来|怎么做|怎么办|为什么|原因|停|审批|验收|卡住|失败|回执|租约|重试/.test(
      q,
    )
  ) {
    if (receipt) return receipt
    const reason = approvalIssue(run) || run.storage_retry ? null : run.reason || run.automation?.message
    return [`当前${label(run)}。`, reason, nextStep(run)].filter(Boolean).join(' ')
  }
  return '可以问本次任务的进度、停止原因、剩余预算、历史误报或下一步。'
}

export default function RunQuestions({
  run,
  text,
  setText,
}: {
  run: Run
  text: string
  setText: (draft: string) => void
}) {
  const [question, setQuestion] = useState('')
  function ask(value: string) {
    setQuestion(value.trim())
    setText('')
  }
  const search = !run.config.compare_only && run.config.objective !== dateObjective
  return (
    <section className="panel" data-run-questions aria-label="任务追问">
      <div className={s.header}>
        <h2>
          <MessagesSquare size={17} />
          任务追问
        </h2>
        <small className={s.scope}>本地只读 · 按页面中的 v{run.version} 回答</small>
      </div>
      {question && (
        <div className={s.turn} aria-live="polite">
          <p className={s.question}>{question}</p>
          <p className={s.answer} data-run-answer>
            {answer(run, question)}
          </p>
        </div>
      )}
      <form
        className={s.composer}
        onSubmit={(event) => {
          event.preventDefault()
          if (text.trim()) ask(text)
        }}
      >
        <input
          aria-label="追问本次任务"
          maxLength={300}
          placeholder="例如，下一步怎么做？"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        <button type="submit" className="primary" disabled={!text.trim()}>
          <Send size={15} />
          提问
        </button>
      </form>
      <div className={s.examples}>
        {(search ? ['下一步怎么做？', '还剩多少预算？', '修复了几笔历史误报？'] : ['为什么停下？']).map(
          (item) => (
            <button type="button" key={item} onClick={() => ask(item)}>
              {item}
            </button>
          ),
        )}
      </div>
    </section>
  )
}
