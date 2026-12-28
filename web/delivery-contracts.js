import {
  e,
  enc,
  head,
  tag,
  notice,
  href,
  button,
  grid,
  select,
  input,
  number,
  textarea,
  note,
  metrics,
  badge,
  status,
  when,
  format,
  timeline,
  eventLabels,
  eventReferences,
  eventRecheck,
  keys,
  path,
  day,
  proofKinds,
  download,
} from './delivery-ui.js'
import { evaluateTask } from './delivery-evaluate.js'
import {
  isMetric,
  newGoal,
  goals,
  bound,
  metricForm,
  metricResults,
  displayValue,
  outcomesPage,
} from './delivery-metrics.js'
import {
  editDsl,
  exportDsl,
  moduleEditor,
  readModules,
  submissionFields,
  taskPage,
} from './delivery-modules.js'

const apiPath = (c) => '/contracts/' + enc(c.id) + '/' + c.version
const fields = (node) =>
  Object.fromEntries(
    [...node.querySelectorAll('input:not([type=checkbox]), select, textarea[name]')].map((x) => [
      x.name,
      x.type === 'number' ? (x.value === '' ? '' : Number(x.value)) : x.value.trim(),
    ]),
  )
const members = (ctx, role) =>
  ctx.index.members.filter((m) => m.role === role).map((m) => [m.id, m.name + ' · ' + m.id])
const kinds = { work: '交付', review: '独立复测', signoff: '客户签收' }
const dueInput = (name, label, date) => input(name, label, date, 'date', 'required')

function clauseEditor(c) {
  return `<section class="dl-box dl-stack" data-clause="${e(c.id)}">
   <div class="dl-between"><b>条款 ${e(c.id)}</b>${button('removeClause:' + c.id, '移除条款', 'ghost')}</div>
   ${grid(input('title', '条款号 / 标题', c.title), input('metric', '指标名称', c.metric), input('unit', '样本单位', c.unit))}
   ${textarea('scope', '适用系统、分母及证据范围', c.scope, 'required maxlength="500" rows="2"')}
   ${grid(
     select(
       'op',
       '比较方式',
       [
         ['gte', '至少达到 ≥'],
         ['lte', '不超过 ≤'],
       ],
       c.op,
     ),
     number('threshold', '目标值（%）', c.threshold, 0, 100, 'any'),
     number('minimum', '最小可判量', c.minimum, 1),
     number('coverage', '最低覆盖率（%）', c.coverage, 0, 100, 'any'),
   )}
  </section>`
}

function checks(label, name, items, selected) {
  return `<fieldset class="dl-checks"><legend>${label}</legend>${items.map(([id, title]) => `<label><input type="checkbox" name="${name}" value="${e(id)}" ${selected.includes(id) ? 'checked' : ''}> ${e(id)} · ${e(title)}</label>`).join('') || '<small>暂无选项</small>'}</fieldset>`
}

function taskEditor(ctx, t, spec, opened) {
  const clauses = goals(spec).map((x) => [x.id, isMetric(spec) ? x.metric : x.title])
  if (spec.voice) clauses.unshift(['voice', '语音合同全期指标'])
  return `<details class="dl-box" data-task="${e(t.id)}" data-kind="${e(t.kind)}" ${opened ? 'open' : ''}>
    <summary>${e(t.id)}　${e(t.name || '新增任务')} <small>${e(kinds[t.kind])} · ${e(t.weight)}% · ${e(ctx.person(t.owner))}</small></summary>
    <div class="dl-stack">${grid(input('name', '任务名称', t.name), number('weight', '验收权重（%）', t.weight, 1, 100), dueInput('due', '截止日期', t.due))}
    ${grid(
      select('owner', '执行人', members(ctx, 'fde'), t.owner),
      select('reviewer', '独立验收人', members(ctx, 'approver'), t.reviewer),
      select(
        'evidence',
        '凭据来源',
        Object.entries(proofKinds).filter(([id]) =>
          t.modules.some((m) => ['evaluation', 'comparison'].includes(m.type))
            ? id === t.evidence
            : t.kind !== 'signoff' || id === 'document' || (id === 'any' && t.evidence === 'any'),
        ),
        t.evidence,
      ),
    )}
    ${textarea('deliverable', '交付物与验收要求', t.deliverable, 'required maxlength="500" rows="2"')}
    ${moduleEditor(t)}
    ${checks(isMetric(spec) ? '关联指标' : '支持条款', 'clauses', clauses, bound(t))}
    ${checks(
      '前置任务 · 全部验收后才可提交',
      'depends',
      spec.tasks
        .filter(
          (x) => x.id !== t.id && x.kind !== 'signoff' && (t.kind === 'signoff' || x.kind !== 'review'),
        )
        .map((x) => [x.id, x.name]),
      t.depends,
    )}
    ${t.kind === 'work' ? `<div>${button('removeTask:' + t.id, '移除此任务', 'ghost')}</div>` : ''}
    </div></details>`
}

function readEditor(form, spec) {
  const values = fields(form.querySelector('[data-general]'))
  const clauses = [...form.querySelectorAll('[data-clause]')].map((x) => ({
    id: x.dataset.clause,
    ...fields(x),
  }))
  const tasks = [...form.querySelectorAll('[data-task]')].map((x, i) => {
    const picked = (name) =>
      [...x.querySelectorAll('input[name="' + name + '"]:checked')].map((f) => f.value)
    return {
      id: x.dataset.task,
      kind: x.dataset.kind,
      modules: readModules(x, spec.tasks[i]),
      ...fields(x),
      depends: picked('depends'),
      [isMetric(spec) ? 'metrics' : 'clauses']: picked('clauses'),
    }
  })
  if (isMetric(spec)) {
    const [north_star, ...guards] = [...form.querySelectorAll('[data-goal]')].map((node) => ({
      id: node.dataset.goal,
      ...fields(node),
    }))
    return {
      ...spec,
      ...values,
      number: values.number || null,
      title: values.title || null,
      north_star: north_star || null,
      guards,
      tasks,
    }
  }
  return { ...spec, ...values, clauses, tasks }
}
const nextId = (prefix, items) =>
  prefix + String(1 + Math.max(0, ...items.map(({ id }) => Number(id.slice(1)) || 0)))

export async function editContract(ctx) {
  const { parts, route, index, user, get, main, actions, root, safe, send, finish } = ctx
  const [id, version] = parts
  const original =
    route === 'new' || route === 'legacy' ? null : await get('/contracts/' + enc(id) + '/' + enc(version))
  const revise = route === 'revise'
  if (original && original.state !== (revise ? 'active' : 'draft'))
    return main(notice('该版本已冻结或不可编辑，请返回指标契约列表核对。'))
  const blank = (id) => ({
    id,
    title: '',
    scope: '',
    metric: '',
    unit: '件',
    op: 'gte',
    threshold: 90,
    minimum: 10,
    coverage: 95,
  })
  let spec = original
    ? structuredClone(original.definition)
    : route !== 'legacy'
      ? {
          title: '',
          project: '',
          number: '',
          start: index.today,
          end: day(index.today, 30),
          owner: user.id,
          north_star: newGoal('success', true),
          guards: [],
          tasks: [],
          reason: '',
          voice: null,
          collection: 'requests',
        }
      : {
          title: '',
          project: '',
          number: '',
          customer: '',
          signatory: '',
          start: index.today,
          end: day(index.today, 30),
          reason: '首次登记',
          document: '',
          owner: user.id,
          voice: null,
          clauses: [blank('C1')],
          tasks: [],
        }
  if (revise) spec.reason = ''
  const binding = () =>
    spec.voice
      ? index.voice.find((v) => v.project_id === spec.voice.project_id && v.version === spec.voice.version)
      : null
  const preselected =
    parts[0] && route === 'new' ? index.voice.find((v) => v.project_id === parts[0]) : null
  function useVoice(v) {
    spec.voice = v ? { project_id: v.project_id, version: v.version } : null
    if (v) {
      if (!original) {
        spec.number = v.contract_no
        spec.project = spec.project || v.name
        spec.title = spec.title || v.name
      }
      spec.start = v.start_date
      spec.end = v.end_date
    }
    if (isMetric(spec)) {
      spec.north_star = v ? null : newGoal('success', true)
      spec.guards = []
      spec.collection = v ? null : 'requests'
      for (const t of spec.tasks) t.metrics = [v ? 'voice' : 'success']
      return
    }
    if (v && spec.clauses.length === 1 && !spec.clauses[0].title && !spec.clauses[0].metric)
      spec.clauses = []
    else if (!v && !spec.clauses.length) spec.clauses = [blank('C1')]
    for (const t of spec.tasks)
      t.clauses = [...new Set([...t.clauses.filter((x) => x !== 'voice'), ...(v ? ['voice'] : [])])]
  }
  if (parts[0] && route === 'new') {
    if (!preselected || (version && String(preselected.version) !== version))
      return main(notice('语音指标已换版或不可用，请从当前版本进入交付工作台。'))
    const matches = index.contracts.filter(
      (x) => x.number === preselected.contract_no && ['draft', 'active'].includes(x.state),
    )
    if (matches.length) {
      main(`<section class="panel dl-stack">${head('该指标契约已登记', '请在已有版本上继续建模或发起修订。', href('contracts', '契约列表'))}
        ${matches.map((x) => `<div class="dl-line">${badge(x.state)}${href(path(x), x.title + ' · ' + x.number + ' v' + x.version)}<span>${x.customer ? e(x.customer) + ' · ' : ''}${e(x.project)}</span></div>`).join('')}</section>`)
      return
    }
    useVoice(preselected)
  }
  const form = () => root.querySelector('[data-editor]')
  let generation = 0
  const read = () => {
    spec = readEditor(form(), spec)
  }
  const current = () => [...form().querySelectorAll('details[open][data-task]')].map((x) => x.dataset.task)
  const locked = 'required maxlength="128" readonly'
  function paint(open = [], anchor = '') {
    const v = binding()
    const metric = isMetric(spec)
    const voices = index.voice.filter((x) => !original || x.contract_no === spec.number)
    const total = spec.tasks.reduce((v, t) => v + Number(t.weight), 0)
    main(`<form data-editor class="dl-stack">
    ${
      metric
        ? `<section class="panel dl-stack">${head(revise ? '修订指标契约' : original ? '编辑指标与任务' : '定义指标契约', '用一个北极星衡量业务结果。护栏单独判定，覆盖不足时保留未知。', button('editDsl', '编辑 DSL') + href(original ? path(original) : 'contracts', '返回', 'ghost'))}
      ${metricForm(spec, members(ctx, 'fde'), original, voices, v)}</section>`
        : `
    <section class="panel dl-stack">${head(revise ? '创建修订版' : original ? '编辑合同与任务' : '登记交付合同', revise ? '沿用任务定义，重新核实全部证据和签收。旧版继续有效至新版启用。' : '草稿可修改。启用时冻结条款、人员、任务依赖和验收权重。', button('editDsl', '编辑 DSL') + href(original ? path(original) : 'contracts', '返回', 'ghost'))}
    ${voices.length ? select('voice', '引用语音合同（可选）', [['', '通用合同 · 按条款登记全期统计'], ...voices.map((x) => [x.project_id, x.contract_no + ' · ' + x.name + ' v' + x.version + (x.demo ? ' · 演练' : '')])], v?.project_id || '', 'data-voice') : ''}
    ${v ? notice((v.demo ? '演练合同，结果不计正式履约。' : '') + v.clause) : spec.voice ? notice('语音合同已换版，请选择最新可用版本。', 'warn') : ''}
    <div class="dl-stack" data-general>
    ${grid(input('customer', '客户名称', spec.customer, 'text', original ? locked : undefined), input('project', '项目名称', spec.project, 'text', original ? locked : undefined), input('number', '合同编号', spec.number, 'text', original || v ? locked : undefined))}
    ${grid(input('title', '合同名称', spec.title), select('owner', '合同负责人', members(ctx, 'fde'), spec.owner), input('signatory', '客户验收代表', spec.signatory))}
    ${grid(input('start', '考核开始', spec.start, 'date', v ? locked : 'required'), input('end', '考核结束（含当日）', spec.end, 'date', v ? locked : 'required'), input('document', '签章 / 商务台账引用（可选）', spec.document, 'text', 'maxlength="300"'))}
    ${input('reason', '登记或变更原因', spec.reason, 'text', 'required maxlength="500"')}</div></section>
    <section class="panel dl-stack">${head('验收条款', '每条指标分别核对可判量、覆盖率和原始分数。', button('addClause', '＋ 增加条款'))}
    ${v ? tag('语音全期指标与护栏 · 从原项目读取', 'ok') : ''}
    ${spec.clauses.map(clauseEditor).join('')}</section>`
    }
    <section class="panel dl-stack" data-builder>${head('任务建模', metric ? '用任务检查指标的证据链。所有任务最终汇入独立复测。' : spec.tasks.length ? '前置任务可并行。复测必须汇集全部交付，签收排在期末之后。' : '首次保存时生成以下六项任务，启用前可逐项调整。', spec.tasks.length ? button('addTask', '＋ 新增任务') : metric ? button('generateTasks', '预览生成的任务') : '')}
    ${
      spec.tasks.length
        ? `<div data-weight>${tag('合计 ' + total + '% / 100%', total === 100 ? 'ok' : 'warn')}</div>
      ${spec.tasks.map((t) => taskEditor(ctx, t, spec, open.includes(t.id))).join('')}`
        : metric
          ? `<div class="dl-template dl-five">${['定义成功条件', '对齐业务回执', '测量基线', '整改与回归', '独立复测'].map((x, i) => `<div><b>${x}</b><small>${[10, 15, 15, 20, 40][i]}%</small></div>`).join('')}</div>`
          : `<div class="dl-template">${['确认范围', '业务建模', '基线评测', '整改补证', '独立复测', '客户签收'].map((x, i) => `<div><b>${x}</b><small>${[10, 15, 15, 20, 25, 15][i]}%</small></div>`).join('')}</div>`
    }
    </section><div class="dl-save"><span>${spec.tasks.length ? '保存后可核对并启用' : metric ? '保存前也可预览任务，不写入数据' : '编号、客户与项目保存后绑定'}</span><button type="submit" class="primary">${original || spec.tasks.length ? '保存草稿' : '保存并生成任务'}</button></div></form>`)
    if (ctx.signal.aborted) return
    const editor = form()
    if (anchor) editor.querySelector(anchor)?.scrollIntoView({ block: 'center' })
    editor.querySelector('[data-voice]')?.addEventListener('change', (ev) => {
      read()
      useVoice(voices.find((v) => v.project_id === ev.target.value))
      paint(current())
    })
    editor.oninput = (ev) => {
      generation++
      if (ev.target.name === 'weight') {
        const sum = [...editor.querySelectorAll('[name=weight]')].reduce(
          (v, input) => v + Number(input.value),
          0,
        )
        editor.querySelector('[data-weight]').innerHTML = tag(
          '合计 ' + sum + '% / 100%',
          sum === 100 ? 'ok' : 'warn',
        )
      }
    }
    editor.addEventListener(
      'invalid',
      (ev) => {
        const d = ev.target.closest('details')
        if (d) d.open = true
      },
      true,
    )
    editor.onsubmit = (ev) => {
      ev.preventDefault()
      safe(async () => {
        read()
        if (spec.start > spec.end) throw Error('请核对考核期开始与结束日期。')
        if (!spec.voice && !goals(spec).length) throw Error('请先定义指标。')
        if (spec.tasks.some((t) => !bound(t).length)) throw Error('每个任务都需要关联指标。')
        const saved = await send('/contracts', {
          definition: spec,
          ...(original ? { ...keys(original), revise } : {}),
        })
        if (!ctx.signal.aborted) finish('草稿已保存，尚未启用', path(saved))
      }, ev.submitter)
    }
  }
  actions.generateTasks = async () => {
    if (!form().reportValidity()) return
    read()
    const editor = form()
    const ticket = generation
    const body = { format: 'fdg.delivery/v1', definition: spec }
    const result = await ctx.api('/api/delivery/preview', { method: 'POST', body })
    if (ctx.signal.aborted || editor !== form()) return
    if (ticket !== generation) throw Error('指标已修改，请重新预览生成的任务。')
    spec = result.definition
    paint([], '[data-builder]')
  }
  actions.editDsl = () => {
    read()
    const open = current()
    editDsl(ctx, spec, original, (updated) => {
      if (updated) spec = updated
      paint(open)
      root.querySelector('[data-dl=editDsl]').focus()
    })
  }
  actions.addClause = () => {
    read()
    if (isMetric(spec)) {
      let n = 1
      while (goals(spec).some((g) => g.id === 'guard' + n)) n++
      const id = 'guard' + n
      spec.guards.push({ ...newGoal(id), unit: spec.north_star.unit })
      for (const t of spec.tasks) t.metrics.push(id)
      paint(current(), `[data-goal="${id}"]`)
      form().querySelector(`[data-goal="${id}"] [name=metric]`).focus()
      return
    }
    const id = nextId('C', spec.clauses)
    spec.clauses.push(blank(id))
    for (const task of spec.tasks) task.clauses.push(id)
    paint(current(), `[data-clause="${id}"]`)
  }
  actions.removeClause = (id) => {
    read()
    if (isMetric(spec)) {
      spec.guards = spec.guards.filter((g) => g.id !== id)
      for (const t of spec.tasks) t.metrics = t.metrics.filter((m) => m !== id)
      paint(current(), '[data-goal]')
      return
    }
    if (!spec.voice && spec.clauses.length <= 1) throw Error('请保留至少一条验收口径。')
    spec.clauses = spec.clauses.filter((c) => c.id !== id)
    for (const task of spec.tasks) task.clauses = task.clauses.filter((x) => x !== id)
    paint(current(), '[data-builder]')
  }
  actions.addTask = () => {
    read()
    const id = nextId('T', spec.tasks)
    const review = spec.tasks.find((t) => t.kind === 'review')
    const task = {
      ...review,
      id,
      kind: 'work',
      modules: [{ type: 'evidence' }, { type: 'approval' }],
      name: '',
      depends: [],
      weight: 5,
      due: spec.end,
      deliverable: '',
      evidence: 'any',
    }
    review.depends.push(id)
    spec.tasks.splice(spec.tasks.indexOf(review), 0, task)
    paint([...current(), id], `[data-task="${id}"]`)
  }
  actions.removeTask = (id) => {
    read()
    const old = spec.tasks.find((t) => t.id === id)
    spec.tasks = spec.tasks.filter((t) => t.id !== id)
    for (const task of spec.tasks)
      if (task.depends.includes(id))
        task.depends = [...new Set(task.depends.flatMap((k) => (k === id ? old.depends : [k])))]
    paint(current(), '[data-builder]')
  }
  paint()
}

function previewMeasure(form, clause, contract, today) {
  const result = form.querySelector('[data-estimate]')
  function refresh() {
    const { total, known, numerator, through } = fields(form)
    if ([total, known, numerator].some((n) => !Number.isInteger(n))) {
      result.textContent = '填写三项数量后预览指标与覆盖率。'
      return
    }
    if (numerator < 0 || numerator > known || known > total || total > 1e9) {
      result.textContent = '请核对数量，须满足 0 ≤ 分子 ≤ 可判量 ≤ 总量 ≤ 10 亿。'
      return
    }
    const missing = []
    const score = known ? (100 * numerator) / known : null
    const coverage = total ? (100 * known) / total : null
    const percent = (rate, target) => (rate == null ? '不可计算' : displayValue(rate, target) + '%')
    const op = clause.op === 'gte' ? '≥' : '≤'
    if (known < clause.minimum) missing.push('可判量还差 ' + (clause.minimum - known) + ' ' + clause.unit)
    if (coverage === null || coverage < clause.coverage) missing.push('覆盖率不足')
    if (!missing.length && (clause.op === 'gte' ? score < clause.threshold : score > clause.threshold))
      missing.push('指标未达标')
    if (through < contract.start || through > contract.end || through > today)
      missing.push('统计日期超出可登记范围')
    else if (through !== contract.end) missing.push('尚未覆盖期末')
    if (today <= contract.end) missing.push('考核期尚未结束')
    result.innerHTML = `<div>${e(clause.metric)} · ${numerator}/${known} = <b>${percent(score, clause.threshold)}</b> · 目标 ${op} ${clause.threshold}%</div>
      <div>覆盖率 · ${known}/${total} = <b>${percent(coverage, clause.coverage)}</b> · 要求 ≥ ${clause.coverage}%</div>
      <div>${tag(missing.length ? '待核对' : '预计满足本条', missing.length ? 'warn' : 'ok')} ${e(missing.join('，'))}</div>`
  }
  form.addEventListener('input', refresh)
  refresh()
}

function measureList(ctx, c, items, editable) {
  const { measures, definition } = c
  return `<div class="dl-facts">${items
    .map((x) => {
      const measured = measures[x.clause]
      const clause = definition.clauses.find((f) => f.id === x.clause)
      return `<div class="dl-fact"><div><b>${e(x.label)}</b> ${badge(x.status)}<small>${clause ? e(clause.title) + ' · ' + e(clause.scope) : '语音合同 v' + definition.voice.version + ' · 全期'}</small></div>
      <div><strong>${displayValue(x.value, x.threshold, 3)}${x.value != null ? e(x.unit) : ''}</strong><small>目标 ${x.op === 'gte' ? '≥' : '≤'} ${e(x.threshold)}${e(x.unit)}</small></div>
      <div><b>${x.numerator == null ? '' : e(x.numerator) + ' / '}${e(x.known)} 可判</b><small>总计 ${x.total} ${e(clause?.unit || '通')} · 最少 ${x.minimum}</small></div>
      <div><b>覆盖 ${x.total ? displayValue((x.known * 100) / x.total, x.coverage, 3) + '%' : '—'}</b><small>要求 ≥ ${x.coverage}%</small></div>
      ${editable && clause ? `<div class="dl-tools">${button('measure:' + x.clause, '登记统计')}${measured ? button('retract:' + x.clause, '撤回', 'ghost') : ''}</div>` : ''}
      ${measured ? `<small class="dl-wide">依据 ${e(measured.reference)} · 第 ${measured.revision} 版 · 截至 ${e(measured.through)} ${x.complete ? '' : ' · 尚未覆盖期末'}</small>` : ''}
    </div>`
    })
    .join('')}</div>`
}

function summaryPanel(ctx, c, report, owner) {
  const metric = isMetric(c.definition)
  const cycle = report.cycle
  const obs = cycle?.observation?.north_star
  const editBatch = metric && owner && c.definition.collection === 'requests'
  const controls = editBatch
    ? href('outcomes/' + enc(c.id) + '/' + c.version, '按回执评测', 'primary') +
      (report.items.some((x) => x.reference) ? button('retract', '撤回整批', 'ghost') : '')
    : ''
  return `<section class="panel dl-stack" id="dl-measures">${head(metric ? '北极星与护栏' : '全期指标与证据', '逐项核对分母、覆盖率和原始分数。指标结果与任务进度分别计算。', badge(report.verdict || (report.ready ? 'pass' : report.items.some((x) => x.status === 'fail') ? 'fail' : 'unknown')) + controls)}
    ${report.demo ? notice(metric ? '演练项目，独立复测结果单列。' : '来源为演练项目，签收演练不会计入正式履约。', 'warn') : ''}
    ${report.blocker ? notice(report.blocker, 'warn') : ''}
    ${metric ? metricResults(report, c.definition, { edit: owner }) : measureList(ctx, c, report.items, owner)}
    ${
      cycle
        ? `<div class="dl-notice"><b>最近整改复测窗口</b>　${badge(cycle.status)} ${obs ? e(obs.label) + ' ' + format(obs.value) + e(obs.unit) + ' · ' + obs.known + ' / ' + obs.total + ' 可判' : ''}
      <small>最少新增 ${cycle.min_new_calls} 通 · ${cycle.closed_at ? '窗口已关闭' : '仍在采集'} · 单独展示，不覆盖全期结论。</small>
      ${cycle.observation?.guards?.length ? `<details><summary>核对复测护栏</summary>${cycle.observation.guards.map((g) => `<p>${e(g.label)}　${format(g.value)}${e(g.unit)}　${badge(g.status)}</p>`).join('')}</details>` : ''}</div>`
        : ''
    }
    </section>`
}

// These counts are reconstructed by the server. The author may edit the note,
// but cannot replace the results presented to the approver.
function assessmentText(a) {
  if (!a) return ''
  if (a.kind === 'evaluation')
    return `检查点通过 ${a.passed}/${a.known} · 可判 ${a.known}/${a.total} · 失败 ${a.failed} · 缺证 ${a.unknown} · 异常 ${a.errors}`
  const base = `共同可判 ${a.paired}/${a.total} · 原版到候选正确 ${a.baseline_correct} → ${a.candidate_correct} · 修复 ${a.fixed} · 退化 ${a.regressed} · 缺证 ${a.missing}`
  const p = a.previous
  if (!p) return base
  const score = p.paired ? `正确 ${p.previous_correct} → ${p.candidate_correct}` : '无法比较正确数'
  return (
    base +
    `。较上轮 · 共同可判 ${p.paired}/${a.total} · ${score} · 修复 ${p.fixed} · 退化 ${p.regressed} · 新增可比 ${p.gained} · 失去可比 ${p.lost}`
  )
}

function assessment(claim) {
  const result = assessmentText(claim.assessment)
  return result ? notice('系统复核 · ' + result) : ''
}

function taskRows(ctx, c) {
  const { person } = ctx
  const tasks = c.progress?.tasks || c.definition.tasks
  const definitions = new Map(c.definition.tasks.map((t) => [t.id, t]))
  return tasks
    .map((t, i) => {
      // Older active and archived progress rows predate the module catalog.
      const task = t.modules ? t : { ...t, modules: definitions.get(t.id).modules }
      const allowed = Object.hasOwn(c.task_actions, t.id) ? c.task_actions[t.id] : []
      const { buttons, summary } = taskPage(c, task, allowed, ctx.user.role)
      const review = allowed.includes('accept')
      const proof = t.claim?.proof
      return `<article class="dl-task ${t.state === 'accepted' ? 'is-done' : ''}" data-task-row="${e(t.id)}">
      <div class="dl-index">${t.state === 'accepted' ? '✓' : String(i + 1).padStart(2, '0')}</div>
      <div><div class="dl-tools"><b>${e(t.name)}</b>${t.state ? badge(t.state) : tag(kinds[t.kind])}${t.overdue ? tag('逾期', 'bad') : ''}</div>
      <p>${e(t.deliverable)}</p>${summary}
      <small>${e(person(t.owner))} 执行 → ${e(person(t.reviewer))} 验收　·　${e(t.due)} 截止</small>
      <small>${e(t.id)} · ${t.depends.length ? '前置 ' + e(t.depends.join('、')) : '无前置'} · 指标 ${e(bound(t).join('、'))} · ${e(proofKinds[t.evidence])}</small>
      ${t.blocker || t.returned ? `<p class="dl-risk">${e(t.blocker || t.returned)}</p>` : ''}
      ${
        proof
          ? `<details ${review ? 'open' : ''}><summary>${e(proofKinds[proof.kind])} · ${e(proof.reference)}</summary>
        ${assessment(t.claim)}<p>交付说明 · ${e(proof.note)}</p><small>由 ${e(person(t.claim.actor))} 提交 · ${when(t.claim.at)}</small>
        ${proof.signer ? `<p>签收人 ${e(proof.signer)} · ${e(proof.received)}</p>` : ''}
        ${t.claim.accepted ? `<p>${e(person(t.claim.accepted.actor))} · ${e(t.claim.accepted.note)}</p>` : ''}
        </details>`
          : ''
      }</div>
      <div class="dl-right"><strong>${t.weight}%</strong><div class="dl-tools">${buttons}</div></div>
    </article>`
    })
    .join('')
}

// Render report identifiers as literal Markdown code. A longer delimiter keeps
// embedded backticks intact, including an identifier which starts or ends in one.
function referenceSpan(value) {
  if (!value) return ''
  const line = String(value).replace(/[\r\n]+/g, ' ')
  const width = (line.match(/`+/g) || []).reduce((n, run) => Math.max(n, run.length + 1), 1)
  const fence = '`'.repeat(width)
  const pad = /^`|`$/.test(line) ? ' ' : ''
  return fence + pad + line + pad + fence
}

function exportProgress(c, person) {
  const p = c.progress
  const plain = (x) =>
    String(x ?? '')
      .replace(/[\r\n]+/g, ' ')
      .replace(/[\\|<>`[\]!*_~#&]/g, '\\$&')
  const line = (...items) => items.filter(Boolean).join(' · ')
  const rows = [
    ['#', plain(c.title), '·', referenceSpan(c.number), 'v' + c.version].join(' '),
    '',
    line(
      plain(c.customer),
      plain(c.project),
      c.start + ' 至 ' + c.end,
      c.state === 'active' ? '生效版本' : status[c.state],
      status[p.status],
    ),
    '',
    line(
      '负责人 ' + plain(person(c.owner)),
      '版本修订 ' + c.revision,
      '导出时间 ' + new Date().toISOString(),
    ),
    ...(p.report.demo
      ? ['', c.metric_contract ? '演练数据，未计入正式复测。' : '演练数据，仅供验证流程，未计入正式履约。']
      : []),
    ...(c.state === 'archived' ? ['', '历史版本，按归档时的进度展示。'] : []),
    '',
    `执行 ${p.submitted}/${p.total}　验收 ${p.weight}%　计划应验收 ${p.planned}%　逾期 ${p.overdue} 项`,
    '',
    line(
      '已验收 ' + p.accepted + ' 项',
      '阻塞 ' + p.blocked + ' 项',
      p.next.length && '下一步 ' + plain(p.next.join('、')),
    ),
    '',
    '## 全期指标',
    '',
    plain(p.report.blocker || '全期指标满足约定'),
    '',
  ]
  if (p.report.cycle)
    rows.push(
      line('新增复测', referenceSpan(p.report.cycle.id), status[p.report.cycle.status]) +
        '，与全期指标分列。',
      '',
    )
  for (const x of p.report.items) {
    const role = x.role === 'north_star' ? '北极星' : x.role === 'guard' ? '护栏' : ''
    const value = x.value == null ? '不可计算' : displayValue(x.value, x.threshold, 3) + plain(x.unit)
    const coverage = x.total ? displayValue((x.known * 100) / x.total, x.coverage, 3) + '%' : '—'
    rows.push(
      '- ' +
        line(
          role,
          plain(x.label),
          value,
          status[x.status],
          '阈值 ' + (x.op === 'gte' ? '≥' : '≤') + x.threshold + plain(x.unit),
        ),
      '  - ' +
        line(
          x.numerator != null && '分子 ' + x.numerator,
          '可判 ' + x.known + '/' + x.total,
          '覆盖 ' + coverage,
          '至少 ' + x.minimum,
          '最低覆盖率 ' + x.coverage + '%',
        ),
      '  - ' +
        line(
          x.complete ? '已覆盖期末' : '期末待核对',
          x.through && '截至 ' + x.through,
          referenceSpan(x.reference),
        ),
    )
  }
  rows.push('', '## 任务与依据', '')
  for (const t of p.tasks) {
    const proof = t.claim?.proof
    rows.push(
      '- ' + line(plain(t.id), plain(t.name), t.weight + '%', status[t.state]),
      '  - ' +
        line(
          '执行 ' + plain(person(t.owner)),
          '验收 ' + plain(person(t.reviewer)),
          '截止 ' + t.due,
          p.next.includes(t.id) && '下一步 ' + plain(person(t.next_owner)),
        ),
    )
    const reason = t.blocker || t.returned || (!proof && t.deliverable)
    if (reason) rows.push('  - ' + plain(reason))
    if (proof) rows.push('  - 凭据 ' + referenceSpan(proof.reference))
    if (t.claim?.assessment) rows.push('  - ' + plain(assessmentText(t.claim.assessment)))
    for (const check of proof?.checks || []) rows.push('  - ☑ ' + plain(check))
  }
  rows.push('', '## 交付记录', '')
  for (const { at, actor, action, detail } of c.events) {
    rows.push(
      '- ' +
        line(
          at,
          plain(person(actor)),
          eventLabels[action] || plain(action),
          plain(detail.task),
          plain(detail.clause),
          ...eventReferences(detail).map(referenceSpan),
          status[detail.verdict],
          plain(detail.note),
          plain(eventRecheck(detail)),
        ),
    )
  }
  rows.push(
    '',
    c.metric_contract
      ? '请按凭据编号复核原始报告和业务回执。任务验收进度与指标判定分别计算。'
      : '外部回执由经办人登记。请以客户原始凭据为准。',
  )
  download(rows.join('\n'), 'FDG-' + c.id + '-v' + c.version + '.md')
}

function evidenceDialog(ctx, c, t, perform, report) {
  const sign = t.kind === 'signoff'
  const body = `<p>${e(t.deliverable)}</p>${submissionFields(ctx, c.definition, t)}`
  let selected
  const form = ctx.dialog(
    sign ? '登记客户签收' : '提交交付凭据',
    body,
    (values, node) => {
      const checks = [...node.querySelectorAll('[data-confirm]:checked')].map((x) => x.value)
      const evidence = { ...values, ...(checks.length ? { checks } : {}) }
      if (selected && selected.reference === values.reference) evidence.basis = selected.basis
      return perform({ action: 'submit', task: t.id, evidence })
    },
    '提交独立验收',
  )
  if (sign) return
  const kind = form.elements.namedItem('kind')
  const reference = form.elements.namedItem('reference')
  const area = form.querySelector('[data-available]')
  let lookup = 0
  async function showRecent() {
    const key = ++lookup
    selected = undefined
    reference.value = ''
    area.hidden = kind.value === 'document'
    if (area.hidden) return
    area.innerHTML = '<small role="status">正在核对最近的记录…</small>'
    try {
      const { items } = await ctx.get(apiPath(c) + '/references/' + enc(t.id) + '/' + enc(kind.value))
      if (ctx.signal.aborted || key !== lookup || !form.isConnected) return
      if (!items.length) {
        area.innerHTML = '<small>最近的记录中没有可选凭据，可手动填写更早的来源编号。</small>'
        return
      }
      area.innerHTML =
        '<label class="field">最近可用的凭据<select><option value="">选择一条记录或手动填写</option></select></label>'
      const picker = area.querySelector('select')
      for (const item of items)
        picker.add(
          new Option(
            [item.label, item.reference, when(item.at)].filter(Boolean).join(' · '),
            item.reference,
          ),
        )
      picker.onchange = () => {
        selected = items.find((x) => x.reference === picker.value)
        reference.value = selected?.reference || ''
      }
    } catch (error) {
      if (!ctx.signal.aborted && key === lookup && form.isConnected) area.textContent = error.message
    }
  }
  reference.oninput = () => {
    selected = undefined
    const picker = area.querySelector('select')
    if (picker) picker.value = ''
  }
  if (report) {
    selected = report.source
    reference.readOnly = true
    reference.value = report.id
    form.elements.namedItem('note').value = report.note
    return
  }
  kind.onchange = showRecent
  showRecent()
}

export async function contractPage(ctx) {
  const {
    parts,
    send,
    index,
    person,
    actions,
    user,
    main,
    dialog,
    finish,
    contract: c,
    versions: all,
  } = ctx
  const { id, version } = c
  if (ctx.signal.aborted) return
  const spec = c.definition,
    p = c.progress
  if (ctx.route === 'evaluate') {
    return evaluateTask(ctx, c, (task, report) => evidenceDialog(ctx, c, task, perform, report))
  }
  const owner =
    user.role === 'fde' &&
    (user.id === spec.owner || !index.members.some((m) => m.id === spec.owner && m.role === 'fde'))
  const metric = isMetric(spec)
  if (ctx.route === 'outcomes')
    return owner ? outcomesPage(ctx, c) : main(notice('仅负责人可登记业务回执。', 'warn'))
  const draft = c.state === 'draft'
  const route = enc(id) + '/' + version
  const buttons = [href('contracts', metric ? '契约列表' : '合同列表', 'ghost')]
  if (user.role === 'fde') buttons.push(button('exportDsl', '导出 DSL'))
  if (p) buttons.push(button('export', '导出进度'))
  if (draft && owner)
    buttons.push(
      button('discard', '废弃草稿', 'ghost'),
      href('edit/' + route, metric ? '编辑指标与任务' : '编辑合同与任务', ''),
      button('activate', '启用本版', 'primary'),
    )
  if (c.state === 'active' && owner && !all.some((x) => x.state === 'draft'))
    buttons.push(href('revise/' + route, '创建修订版', 'ghost'))
  if (p?.invalid.length && c.state === 'active' && user.role !== 'auditor')
    buttons.push(button('refresh', '核实失效凭据'))
  const report = p?.report || c.preview
  const weight = spec.tasks.reduce((v, t) => v + t.weight, 0)
  main(`<section class="panel dl-stack">
    <div class="dl-between"><div class="dl-tools">${badge(c.state === 'active' ? p.status : c.state)} <small>${e(c.number)} · v${c.version}</small></div><div class="dl-tools">${buttons.join('')}</div></div>
    <div><h2 class="dl-title">${e(c.title)}</h2><p>${c.customer ? e(c.customer) + '　/　' : ''}${e(c.project)}</p></div>
    <div class="dl-meta"><span>观察期 <b>${e(c.start)} 至 ${e(c.end)}</b></span><span>负责人 <b>${e(person(c.owner))}</b></span>${spec.signatory ? `<span>客户代表 <b>${e(spec.signatory)}</b></span>` : ''}</div>
    ${spec.document ? `<small>商务台账 · ${e(spec.document)}</small>` : ''}
    ${all.length > 1 ? `<div class="dl-tools">${all.map((x) => href(path(x), 'v' + x.version + ' ' + status[x.state], x.version === c.version ? 'primary' : 'ghost')).join('')}</div>` : ''}</section>
    ${metric && report ? summaryPanel(ctx, c, report, c.state === 'active' && owner) : ''}
    ${
      p
        ? metrics([
            [
              '执行进度',
              p.execution + '%',
              p.submitted + ' / ' + p.total + ' 项凭据有效',
              p.execution,
              'blue',
            ],
            ['验收进度', p.weight + '%', p.accepted + ' 项通过 · 计划应验收 ' + p.planned + '%', p.weight],
            [
              '指标达标数',
              report.unavailable ? '待核实' : report.passed + ' / ' + report.items.length,
              report.ready ? '全期达标' : report.blocker,
            ],
            [
              '逾期任务',
              p.overdue + ' 项',
              '前置未满足 ' +
                p.blocked +
                ' 项 · ' +
                (p.variance === 0
                  ? '符合计划'
                  : (p.variance > 0 ? '领先 ' : '落后 ') + Math.abs(p.variance) + ' 个百分点'),
            ],
          ])
        : notice(
            (spec.reason ? '版本说明 · ' + spec.reason + '。' : '') +
              '共 ' +
              spec.tasks.length +
              ' 项任务，权重 ' +
              weight +
              '%。',
          )
    }
    ${c.state === 'archived' ? notice('历史版本保留归档时的进度，仅供追溯。') : ''}
    ${p?.invalid.length ? notice('依据变化，已暂停计入 ' + p.invalid.join('、') + ' 的进度，请重新核实。', 'warn') : ''}
    <section class="panel dl-stack">${head(draft ? '任务模型' : '交付任务', '所有前置任务通过后才能提交。执行人提交，指定验收人独立核验。', draft && owner ? href('edit/' + route, '编辑任务', 'ghost') : '')}
    ${taskRows(ctx, c)}</section>
    ${!metric && report ? summaryPanel(ctx, c, report, c.state === 'active' && owner) : ''}
    ${draft && spec.clauses?.length ? `<section class="panel dl-stack"><h2>条款口径</h2>${spec.clauses.map((x) => `<div><b>${e(x.title)} · ${e(x.metric)} ${x.op === 'gte' ? '≥' : '≤'} ${x.threshold}%</b><p>${e(x.scope)} · 最少 ${x.minimum} ${e(x.unit)} · 覆盖率 ≥ ${x.coverage}%</p></div>`).join('')}</section>` : ''}
    <details class="panel"><summary>进度记录 · ${c.events.length} 条</summary>${timeline(c.events, person)}</details>`)
  const focus = parts[2]
  if (focus && !ctx.signal.aborted) {
    const item = [...ctx.root.querySelectorAll('[data-task-row]')].find(
      (node) => node.dataset.taskRow === focus,
    )
    if (item) {
      item.tabIndex = -1
      item.focus({ preventScroll: true })
      item.scrollIntoView({ block: 'center' })
    }
  }
  async function perform(values) {
    await send(apiPath(c), { revision: c.revision, ...values })
    finish('交付回执已登记', ctx.route === 'evaluate' ? path(c) + '/' + enc(values.task) : undefined)
  }
  actions.export = () => exportProgress(c, person)
  actions.exportDsl = () => exportDsl(c)
  actions.jumpToMeasures = () => {
    const measures = ctx.root.querySelector('#dl-measures')
    measures.tabIndex = -1
    measures.focus({ preventScroll: true })
    measures.scrollIntoView({ block: 'center' })
  }
  actions.activate = () =>
    dialog(
      metric ? '启用指标契约' : '启用交付合同',
      `<p>确认冻结 ${e(c.number)} v${c.version} 的 ${spec.tasks.length} 项任务与 ${weight}% 权重。启用后原版将归档，新版须重新提交全部凭据。</p>`,
      () => perform({ action: 'activate' }),
      '确认启用',
    )
  actions.discard = () =>
    dialog('废弃当前草稿', note(), (v) => perform({ action: 'discard', ...v }), '确认废弃')
  actions.refresh = () => perform({ action: 'refresh' })
  actions.submit = (id) =>
    evidenceDialog(
      ctx,
      c,
      spec.tasks.find((x) => x.id === id),
      perform,
    )
  for (const [action, label] of [
    ['accept', '验收通过'],
    ['reject', '退回任务'],
    ['withdraw', '撤回交付凭据'],
  ]) {
    actions[action] = (id) => {
      const task = p.tasks.find((x) => x.id === id)
      dialog(
        label,
        `<p>${e(task.name)} · ${e(task.claim.proof.reference)}</p>${assessment(task.claim)}<p>交付说明 · ${e(task.claim.proof.note)}</p>${action === 'withdraw' ? notice('依赖此凭据的后续任务将同时退回重验，历史记录保留。', 'warn') : ''}${note()}`,
        (v) => perform({ action, task: id, ...v }),
        label,
      )
    }
  }
  actions.retract = (clause) =>
    dialog(
      clause ? '撤回指标统计' : '撤回整批回执',
      notice(
        metric ? '北极星与护栏将重新核对，相关的复测结果失效。' : '复测及签收结果将重新核实。',
        'warn',
      ) + note(),
      (v) => perform({ action: 'retract', clause, ...v }),
      '撤回',
    )
  actions.measure = (id) => {
    const x = goals(spec).find((row) => row.id === id)
    const m = c.measures[id] || {}
    const form = dialog(
      '登记全期累计统计',
      `<p>${e(x.title || x.id)} · ${e(x.metric)} · ${e(x.scope)}</p>
      ${x.numerator ? `<p>分子 · ${e(x.numerator)}</p><small>依据 · ${e(x.source)}</small>` : ''}
      ${grid(number('total', '总量（' + x.unit + '）', m.total), number('known', '可判量', m.known), number('numerator', '符合指标条件的数量', m.numerator))}
      ${dueInput('through', '自考核期起累计至', c.end < index.today ? c.end : index.today)}${input('reference', '统计凭据编号')}
      <div data-estimate class="dl-estimate" role="status" aria-live="polite"></div>
      <small>预览仅供核对，以保存后的原始分数判定为准。重新登记会触发独立复测。</small>`,
      (v) =>
        perform({
          action: 'measure',
          clause: id,
          measure: { ...v, total: +v.total, known: +v.known, numerator: +v.numerator },
        }),
      '登记并核对',
    )
    previewMeasure(form, x, c, index.today)
  }
}
