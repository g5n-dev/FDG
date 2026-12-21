import { useId, useRef, useState } from 'react'
import { ArrowRight, Check, ChevronDown, ChevronUp, MessagesSquare, Send, Undo2 } from 'lucide-react'
import { planTurn, recommendation, type Draft, type Evidence } from './planner'
import s from './PlanningChat.module.css'

type Props = { draft: Draft; evidence: Evidence; onApply: (next: Draft) => void }
type Conversation = {
  base: Draft
  turns: { question: string; answer: string }[]
  pending?: Draft
  undo?: Draft
  notice?: string
}

const labels = {
  objective: '调优目标',
  strategy: '搜索策略',
  max_rounds: '轮数上限',
  max_candidates: '每轮候选上限',
  max_replays: '回放额度',
  max_minutes: '时限（分钟）',
  max_errors: '允许剩余误报',
  auto_gate: '自动提交独立验收',
} satisfies Record<keyof Draft, string>
const fields = Object.keys(labels) as (keyof Draft)[]
const examples = ['帮我规划减少预约误报', '帮我节省回放预算', '还缺什么证据？']

function changes(before: Draft, after: Draft) {
  return fields.filter((key) => !Object.is(before[key], after[key]))
}

function value(draft: Draft, key: keyof Draft) {
  switch (key) {
    case 'objective':
      return draft.objective === 'dialogue.date'
        ? '日期与时刻继承 · 人工交接'
        : '减少未确认即承诺成功的误报'
    case 'strategy':
      return draft.strategy === 'strict' ? '仅允许明确确认时回复成功' : '按误报分布逐轮收紧'
    case 'auto_gate':
      return draft.auto_gate ? '开启' : '关闭'
    default:
      return Number.isFinite(draft[key]) ? String(draft[key]) : '未填写'
  }
}

function guidance(evidence: Evidence, draft: Draft) {
  if (evidence.compare) return '跨来源比较只读。请先选择单一来源，再规划迭代。'
  if (evidence.customFlow) return '自定义流程按已保存的节点执行。请先切回内置模板，再使用对话规划。'
  if (!evidence.total) return '请先选择开发样本，再根据当前证据规划。'
  if (draft.objective === 'dialogue.date') return '只生成建议。应用后，请在下方单独核对日期并交接。'
  return recommendation(draft, evidence) + '应用只修改设置，须另行确认启动。'
}

function Exchange({ question, answer }: Conversation['turns'][number]) {
  return (
    <div className={s.turn}>
      <p className={s.question}>{question}</p>
      <p className={s.answer}>{answer}</p>
    </div>
  )
}

export default function PlanningChat({ draft, evidence, onApply }: Props) {
  const [expanded, setExpanded] = useState(true)
  const [text, setText] = useState('')
  const [chat, setChat] = useState<Conversation>({ base: draft, turns: [] })
  const editor = useRef<HTMLTextAreaElement>(null)
  const panel = useId()
  const { turns, pending, undo, notice } = chat
  const changed = pending ? changes(draft, pending) : []

  // Invalidate both actions on the first manual edit, even if the user later
  // restores the original field value. Keep the conversation for reference.
  if (changes(chat.base, draft).length) {
    setChat({
      base: draft,
      turns,
      notice: turns.length ? '执行设置已修改。下次追问将使用最新设置。' : undefined,
    })
  }

  function send(message: string) {
    const question = message.trim()
    if (!question) return
    const { answer, next, invalidate } = planTurn(question, pending ?? draft, evidence)
    setChat({
      base: draft,
      turns: [...turns, { question, answer }],
      pending: invalidate || evidence.compare ? undefined : (next ?? pending),
      undo,
      notice: invalidate && pending ? '上次草案已失效，执行设置未变。' : undefined,
    })
    setText('')
    editor.current?.focus({ preventScroll: true })
  }

  function apply(next: Draft, restore = false) {
    setChat({
      turns,
      base: next,
      undo: restore || !changed.length ? undefined : draft,
      notice: restore ? '已恢复上一次应用前的设置。' : '已应用到执行设置，尚未启动任务。',
    })
    onApply(next)
  }

  return (
    <section className={'panel ' + s.chat} data-planning-chat="" aria-label="对话规划">
      <div className={s.header}>
        <h2>
          <MessagesSquare size={17} />
          对话规划
          <span className={s.local}>本地规则</span>
        </h2>
        <small className={s.scope}>
          已选 {evidence.total} 条 · 历史原话可判 {evidence.known} 条
        </small>
        <div className={s.tools}>
          {expanded && (turns.length > 0 || text) && (
            <button
              type="button"
              className="ghost"
              onClick={() => {
                setChat({ base: draft, turns: [] })
                setText('')
              }}
            >
              清空对话
            </button>
          )}
          <button
            type="button"
            className="ghost"
            aria-expanded={expanded}
            aria-controls={panel}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? '收起' : '展开'}
            {expanded ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
          </button>
        </div>
      </div>
      <div id={panel} hidden={!expanded}>
        <p className={s.hint}>{guidance(evidence, pending ?? draft)}</p>
        {turns.length > 1 && (
          <details key={turns.length} className={s.earlier}>
            <summary>查看前 {turns.length - 1} 轮对话</summary>
            <div className={s.log}>
              {turns.slice(0, -1).map((turn, i) => (
                <Exchange key={i} {...turn} />
              ))}
            </div>
          </details>
        )}
        <div role="log" aria-label="规划对话记录">
          {turns.length > 0 && <Exchange {...turns[turns.length - 1]} />}
        </div>
        {pending && (
          <div className={s.proposal}>
            <h3>{changed.length ? '建议变更' : '规划草案'}</h3>
            {!changed.length && (
              <p className={s.hint}>{value(pending, 'objective')} · 与当前执行设置一致</p>
            )}
            <dl className={s.changes}>
              {changed.map((key) => (
                <div key={key}>
                  <dt>{labels[key]}</dt>
                  <dd>
                    <span>{value(draft, key)}</span>
                    <ArrowRight size={14} aria-label="改为" />
                    <strong>{value(pending, key)}</strong>
                  </dd>
                </div>
              ))}
            </dl>
            <div className={s.actions}>
              <button type="button" className="primary" onClick={() => apply(pending)}>
                <Check size={15} />
                应用到执行设置
              </button>
              <button
                type="button"
                onClick={() =>
                  setChat({ ...chat, pending: undefined, notice: '已放弃草案，执行设置未变。' })
                }
              >
                放弃草案
              </button>
            </div>
          </div>
        )}
        {!pending && (notice || undo) && (
          <div className={s.feedback}>
            <span role="status">{notice}</span>
            {undo && (
              <button type="button" className="ghost" onClick={() => apply(undo, true)}>
                <Undo2 size={14} />
                撤销应用
              </button>
            )}
          </div>
        )}
        <div className={s.composer}>
          <textarea
            ref={editor}
            aria-label="描述优化目标或追问"
            rows={1}
            maxLength={1000}
            placeholder={turns.length ? '继续追问，或调整刚才的建议' : '例如，怎样减少预约成功的误报？'}
            value={text}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
              event.preventDefault()
              send(text)
            }}
          />
          <button
            type="button"
            className="primary"
            aria-label="发送规划消息"
            disabled={!text.trim()}
            onClick={() => send(text)}
          >
            <Send size={15} />
            发送
          </button>
        </div>
        {!turns.length && evidence.total > 0 && !evidence.compare && !evidence.customFlow && (
          <div className={s.examples}>
            {(draft.objective === 'dialogue.date' ? ['规划日期继承', '还缺什么证据？'] : examples).map(
              (message) => (
                <button type="button" key={message} onClick={() => send(message)}>
                  {message}
                </button>
              ),
            )}
          </div>
        )}
      </div>
    </section>
  )
}
