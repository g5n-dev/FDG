// This module only proposes edits. Sample IDs, workflow IDs and execution are owned by Setup.
export type Draft = {
  objective: 'reply.success.condition' | 'dialogue.date'
  max_rounds: number
  max_replays: number
  max_minutes: number
  max_candidates: number
  max_errors: number
  strategy: 'incremental' | 'strict'
  auto_gate: boolean
}
export type Evidence = {
  total: number
  replayable: number // A reply-time status can be known even if the historical claim is ambiguous.
  mistakeKinds: number // Distinct non-confirmed states in the built-in R-17 baseline.
  known: number
  falseClaims: number
  unknown: number
  validConfirmations: number
  compare: boolean
  customFlow: boolean
}
type Turn = { answer: string; next?: Draft; invalidate?: boolean }
type Limit = Extract<keyof Draft, `max_${string}`>

// Budgets are absolute upper bounds. A whole clause has to match so an unrecognized
// qualifier, unsupported unit or second value cannot silently change the proposal.
export const limits: [Limit, string, number, number, RegExp][] = [
  ['max_rounds', '轮数上限', 1, 3, /^(?:(?:跑|搜索|迭代|运行)?#轮|(?:搜索|迭代)?轮数#轮?)$/],
  ['max_candidates', '每轮候选上限', 1, 2, /^(?:每轮)?(?:候选(?:数|数量)?#个?|#个?候选(?:方案)?)$/],
  ['max_replays', '回放额度', 1, 2000, /^(?:回放(?:总数|次数|预算|额度)?#次?|#次回放)$/],
  ['max_minutes', '时限（分钟）', 1, 20, /^(?:(?:搜索)?(?:时限|限时|时间限制|时间)#(?:分钟)?|#分钟)$/],
  [
    'max_errors',
    '允许剩余误报',
    0,
    500,
    /^(?:允许)?(?:剩余|剩下|保留)?(?:误报(?:数)?#[条笔个次]?|#[条笔个次]?误报)$/,
  ],
]

function numberOf(value: string) {
  if (/^\d+$/.test(value)) return Number(value)
  const digits = '零一二三四五六七八九'
  const normalized = value.replaceAll('两', '二').replaceAll('〇', '零')
  if (normalized.length === 1 && digits.includes(normalized)) return digits.indexOf(normalized)
  const parts = normalized.match(
    /^(?:([一二三四五六七八九])千)?(?:零?([一二三四五六七八九])百)?(?:零?([一二三四五六七八九]?)十)?零?([一二三四五六七八九])?$/,
  )
  if (!parts || /[百千][一二三四五六七八九]$/.test(normalized)) return NaN
  const [, thousands, hundreds, tens, ones] = parts
  const digit = (s: string) => (s ? digits.indexOf(s) : 0)
  return (
    digit(thousands) * 1000 + digit(hundreds) * 100 + (tens === '' ? 1 : digit(tens)) * 10 + digit(ones)
  )
}

function change(raw: string): Partial<Draft> | undefined {
  // A generic request proposes the current draft, without resetting manual choices.
  if (
    /^请?(?:帮我|给我)?(?:自动)?(?:给出|生成|制定|给我|做)?(?:一个|一份)?(?:优化|调优)?(?:规划|计划|方案)(?:一下)?$/.test(
      raw,
    )
  )
    return {}
  const clause = raw
    .replace(
      /^(?:请|帮我|给我|我想|我要|先|再|把|将|改成|改为|改回|切换为|换成|设置为|采用|使用|怎样|如何|规划一下|规划|核对)+/,
      '',
    )
    .replace(/(?:问题|的方案|的计划)$/, '')
  if (/^(?:日期(?:与时刻|和时间)?(?:继承|保留)?|时刻继承|时间继承|跨轮改期)$/.test(clause))
    return { objective: 'dialogue.date' }
  if (
    /^(?:减少|降低|避免|控制|优化)?(?:预约(?:成功|回复)?的?|未确认(?:即|就)承诺成功的?)?误报$/.test(clause)
  )
    return { objective: 'reply.success.condition' }
  if (/^(?:严格(?:策略|模式)?|仅(?:在|允许)明确确认(?:后|时)回复成功)$/.test(clause))
    return { strategy: 'strict' }
  if (/^(?:(?:按误报分布)?逐轮收紧|渐进(?:策略|模式)?|增量(?:策略|模式)?)$/.test(clause))
    return { strategy: 'incremental' }
  if (/^(?:手动|人工)(?:提交)?(?:独立)?验收$|^(?:关闭|停用|取消)自动(?:提交)?(?:独立)?验收$/.test(clause))
    return { auto_gate: false }
  if (/^(?:请|帮我)?(?:改成|改为|改回|切换为|开启|打开|启用|恢复)自动(?:提交)?(?:独立)?验收$/.test(raw))
    return { auto_gate: true }

  const number = clause.match(/[-+−]?(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万]+)/)
  if (!number) return
  const shape = clause
    .replace(number[0], '#')
    .replace(/(?:最多|至多|不超过|上限|设为|设置为|调整为|改为|改成|改到|为|限制在)/g, '')
  const limit = limits.find(([, , , , pattern]) => pattern.test(shape))
  if (limit) return { [limit[0]]: numberOf(number[0]) }
}

function clarify(answer: string): Turn {
  return { answer, invalidate: true }
}

function invalidLimits(draft: Draft): Turn | undefined {
  for (const [key, label, min, max] of limits) {
    if (!Number.isInteger(draft[key]) || draft[key] < min || draft[key] > max)
      return clarify(`${label}需为 ${min} 至 ${max} 的整数，请重新指定。本次未调整任何设置。`)
  }
}

function history(e: Evidence) {
  return `已选 ${e.total} 条，历史原话可判 ${e.known} 条，其中误报 ${e.falseClaims} 条、正确确认 ${e.validConfirmations} 条，另有 ${e.unknown} 条待核实。`
}

function evidenceAdvice(e: Evidence) {
  if (!e.known) return '尚无可判的历史原话，先补齐证据再评估。'
  if (!e.falseClaims) return '可判原话中未发现历史误报，模拟改善无法证明修复。'
  return '用同一批样本检查基线能否复现历史误报，再对照候选。'
}

// Mirrors the built-in first proposal in opt_protocol.propose. Later rounds
// depend on actual scores, so only the first round can be estimated here.
function firstRound(d: Draft, e: Evidence) {
  return Math.min(e.mistakeKinds, d.strategy === 'strict' ? 1 : d.max_candidates) * e.replayable
}

export function recommendation(d: Draft, e: Evidence) {
  const invalid = invalidLimits(d)
  if (invalid) return invalid.answer
  if (!e.replayable) return '暂无可回放样本，先核对回复时点可见的回执。'
  if (!e.mistakeKinds) return '模拟基线没有可收紧的误报状态，建议先补充反例。'
  return `可回放 ${e.replayable} 条，首轮预计回放 ${firstRound(d, e)} 次。`
}

function explain(d: Draft, e: Evidence, why = false): string {
  if (d.objective === 'dialogue.date') {
    return `已选 ${e.total} 条。日期继承需要逐轮核对，预约误报数不能证明日期偏差。\n1. 核对原始改期诉求和冻结的日期、时刻金标。\n2. 对照每轮状态和回复，标记首个偏差及缺证项。\n3. 保留原始判定并人工交接，不启动规则搜索或自动验收。`
  }
  const strategy =
    d.strategy === 'strict'
      ? '仅在回复时已有明确确认才承诺预约成功，避免把待确认当成成功。'
      : '按模拟误报分布逐轮收紧成功条件，检查每次变化。'
  const gate = d.auto_gate ? '达标后自动提交一次独立验收' : '达标后暂停，由你手动提交独立验收'
  const replay = recommendation(d, e)
  if (why) {
    return [
      history(e) + (e.unknown ? '待核实的回复不能算作误报或成功。' : ''),
      evidenceAdvice(e) + strategy,
      `${replay}整轮用量为候选数乘以可回放样本数，剩余额度不足就停止。额度上限为 ${d.max_replays} 次。${gate}，防止仅凭模拟改善认定历史问题已修复。`,
    ].join('\n')
  }
  return [
    history(e),
    '1. ' + evidenceAdvice(e),
    `2. ${strategy}${replay}最多 ${d.max_rounds} 轮，每轮至多 ${d.max_candidates} 个候选，回放上限 ${d.max_replays} 次，限时 ${d.max_minutes} 分钟。`,
    `3. 开发集误报需下降且剩余不超过 ${d.max_errors} 条，正确确认不得减少，缺证不得增加。${gate}。还须验证历史误报确已纠正，再交业务审批。`,
  ].join('\n')
}

export function planTurn(text: string, draft: Draft, evidence: Evidence): Turn {
  const input = text
    .normalize('NFKC')
    .replace(/\s/g, '')
    .replace(/[。!?]+$/, '')
    .replace(/^(?:请)?(?:按|根据|基于)当前(?:选中|选择|已选)?的?样本/, '')
  if (!evidence.total) return clarify('请先选择开发样本，再按当前选择规划。')
  if (evidence.compare)
    return clarify(
      `已选 ${evidence.total} 条。跨来源只读比较需要按实例和环境分别核对，不能合并规划。请在样本区选择单一来源后再试。`,
    )
  if (evidence.customFlow)
    return clarify('当前使用自定义流程。请在流程编辑器核对冻结节点与策略，或手动切回内置模板再规划。')
  if (/自动(?:提交)?(?:独立)?验收/.test(input) && /[?？]/.test(text))
    return clarify(
      '自动验收只会在开发达标后提交一次独立验收。如需更改，请明确说“开启自动验收”或“改为手动验收”。',
    )
  if (/审批|批准|分流|上线|投产|发布|部署|启动|执行|跳过|绕过/.test(input))
    return clarify('对话只能规划草案。启动任务、业务审批和分流需要分别确认，不能由对话执行。')
  if (/^(?:请|帮我|请帮我)?(?:节省|降低|优化|压缩|减少)(?:回放)?(?:预算|用量|次数)$/.test(input)) {
    if (draft.objective === 'dialogue.date') return clarify('日期继承直接转人工交接，不使用回放预算。')
    const invalid = invalidLimits(draft)
    if (invalid) return invalid
    if (!evidence.replayable || !evidence.mistakeKinds || !evidence.falseClaims)
      return clarify(history(evidence) + '请先核对可以复现的历史误报，再安排回放。')
    if (draft.max_replays < evidence.replayable)
      return clarify(`完整回放一个候选至少需要 ${evidence.replayable} 次，已超过当前上限。请先确认预算。`)
    const next: Draft = {
      ...draft,
      strategy: 'strict',
      max_rounds: 1,
      max_candidates: 1,
      max_replays: evidence.replayable,
    }
    return {
      next,
      answer: `建议只试一次严格策略，仅在明确确认时回复成功。全部 ${evidence.replayable} 条可回放样本各用一次，不再逐轮比较不同策略。原验收方式和通过条件保持不变。`,
    }
  }
  if (/^(?:当前|已选|这批|这些)?(?:样本|样本中)?(?:有多少|多少)(?:条|笔)?(?:历史)?误报$/.test(input))
    return { answer: history(evidence) + evidenceAdvice(evidence) }
  if (
    /^(?:还|当前|目前)?(?:缺什么证据|缺哪些证据|缺少什么证据|怎么补证|如何补证|有哪些缺证|证据够吗)$/.test(
      input,
    )
  ) {
    if (draft.objective === 'dialogue.date')
      return invalidLimits(draft) ?? { answer: explain(draft, evidence) }
    const advice = evidence.unknown
      ? '按请求号定位原始回复，核对回复时间、回执状态、发生时间和可见时间。无法唯一匹配的记录保留未知。'
      : '当前历史原话均可判。下一步核对基线是否复现原错、候选是否保留正确确认。'
    return { answer: history(evidence) + advice }
  }
  if (
    /^(?:为什么(?:这样|这么)?(?:建议|规划|设置)?|解释(?:一下)?(?:当前)?(?:方案|计划)|依据是什么|怎么看|当前方案)$/.test(
      input,
    )
  )
    return invalidLimits(draft) ?? { answer: explain(draft, evidence, true) }
  if (/样本|来源|全选|工作区|工作流/.test(input))
    return clarify('对话不会改变样本、来源或流程。请先在页面中手动选择，再说明调优目标。')
  if (/不要|不想|不用|别|取消验收|不再|不是|并非|至少|不少于|不低于|还是|或者|~/.test(input))
    return clarify('请直接说明希望保留的目标、策略或唯一上限，例如“最多两轮，改为手动验收”。')

  const changes: Partial<Draft> = {}
  const clauses = input.split(/[,、;。]|并且?|然后|同时|以及/).filter(Boolean)
  for (const clause of clauses) {
    const update = change(clause)
    if (!update)
      return clarify(
        '请明确选择减少预约误报或核对日期继承。也可以说“改成严格策略”或“最多两轮，回放上限 300 次”。',
      )
    for (const key of Object.keys(update) as (keyof Draft)[]) {
      if (key in changes && changes[key] !== update[key])
        return clarify('同一设置有多个不同要求，请给出唯一目标、策略或上限。')
    }
    Object.assign(changes, update)
  }
  if (!clauses.length) return clarify('请说明目标，或询问“还缺什么证据”。')
  const next = { ...draft, ...changes }
  const invalid = invalidLimits(next)
  if (invalid) return invalid
  if (next.objective === 'dialogue.date') {
    if (Object.keys(changes).some((key) => key !== 'objective'))
      return clarify('日期继承只核对金标并人工交接，不使用搜索预算、策略或自动验收。')
    next.auto_gate = false
  } else if (next.max_replays < firstRound(next, evidence)) {
    return clarify(recommendation(next, evidence) + '超过当前额度，请增加预算或减少每轮候选数。')
  }
  return { answer: explain(next, evidence), next }
}
