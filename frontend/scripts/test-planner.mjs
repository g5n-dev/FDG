import assert from 'node:assert/strict'
import test from 'node:test'
import { planTurn, recommendation } from '../components/automation/planner.ts'

const draft = Object.freeze({
  objective: 'reply.success.condition',
  max_rounds: 3,
  max_replays: 2000,
  max_minutes: 20,
  max_candidates: 2,
  max_errors: 0,
  strategy: 'incremental',
  auto_gate: true,
})
const evidence = Object.freeze({
  total: 7,
  mistakeKinds: 1,
  replayable: 7,
  known: 5,
  falseClaims: 1,
  unknown: 2,
  validConfirmations: 3,
  compare: false,
  customFlow: false,
})
const turn = (text, current = draft, changes = {}) => planTurn(text, current, { ...evidence, ...changes })

test('先按历史原话说明误报与未知，再提出有验收约束的方案', () => {
  const { answer, next } = turn('帮我规划减少预约误报')
  assert.deepEqual(next, draft)
  for (const fact of [/7 条/, /可判 5 条/, /误报 1 条/, /正确确认 3 条/, /2 条待核/, /回放/, /独立验收/]) {
    assert.match(answer, fact)
  }
  assert.doesNotMatch(answer, /已启动|已经修复|已通过/)
})

test('多轮累积局部修改，解释和补证只读，明确要求才重开自动验收', () => {
  const first = turn('最多两轮，回放上限 300 次，改为手动验收')
  assert.deepEqual(first.next, { ...draft, max_rounds: 2, max_replays: 300, auto_gate: false })
  const strict = turn('改成严格策略', first.next)
  assert.deepEqual(strict.next, { ...first.next, strategy: 'strict' })
  assert.match(strict.answer, /明确确认/)
  const last = turn('把时限改成10分钟', strict.next)
  assert.deepEqual(last.next, { ...strict.next, max_minutes: 10 })
  const why = turn('为什么', last.next)
  assert.equal(why.next, undefined)
  assert.match(why.answer, /明确确认/)
  assert.match(why.answer, /手动/)
  assert.match(why.answer, /300 次/)
  const gap = turn('还缺什么证据？', last.next)
  assert.equal(gap.next, undefined)
  for (const fact of [/2 条/, /请求/, /发生时间/, /可见时间/]) assert.match(gap.answer, fact)
  assert.deepEqual(turn('开启自动验收', last.next).next, { ...last.next, auto_gate: true })
})

test('日期继承使用金标和人工交接，切回预约时不擅自重开自动验收', () => {
  const date = turn('改成核对日期继承')
  assert.deepEqual(date.next, { ...draft, objective: 'dialogue.date', auto_gate: false })
  assert.match(date.answer, /人工交接/)
  assert.match(turn('还缺什么证据', date.next).answer, /日期.*金标|金标.*日期/)
  for (const text of ['改成严格策略', '自动验收', '最多两轮']) {
    assert.equal(turn(text, date.next).next, undefined)
  }
  assert.deepEqual(turn('改回减少预约误报', date.next).next, { ...draft, auto_gate: false })
})

test('解析中文数字、全角数字和其余搜索条件', () => {
  const result = turn('最多一轮、每轮１个候选，回放不超过一千五百次，限时二十分钟，允许剩余误报二条')
  assert.deepEqual(result.next, {
    ...draft,
    max_rounds: 1,
    max_candidates: 1,
    max_replays: 1500,
    max_errors: 2,
  })
  const strict = { ...draft, strategy: 'strict' }
  assert.equal(turn('改回逐轮收紧', strict).next.strategy, 'incremental')
  assert.equal(turn('关闭自动验收').next.auto_gate, false)
})

test('预算与服务端约束一致，边界可用，错误输入整句拒绝', () => {
  const one = { total: 1, replayable: 1, known: 1, falseClaims: 1, validConfirmations: 0, unknown: 0 }
  for (const [text, field, value] of [
    ['最多三轮', 'max_rounds', 3],
    ['回放上限 1 次', 'max_replays', 1],
    ['回放上限两千次', 'max_replays', 2000],
    ['时限1分钟', 'max_minutes', 1],
    ['每轮2个候选', 'max_candidates', 2],
    ['允许剩余误报 0 条', 'max_errors', 0],
    ['误报上限五百条', 'max_errors', 500],
  ]) {
    assert.equal(turn(text, draft, one).next?.[field], value, text)
  }
  for (const text of [
    '最多0轮',
    '最多四轮',
    '最多1.5轮',
    '最多-1轮',
    '回放0次',
    '回放2001次',
    '时限0分钟',
    '时限21分钟',
    '每轮0个候选',
    '每轮3个候选',
    '误报上限-1条',
    '误报上限501条',
    '最多两轮，回放5000次',
    '最多2轮，最多3轮',
    '至少3轮，最多2轮',
    '两到三轮',
    '回放2次',
    '严格策略，逐轮收紧',
    '开启自动验收，改为手动验收',
    '核对日期继承，同时减少预约误报',
  ]) {
    const response = turn(text)
    assert.equal(response.next, undefined, text)
    assert.ok(response.answer.length > 0, text)
  }
})

test('不接受越权、否定、含混或未支持的部分修改', () => {
  for (const text of [
    '',
    '帮我审批并上线',
    '改成严格策略并分流10%',
    '直接冻结样本并启动迭代',
    '选择所有样本，最多两轮',
    '换一批样本',
    '帮我提升退款率',
    '优化响应时延，回放300次',
    '不要严格策略',
    '别改成自动验收',
    '不是两轮',
    '不要改成日期继承',
    '自动验收是什么意思？',
    '改成严格策略好吗？',
    '取消验收',
  ]) {
    const response = turn(text, { ...draft, auto_gate: false })
    assert.equal(response.next, undefined, text)
    assert.ok(response.answer, text)
  }
})

test('跨来源和自定义流程都不会被草案覆盖', () => {
  for (const [flag, expected] of [
    ['compare', /只读/],
    ['customFlow', /自定义流程/],
  ]) {
    const response = turn('改成严格策略，最多两轮', draft, { [flag]: true })
    assert.equal(response.next, undefined)
    assert.match(response.answer, expected)
  }
})

test('按最新选择解释证据不足，不编造历史误报或日期偏差', () => {
  const empty = turn('帮我规划减少预约误报', draft, {
    total: 0,
    replayable: 0,
    known: 0,
    falseClaims: 0,
    validConfirmations: 0,
    unknown: 0,
  })
  assert.equal(empty.next, undefined)
  assert.match(empty.answer, /选择.*样本/)
  const none = turn('为什么', draft, { known: 0, falseClaims: 0, validConfirmations: 0, unknown: 7 })
  assert.match(none.answer, /无法判断|尚无可判/)
  const clean = turn('帮我规划减少预约误报', draft, { falseClaims: 0, unknown: 0, known: 7 })
  assert.match(clean.answer, /没有.*误报|未发现.*误报/)
  assert.doesNotMatch(clean.answer, /已改善|已修复/)
  assert.match(turn('还缺什么证据', draft, { known: 7, unknown: 0 }).answer, /无待核|没有待核|均可判/)
})

test('只有正常追问能保留上一份待应用草案', () => {
  for (const text of ['为什么', '还缺什么证据', '解释一下当前方案']) {
    const response = turn(text)
    assert.equal(response.next, undefined)
    assert.ok(!response.invalidate)
  }
  for (const text of ['最多5轮', '两轮还是三轮', '帮我分流', '改成严格策略但不要回放', '其他需求']) {
    assert.equal(turn(text).invalidate, true, text)
  }
  assert.equal(turn('帮我规划日期继承问题').next?.objective, 'dialogue.date')
})

test('快捷示例和常见问法与手输一致', () => {
  assert.match(turn('当前样本有多少误报？').answer, /误报 1 条/)
  assert.deepEqual(turn('最多跑 2 轮，回放 500 次').next, { ...draft, max_rounds: 2, max_replays: 500 })
  assert.equal(turn('仅在明确确认后回复成功').next?.strategy, 'strict')
  assert.deepEqual(turn('怎样减少预约成功的误报？').next, draft)
  assert.equal(turn('最多 9 轮，回放上限 9999 次').invalidate, true)
})

test('表单临时缺值或越界时不能建议、输出无效数据或误用上次草案', () => {
  for (const max_minutes of [NaN, Infinity, 21, 0, 5.5]) {
    const incomplete = { ...draft, max_minutes }
    for (const text of ['为什么', '帮我规划减少预约误报', '改成核对日期继承']) {
      const response = turn(text, incomplete)
      assert.equal(response.next, undefined)
      assert.equal(response.invalidate, true)
      assert.doesNotMatch(response.answer, /NaN|Infinity/)
      assert.match(response.answer, /时限/)
    }
    assert.equal(turn('把时限改成10分钟', incomplete).next.max_minutes, 10)
  }
})

test('问自动验收不会将其开启，用户明确选择的策略不会被后续规划覆盖', () => {
  const manual = { ...draft, auto_gate: false }
  assert.equal(turn('改成自动验收？', manual).next, undefined)
  assert.deepEqual(turn('帮我规划减少预约误报', manual).next, manual)
  assert.deepEqual(turn('帮我规划减少预约误报', { ...manual, strategy: 'strict' }).next, {
    ...manual,
    strategy: 'strict',
  })
})

test('追问原因解释可判历史、候选和预算之间的关系，不复述原计划', () => {
  const plan = turn('最多两轮，回放上限300次，改为手动验收')
  const why = turn('为什么这么建议？', plan.next)
  assert.ok(!why.invalidate)
  assert.notEqual(why.answer, plan.answer)
  assert.match(why.answer, /整轮/)
  assert.match(why.answer, /手动/)
  assert.match(why.answer, /不可判|未知|不能算作|待核实/)
})

test('明确保留当前选样的目标和连续预算指令可以一起规划', () => {
  const combined = turn('请按当前选中的样本帮我规划减少预约误报，最多跑两轮并回放三百次')
  assert.deepEqual(combined.next, { ...draft, max_rounds: 2, max_replays: 300 })
  assert.equal(turn('选择当前样本并改成严格策略').invalidate, true)
  assert.equal(turn('每轮最多两个候选，回放不超过五百次，改为手动提交独立验收').next?.auto_gate, false)
})

test('历史原话可判与规则可回放分开计数，按后者检查单个候选的最低预算', () => {
  const sample = { known: 2, replayable: 6, validConfirmations: 1, unknown: 5 }
  const short = turn('回放上限5次', draft, sample)
  assert.equal(short.invalidate, true)
  assert.equal(short.next, undefined)
  assert.match(short.answer, /可回放 6 条/)
  const exact = turn('回放上限6次', draft, sample)
  assert.equal(exact.next.max_replays, 6)
  assert.match(exact.answer, /历史原话可判 2 条/)
  assert.match(exact.answer, /可回放 6 条/)
  const why = turn('为什么', exact.next, sample)
  assert.match(why.answer, /可回放 6 条/)
  assert.match(why.answer, /候选数/)
  assert.equal(
    turn('帮我规划日期继承问题', { ...draft, max_replays: 1 }, sample).next.objective,
    'dialogue.date',
  )
})

test('简短规划请求使用当前目标和用户设置，自动规划不等于自动验收', () => {
  const manual = { ...draft, max_minutes: 8, max_rounds: 2, strategy: 'strict', auto_gate: false }
  const date = { ...manual, objective: 'dialogue.date' }
  for (const text of [
    '自动给出优化规划',
    '给我一个优化方案',
    '帮我规划',
    '自动规划',
    '请帮我规划一下',
    '给我一份优化计划',
  ]) {
    assert.deepEqual(turn(text, manual).next, manual, text)
    assert.deepEqual(turn(text, date).next, date, text)
  }
  assert.deepEqual(turn('帮我规划，最多一轮', manual).next, { ...manual, max_rounds: 1 })
  for (const text of [
    '自动给出退款优化规划',
    '给我一个优化方案，提升退款率',
    '帮我规划转人工率',
    '自动规划新的分流方案',
    '不要自动规划',
  ]) {
    const result = turn(text, manual)
    assert.equal(result.next, undefined, text)
    assert.equal(result.invalidate, true, text)
  }
})

test('没有可回放样本时先补证，不把零条误解成无须预算', () => {
  const response = turn('为什么', draft, {
    known: 0,
    replayable: 0,
    falseClaims: 0,
    validConfirmations: 0,
    unknown: 7,
  })
  assert.match(response.answer, /没有可回放样本|暂无可回放样本/)
  assert.doesNotMatch(response.answer, /每个候选需 0 次/)
})

test('按内置首轮不同误报状态和候选上限核算整轮预算', () => {
  const both = { mistakeKinds: 2, replayable: 3 }
  assert.match(turn('帮我规划', draft, both).answer, /首轮预计回放 6 次/)
  assert.equal(turn('最多回放 5 次', draft, both).invalidate, true)
  assert.equal(turn('最多回放 6 次', draft, both).next.max_replays, 6)
  assert.match(turn('每轮1个候选', draft, both).answer, /首轮预计回放 3 次/)
  assert.match(turn('改成严格策略', draft, both).answer, /首轮预计回放 3 次/)
})

test('表单暂时清空候选上限时，实时建议不显示无效用量', () => {
  const text = recommendation({ ...draft, max_candidates: NaN }, evidence)
  assert.doesNotMatch(text, /NaN|Infinity/)
  assert.match(text, /候选上限/)
})

test('节省预算只试一条严格规则，沿用原验收方式，不自动放宽预算', () => {
  const manual = { ...draft, auto_gate: false, max_minutes: 7 }
  const both = { mistakeKinds: 2, replayable: 3 }
  const result = turn('帮我节省回放预算', manual, both)
  assert.deepEqual(result.next, {
    ...manual,
    max_rounds: 1,
    max_candidates: 1,
    max_replays: 3,
    strategy: 'strict',
  })
  assert.match(result.answer, /逐轮/)
  assert.equal(turn('帮我节省回放预算', { ...manual, max_replays: 1 }, both).next, undefined)
  for (const context of [{ mistakeKinds: 0 }, { falseClaims: 0 }, { replayable: 0 }, { compare: true }]) {
    assert.equal(turn('帮我节省回放预算', draft, context).next, undefined)
  }
  assert.equal(turn('帮我节省回放预算', { ...draft, objective: 'dialogue.date' }).next, undefined)
})
