// A task scopes an existing evaluator. No scores, role grants or service URLs
// are accepted from the DSL, and previews cannot submit a delivery receipt.
import {
  e,
  enc,
  head,
  href,
  link,
  path,
  button,
  select,
  notice,
  tag,
  metrics,
  when,
} from './delivery-ui.js'

const tones = {
  passed: 'ok',
  fixed: 'ok',
  regressed: 'bad',
  failed: 'bad',
  missing: 'warn',
  error: 'bad',
  gained: 'ok',
  lost: 'bad',
  neither: 'warn',
}
const results = { passed: '通过', failed: '失败', missing: '缺证', error: '执行异常' }
const changes = { fixed: '修复', passed: '保持正确', regressed: '退化', failed: '仍错误', missing: '缺证' }
const roundChanges = { ...changes, gained: '新增可比', lost: '失去可比', neither: '两轮缺证' }

function rows(root, labels, values) {
  const controls = root.querySelector('[data-filters]')
  const list = root.querySelector('[data-rows]')
  const totals = new Map()
  for (const item of values) totals.set(item.kind, (totals.get(item.kind) || 0) + 1)
  controls.innerHTML = Object.entries({ all: '全部', ...labels })
    .filter(([key]) => key === 'all' || totals.has(key))
    .map(
      ([k, label]) =>
        `<button type="button" data-select="${k}" aria-pressed="${k === 'all'}">${label} ${k === 'all' ? values.length : totals.get(k)}</button>`,
    )
    .join('')
  list.innerHTML = values
    .map(({ kind, cells }) => `<li data-verdict="${kind}">${cells}${tag(labels[kind], tones[kind])}</li>`)
    .join('')
  controls.onclick = (ev) => {
    const choice = ev.target.closest('[data-select]')
    if (!choice) return
    for (const b of controls.children) b.setAttribute('aria-pressed', String(b === choice))
    for (const row of list.children)
      row.hidden = choice.dataset.select !== 'all' && row.dataset.verdict !== choice.dataset.select
  }
}
const resultList = (title) => `<div class="dl-between"><h3>${title}</h3>
  <div class="dl-tools dl-slices" role="group" aria-label="结果筛选" data-filters></div></div>
  <ul tabindex="0" class="dl-checkpoints" data-rows aria-label="${title}"></ul>`
const cell = (label, text) => `<div><small>${e(label)}</small><b>${e(text)}</b></div>`
const fieldValue = (value) =>
  value == null ? '未知' : typeof value === 'string' && value.trim() ? value : JSON.stringify(value)
const fieldText = (fields) =>
  Object.entries(fields)
    .map(([field, value]) => field + ' ' + fieldValue(value))
    .join(' · ')
const percent = (rate) => (rate == null ? '不可计算' : Number((rate * 100).toFixed(2)) + '%')

// A field is a lens on the evidence, never a new score or a partial submission.
function explainChecks(panel, report) {
  const { known, passed, failed, unknown, errors, total, fields } = report
  const methods = {
    exact: '去除首尾空白后按文本精确匹配',
    normalize: '去除首尾空白，统一字符形式并忽略大小写后匹配',
    contains: '去除首尾空白后，观测文本须包含非空期望',
  }
  const box = panel.querySelector('[data-audit]')
  box.innerHTML = `<summary>查看判定依据与字段变化 · 金标 v${report.gold} · ${fields.length} 个字段</summary>
    <div class="dl-audit">
      <div>可判 ${known} 项 = 通过 ${passed} + 失败 ${failed}。总量 ${total} 项还包括缺证 ${unknown} 和执行异常 ${errors}。
        ${known ? `通过率 ${passed} ÷ ${known} = ${percent(report.pass_rate)}。` : '没有可判项，无法计算通过率。'}
        ${total ? `覆盖率 ${known} ÷ ${total} = ${percent(report.coverage)}。` : '没有检查点，无法计算覆盖率。'}</div>
      ${select(
        'traceField',
        '跟踪字段',
        fields.map((field, i) => [i, field]),
        0,
      )}
      <div data-trail aria-live="polite"></div>
      <small>字段切换和结果筛选只改变查看范围。判定与保存始终包含全部字段和检查点，北极星和护栏按观察期另计。</small>
    </div>`
  const field = box.querySelector('select')
  const trail = box.querySelector('[data-trail]')
  const draw = () => {
    const name = fields[field.selectedIndex]
    const rule = report.rules[name]
    const expected = fieldValue(report.checks[0]?.expected[name])
    trail.innerHTML = `<b>冻结期望 · ${e(expected)}</b>
      <small>${e(methods[rule.method] || rule.method)} · ${e(rule.method)} v${rule.revision}</small>
      <div class="dl-trail">${report.checks
        .map((x) => cell(`第 ${x.turn} 轮 · ${x.stage}`, fieldValue(x.actual[name])))
        .join('')}</div>`
  }
  field.onchange = draw
  draw()
}

function checkpoints(panel, report, saved, review) {
  const first = report.checks.find((check) => check.result === 'fail')
  const recovered =
    first && report.checks.find((check) => check.turn > first.turn && check.result === 'pass')
  const reason = first
    ? '首个可证偏差在第 ' + first.turn + ' 轮的「' + first.stage + '」。'
    : report.known
      ? '可判项均通过。'
      : '暂无可判项。'
  const complete = report.total > 0 && report.passed === report.total
  panel.innerHTML = `${metrics([
    ['可判通过率', percent(report.pass_rate), `${report.passed} / ${report.known} 个可判检查点通过`],
    ['证据覆盖率', percent(report.coverage), `${report.known} / ${report.total} 个检查点可判`],
    ['失败', report.failed + ' 项', first ? '最早在第 ' + first.turn + ' 轮' : '未发现已知失败'],
    ['缺证', report.unknown + ' 项', '另有 ' + report.errors + ' 项执行异常'],
  ])}
  ${notice(reason + (recovered ? '第 ' + recovered.turn + ' 轮恢复，保留此前失败。' : '') + (report.mode === 'io' ? '仅核对对外可见的观测，内部状态未知。' : '') + (report.unknown || report.errors ? '缺证和执行异常不计通过。' : ''), complete ? '' : 'warn')}
  ${resultList('逐轮检查点')}
  <details class="dl-guide" data-audit></details>
  <div class="dl-between"><b>${saved ? '正式报告已保存' : '预览结果 · 未保存'}</b>
    ${!saved ? button('saveEvaluation', '保存评测报告', 'primary') : review && !complete ? tag('独立复测须全部可判且通过', 'warn') : button('attachReport', '用此报告提交', 'primary')}</div>`
  explainChecks(panel, report)
  const kinds = { pass: 'passed', fail: 'failed', unknown: 'missing', error: 'error' }
  rows(
    panel,
    results,
    report.checks.map((x) => ({
      kind: kinds[x.result],
      cells:
        cell('第 ' + x.turn + ' 轮', x.stage) +
        cell('冻结期望', fieldText(x.expected)) +
        cell('实际观测', fieldText(x.actual)),
    })),
  )
}

async function evaluation(ctx, task, block, next, panel, attach) {
  const { api, actions, signal } = ctx
  const { sample, sample_revision, gold_version, mode } = block
  const url = '/api/samples/' + enc(sample) + '/evaluate'
  const body = { sample_revision, gold_version, mode }
  next.innerHTML = `<div class="dl-between"><div><b>${e(sample)} · 样本 v${sample_revision}　/　金标 v${gold_version}</b>
      <small>${mode === 'full' ? '对话与内部状态' : '仅输入输出'} · 全字段 · 逐轮核对，缺证单列</small></div>
      ${button('previewEvaluation', '预览判定', 'primary')}</div>
    <div class="dl-tools">${link('samples/' + enc(sample), '原文与证据')}${link('reviews/' + enc(sample), '选样与分发')}${link('rubrics', '判定规则')}</div>`
  panel.innerHTML = notice(
    '先预览当前版本的判定，核对每一轮的期望与观测后再保存。若金标尚未冻结，请先完成独立标注和复核。',
  )
  actions.previewEvaluation = async () => {
    panel.innerHTML = notice('正在核对样本、金标和当前证据…')
    const result = await api(url + '/preview', { method: 'POST', body }).catch((error) => {
      if (!signal.aborted) panel.innerHTML = notice('预览未完成，请核对样本、冻结金标及当前授权。', 'warn')
      throw error
    })
    if (signal.aborted) return
    if (!result.draft || !result.report || !result.preview_digest) throw Error('缺少预览回执，请重新核对。')
    checkpoints(panel, result.report, false, task.kind === 'review')
    const request = { ...body, preview_digest: result.preview_digest, operation_id: crypto.randomUUID() }
    actions.saveEvaluation = async () => {
      const saved = await api(url, { method: 'POST', body: request }).catch((error) => {
        if (!signal.aborted && error.status === 409)
          panel.innerHTML = notice('判定依据已变化，请重新预览。', 'warn')
        throw error
      })
      if (signal.aborted) return
      if (!saved.id || saved.operation_id !== request.operation_id || !saved.report)
        throw Error('未能核对保存回执，请到评测与分析查验。')
      const r = saved.report
      checkpoints(panel, r, true, task.kind === 'review')
      actions.attachReport = () =>
        attach(task, {
          id: saved.id,
          note: `${sample} v${sample_revision} · 金标 v${gold_version}。检查点通过 ${r.passed}/${r.known}，可判 ${r.known}/${r.total}，另有 ${r.errors} 项执行异常。`,
        })
    }
  }
}

// Synthetic offline results only. The second round keeps IDs, expected values
// and baseline unchanged. Both rounds use the same service as imported reports.
function exercise(target, example, parent) {
  return {
    target: target.id,
    binding: target.binding,
    source: 'example',
    baseline_version: example.baseline_version,
    candidate_version: parent ? 'v3' : 'v2',
    parent_id: parent || '',
    mapping: { case_id: 'case_id', expected: 'expected', baseline: 'baseline', candidate: 'candidate' },
    records: example.records.map((row) => (parent ? { ...row, candidate: row.expected } : row)),
  }
}

function comparisonResult(panel, report, url, retry, blocked) {
  const { summary, vs_parent: prev, candidate_version: candidate } = report
  panel.innerHTML = `<div class="dl-between"><h2 data-version></h2>
    ${tag(report.source === 'example' ? '合成演练' : '自备数据')}${link(url + '&run=' + enc(report.id), '完整报告')}</div>
    ${
      prev
        ? `<div class="dl-tools dl-slices" role="group" aria-label="对照基准">
      <button type="button" data-base="baseline">与原版 ${e(report.baseline_version)} 比</button>
      <button type="button" data-base="previous">与上轮 ${e(prev.previous_version)} 比</button>
    </div>`
        : ''
    }
    <div data-scores aria-live="polite"></div>
    ${prev ? notice(`较上轮 ${prev.previous_version} · 修复 ${prev.fixed} 笔，退化 ${prev.regressed} 笔，新增可比 ${prev.gained} 笔，失去可比 ${prev.lost} 笔。`, prev.regressed || prev.lost ? 'warn' : '') : ''}
    ${resultList('逐笔对照')}
    <div class="dl-between">${blocked ? notice(blocked, 'warn') : tag('可提交独立验收', 'ok')}
      ${retry ? button('retryComparison', '用补证样例复跑 v3', 'primary') : link(url + '&parent=' + enc(report.id), '继续调试')}
      ${blocked ? '' : button('attachReport', '用此报告提交', 'primary')}</div>
    <small>${prev ? '切换基准只改变查看范围，新增可比单列。提交时仍核对原版和上一轮。' : '按业务编号配对，类型和值均须相同。缺少预期、原输出或候选输出时单列缺证。'}离线对照不会改写观察期的指标。</small>`

  // The two sets of verdicts come from the same saved report. A newly
  // observed case is not a fix on the intersection of these two rounds.
  const bases = panel.querySelectorAll('[data-base]')
  const draw = (base) => {
    for (const b of bases) b.setAttribute('aria-pressed', String(b.dataset.base === base))
    const previous = base === 'previous'
    const label = previous ? '上轮' : '原版'
    const version = previous ? prev.previous_version : report.baseline_version
    const counts = previous ? prev : summary
    const score = (n) => (counts.paired ? n + ' / ' + counts.paired : '不可计算')
    panel.querySelector('[data-version]').textContent =
      `${report.target_name}　·　${version} → ${candidate}`
    panel.querySelector('[data-scores]').innerHTML = metrics([
      [
        label + '正确',
        score(previous ? prev.previous_correct : summary.baseline_correct),
        '仅统计共同可判的请求',
      ],
      [
        '候选正确',
        score(counts.candidate_correct),
        `修复 ${counts.fixed} 笔 · 退化 ${counts.regressed} 笔`,
      ],
      [
        '配对覆盖',
        percent(counts.paired / summary.total),
        `共同可判 ${counts.paired} / ${summary.total} 笔`,
      ],
      previous
        ? ['新增可比', prev.gained + ' 笔', `失去可比 ${prev.lost} 笔 · 两轮缺证 ${prev.neither} 笔`]
        : ['缺证', summary.missing + ' 笔', '计入总量，单列补证'],
    ])
    rows(
      panel,
      previous ? roundChanges : changes,
      report.rows.map((row) => {
        const value = (k) =>
          row[k] == null || (typeof row[k] === 'string' && !row[k].trim())
            ? '缺证'
            : (row.literals?.[k] ?? JSON.stringify(row[k]))
        return {
          kind: previous ? row.change : row.verdict,
          cells:
            cell('业务编号', row.case_id) +
            cell('预期', value('expected')) +
            cell(label, value(base)) +
            cell('候选', value('candidate')),
        }
      }),
    )
  }
  for (const b of bases) b.onclick = () => draw(b.dataset.base)
  draw('baseline')
}

async function comparison(ctx, task, block, next, panel, attach, contract) {
  const { api, actions, user, signal } = ctx
  const demo = block.source === 'example'
  const [data, example] = await Promise.all([
    api('/api/debug'),
    demo ? ctx.get('/example/comparison') : null,
  ])
  if (signal.aborted) return
  const target = data.targets.find((t) => t.id === block.target)
  if (data.tenant !== user.tenant || !target || data.protocol !== 'fdg/debug@1') {
    next.innerHTML = notice('目标或授权范围已变化，请核对指标契约版本。', 'warn')
    return
  }
  const url = 'connections/debug?tenant=' + enc(user.tenant) + '&target=' + enc(target.id)
  const runs = data.runs.filter(
    (run) =>
      run.target === target.id &&
      run.source === block.source &&
      (!demo ||
        (run.baseline_version === example.baseline_version &&
          run.summary.total === example.records.length)),
  )
  const compareUrl = block.baseline_run ? url + '&parent=' + enc(block.baseline_run) : url
  next.innerHTML = `<div class="dl-between"><div><b>${e(target.name)} · ${demo ? '预约改期 · 合成演练' : '自备数据'}</b>
    <small>${demo ? '4 笔合成回执，运行后保存到我的调试记录。复跑使用预置修正值，不调用模型。' : '在通用调试中导入同一批脱敏请求，映射编号、预期、原版和候选，再回到本页选择报告。'}</small></div>
    ${demo ? button('runComparison', '运行示例对照', 'primary') : link(compareUrl, block.baseline_run ? '按约定基线复跑' : '新建对照')}</div>
    ${
      runs.length
        ? `<div class="dl-line">${select(
            'run',
            '已有报告',
            [
              ['', '选择要查看的报告'],
              ...runs.map((r) => [
                r.id,
                `#${r.id.slice(-8)} · ${r.baseline_version} → ${r.candidate_version} · ${r.summary.total} 笔 · ${when(r.created_at)}`,
              ]),
            ],
            '',
          )}${button('openComparison', '查看报告')}</div>`
        : ''
    }`
  panel.innerHTML = notice('先看共同可判的分母，再逐笔检查修复、退化和缺证。合计正确数相同也可能有退化。')
  const selectRun = next.querySelector('[name=run]')
  let generation = 0
  if (selectRun)
    selectRun.onchange = () => {
      generation++
      panel.innerHTML = notice('点击「查看报告」核对所选记录。')
    }
  async function run(request, opening = false) {
    const ticket = ++generation
    if (!opening && selectRun) selectRun.value = ''
    panel.innerHTML = notice('正在核对本次对照结果…')
    const report = await request.catch((error) => {
      if (!signal.aborted && generation === ticket)
        panel.innerHTML = notice('对照未完成，请核对来源后重试。', 'warn')
      throw error
    })
    if (ticket !== generation) return
    if (signal.aborted) return
    if (
      report.target !== target.id ||
      report.binding !== target.binding ||
      report.source !== block.source
    ) {
      panel.innerHTML = notice('报告与任务不匹配，请刷新后重试。', 'warn')
      return
    }
    if (
      demo &&
      (report.baseline_version !== example.baseline_version ||
        report.rows.length !== example.records.length ||
        !example.records.every((row) =>
          report.rows.some(
            (r) => row.case_id === r.case_id && row.expected === r.expected && row.baseline === r.baseline,
          ),
        ))
    ) {
      panel.innerHTML = notice('请核对本次改期演练的业务编号、预期和原版。', 'warn')
      return
    }
    // The server owns the frozen comparison basis, including JSON numeric
    // types that a JS client cannot safely distinguish after JSON.parse.
    const urlPath =
      '/contracts/' +
      enc(contract.id) +
      '/' +
      contract.version +
      '/references/' +
      enc(task.id) +
      '/debug?reference=' +
      enc(report.id)
    const check = await ctx.get(urlPath).catch((error) => {
      if (!signal.aborted && ticket === generation)
        panel.innerHTML = notice('报告已生成，任务依据未能核实，请刷新后核对。', 'warn')
      throw error
    })
    if (signal.aborted || ticket !== generation) return
    const source = check.items?.find((item) => item.reference === report.id && item.basis)
    const blocked = source ? '' : check.blocker || '报告暂不可用于本版任务。'
    comparisonResult(panel, report, url, demo && report.candidate_version === 'v2', blocked)
    const s = report.summary
    actions.attachReport = () =>
      attach(task, {
        id: report.id,
        source,
        note: `${report.baseline_version} → ${report.candidate_version}。共同可判 ${s.paired}/${s.total} 笔，正确 ${s.baseline_correct} → ${s.candidate_correct}，修复 ${s.fixed} 笔，退化 ${s.regressed} 笔。`,
      })
    actions.retryComparison = () =>
      run(api('/api/debug/runs', { method: 'POST', body: exercise(target, example, report.id) }))
  }
  actions.runComparison = () =>
    run(api('/api/debug/runs', { method: 'POST', body: exercise(target, example) }))
  actions.openComparison = () => {
    if (!selectRun.value) throw Error('请先选择报告。')
    return run(api('/api/debug/runs/' + enc(selectRun.value)), true)
  }
}

export async function evaluateTask(ctx, contract, attach) {
  const id = ctx.parts[2]
  const task = contract.definition.tasks.find((t) => t.id === id)
  const block = task?.modules.find((m) => ['evaluation', 'comparison'].includes(m.type))
  const back = href(path(contract) + '/' + enc(id), '返回契约', 'ghost')
  if (
    !block ||
    !Object.hasOwn(contract.task_actions, id) ||
    !contract.task_actions[id].includes('submit')
  ) {
    return ctx.main(notice('该任务暂不可评测，请核对执行人和前置条件。', 'warn') + back)
  }
  ctx.main(`<section class="panel dl-stack">
    ${head(task.id + ' · ' + task.name, contract.number + ' v' + contract.version + '　/　' + task.deliverable, back)}
    <div class="dl-stack" data-basis></div>
  </section>
  <section class="panel dl-stack dl-eval" aria-label="评测结果"></section>`)
  const run = block.type === 'evaluation' ? evaluation : comparison
  await run(
    ctx,
    task,
    block,
    ctx.root.querySelector('[data-basis]'),
    ctx.root.querySelector('.dl-eval'),
    attach,
    contract,
  )
}
