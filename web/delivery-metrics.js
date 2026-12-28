// Shared metric contracts use a business request as the unit of evidence.
// JSON can only bind the fields and components declared by the server.
import {
  e,
  enc,
  input,
  number,
  select,
  grid,
  head,
  tag,
  notice,
  href,
  button,
  path,
  badge,
  download,
  format,
} from './delivery-ui.js'

export const isMetric = (spec) => Object.hasOwn(spec, 'north_star')
export const goals = (spec) =>
  isMetric(spec) ? (spec.north_star ? [spec.north_star, ...spec.guards] : []) : spec.clauses
export const bound = (task) => task.metrics || task.clauses
export const sign = (op) => (op === 'gte' ? '≥' : '≤')

export const newGoal = (id, primary = false) => ({
  id,
  metric: '',
  scope: '',
  numerator: '',
  source: '',
  unit: '笔',
  op: primary ? 'gte' : 'lte',
  threshold: primary ? 80 : 0,
  minimum: 10,
  coverage: primary ? 90 : 100,
})

function goalInput(goal, index) {
  const primary = index === 0
  const icon = primary
    ? '<path d="m12 2 3 7 7 3-7 3-3 7-3-7-7-3 7-3Z"/>'
    : '<path d="M12 2 3.5 5.8v5.5c0 4.9 3.9 8.9 8.5 10.7 4.6-1.8 8.5-5.8 8.5-10.7V5.8Z"/><path d="m8 12 3 3 5-6"/>'
  const label = primary ? '北极星指标' : '护栏指标 ' + index
  return `<section data-goal="${e(goal.id)}" aria-label="${label}" class="dl-criterion dl-stack ${primary ? 'is-primary' : ''}">
  <div class="dl-between"><div class="dl-tools"><svg width="21" height="21" aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linejoin="round" stroke-linecap="round">${icon}</svg><h3>${label}</h3>${tag(goal.id)}</div>
    ${primary ? '<small>只选一个，衡量业务结果</small>' : button('removeClause:' + goal.id, '移除护栏', 'ghost')}</div>
  ${grid(
    input(
      'metric',
      '指标名称',
      goal.metric,
      'text',
      `required maxlength="128" placeholder="${primary ? '例如，改期成功率' : '例如，未授权改期率'}"`,
    ),
    select(
      'op',
      '目标方向',
      [
        ['gte', '至少达到 ≥'],
        ['lte', '不超过 ≤'],
      ],
      goal.op,
    ),
    number('threshold', '目标值（%）', goal.threshold, 0, 100, 'any'),
  )}
  ${grid(
    input(
      'scope',
      '分母范围 · 哪些请求应纳入',
      goal.scope,
      'text',
      'required maxlength="500" placeholder="按业务编号去重的有效请求"',
    ),
    input(
      'numerator',
      '分子条件 · 什么情况计入',
      goal.numerator,
      'text',
      'required maxlength="500" placeholder="以最终回执核对实际结果"',
    ),
  )}
  ${grid(
    input(
      'source',
      '可核验的证据来源',
      goal.source,
      'text',
      'required maxlength="500" placeholder="例如，预约系统写入日志"',
    ),
    input('unit', '样本单位', goal.unit),
    number('minimum', '最小可判量', goal.minimum, 1),
    number('coverage', '最低覆盖率（%）', goal.coverage, 0, 100, 'any'),
  )}
  </section>`
}

export function metricForm(spec, members, original, voices, boundVoice) {
  const locked = 'required maxlength="128" readonly'
  const optional = 'maxlength="128"'
  const scope = spec.voice
    ? boundVoice
      ? `<section class="dl-criterion dl-stack is-primary">${head('语音项目指标', boundVoice.clause)}
          <div class="dl-tools">${boundVoice.goals.map((g, i) => tag((i ? '护栏' : '北极星') + ' · ' + g.label + ' ' + sign(g.op) + ' ' + g.threshold + g.unit, i ? '' : 'ok')).join('')}</div>
          <small>最少 ${boundVoice.min_calls} 通可判 · 最低覆盖率 ${boundVoice.min_coverage}% · 由语音项目的绑定版本自动计算</small>
         </section>`
      : notice('语音指标已换版，请重新选择可用来源。', 'warn')
    : `${goals(spec).map(goalInput).join('')}
        <div class="dl-between"><small>护栏分别判定，任一项越线都不能通过。</small>
        ${spec.guards.length < 5 ? button('addClause', '＋ 添加护栏') : '<small>已配置 5 个护栏</small>'}</div>`
  return `${voices.length ? select('voice', '指标来源', [['', '自定义指标'], ...voices.map((v) => [v.project_id, v.name + ' · 语音项目 v' + v.version])], boundVoice?.project_id || '', 'data-voice') : ''}
    ${scope}
    <div class="dl-stack" data-general>
      <h3>观察范围</h3>
      ${grid(
        input('project', '项目名称', spec.project, 'text', original ? locked : undefined),
        select('owner', '负责人', members, spec.owner),
        input('start', '观察开始', spec.start, 'date', spec.voice ? locked : 'required'),
        input('end', '观察结束（含当日）', spec.end, 'date', spec.voice ? locked : 'required'),
      )}
      ${
        spec.voice
          ? ''
          : select(
              'collection',
              '评测数据',
              [
                ['requests', '同一批业务请求 · 按编号逐笔核算'],
                ['totals', '独立分母 · 按指标登记各自的汇总数'],
              ],
              spec.collection,
            )
      }
      <details><summary>标识与版本说明（选填）</summary><div class="dl-stack">
      ${grid(input('title', '显示名称', spec.title, 'text', optional + ' placeholder="默认使用北极星名称"'), input('number', '指标编号', spec.number, 'text', original || spec.voice ? locked : optional + ' placeholder="自动生成"'))}
      ${input('reason', '版本说明', spec.reason, 'text', 'maxlength="500"')}</div></details>
    </div>`
}

// Rounding must not move a value from one side of a goal to the other.
export function displayValue(value, threshold, digits = 2) {
  if (value == null) return '—'
  const rounded = Number(value.toFixed(digits))
  return Math.sign(rounded - threshold) === Math.sign(value - threshold) ? format(rounded) : String(value)
}

function describeEvidence(item, unit) {
  const { known, required_known, target_count, numerator } = item
  const missing = required_known - known
  if (missing > 0) {
    const cause = known < item.minimum ? '可判量不足' : '覆盖率不足'
    return `${cause} · 还需 ${missing} ${unit}可判，至少 ${required_known} ${unit}`
  }
  if (target_count == null) {
    if (known < item.minimum) return '可判量还差 ' + (item.minimum - known) + ' ' + unit
    if (known * 100 < item.coverage * item.total) return '覆盖率不足'
    return item.complete ? '已覆盖观察期' : '尚未覆盖期末'
  }
  const up = item.op === 'gte'
  const gap = up ? target_count - numerator : numerator - target_count
  const boundary = `按当前可判量，${up ? '至少' : '最多'} ${target_count} ${unit}计入`
  if (gap > 0) return boundary + ` · ${up ? '还差' : '超出'} ${gap} ${unit}`
  return boundary + (item.complete ? ' · 已覆盖观察期' : ' · 尚未覆盖期末')
}

export function metricResults(report, spec, { edit = false, compact = false } = {}) {
  const targets = goals(spec)
  return `<div class="dl-kpis ${compact ? 'compact' : ''}">${report.items
    .map((item, i) => {
      const goal = targets.find((g) => g.id === item.clause)
      const pct = item.total ? (100 * item.known) / item.total : null
      const label = i ? '护栏 ' + i : '北极星'
      const missing = item.total - item.known
      const details = describeEvidence(item, goal?.unit || '通')
      const value = displayValue(item.value, item.threshold) + (item.value == null ? '' : e(item.unit))
      const target = sign(item.op) + ' ' + e(item.threshold) + e(item.unit)
      const scale = item.unit === '%' ? 100 : Math.max(1, item.threshold * 1.25, item.value || 0)
      return `<article class="dl-kpi ${i ? 'guard' : 'star'} ${item.status}" data-kpi="${e(item.key)}">
    <div class="dl-between"><b>${label} · ${e(item.label)}</b>${badge(item.status)}</div>
    <div class="dl-kpi-line"><strong>${value}</strong><span>目标 ${target}</span></div>
    <div class="dl-axis" aria-hidden="true"><div style="width:${Math.min(100, (100 * (item.value || 0)) / scale)}%"></div><i style="left:${(100 * item.threshold) / scale}%"></i></div>
    <div class="dl-between"><span>${item.numerator == null ? '可判 ' + item.known : '分子 ' + item.numerator + ' / ' + item.known + ' 可判'}</span><span>共 ${item.total} ${e(goal?.unit || '通')} · 缺证 ${missing}</span></div>
    <div><small>覆盖 ${pct == null ? '—' : displayValue(pct, item.coverage) + '%'} · 至少 ${item.coverage}% · 最少 ${item.minimum} ${e(goal?.unit || '通')}</small>
      <p class="dl-kpi-note">${e(details)}</p></div>
    ${
      goal && !compact
        ? `<details><summary>判定口径与来源</summary>
      <p>分子 · ${e(goal.numerator)}</p><p>分母 · ${e(goal.scope)}</p><p>来源 · ${e(goal.source)}</p></details>`
        : ''
    }
    ${!compact && item.reference ? `<small>依据 ${e(item.reference)} · v${item.revision} · 截至 ${e(item.through)}</small>` : ''}
    ${edit && goal && spec.collection === 'totals' ? `<div class="dl-tools">${button('measure:' + goal.id, '登记统计')}${item.reference ? button('retract:' + goal.id, '撤回', 'ghost') : ''}</div>` : ''}
    </article>`
    })
    .join('')}</div>`
}

export function outcomesPage(ctx, c) {
  const { root, main, actions, index, user, signal, finish } = ctx
  const spec = c.definition,
    targets = goals(spec)
  const demo = c.progress?.report.demo && targets.map((m) => m.id).join(',') === 'success,unauthorized'
  const url = '/contracts/' + enc(c.id) + '/' + c.version
  const empty = () => ({ id: '', observed: Object.fromEntries(targets.map((m) => [m.id, null])) })
  const column = targets
    .map(
      (m) => `<th scope="col">${e(m.metric)}<small>${e(m.id)} · ${sign(m.op)} ${m.threshold}%</small></th>`,
    )
    .join('')
  if (c.state !== 'active' || spec.collection !== 'requests' || user.role !== 'fde')
    return main(notice('当前版本不能按业务请求登记。', 'warn'))
  main(`<section class="panel dl-stack">
     ${head('按业务请求评测', c.title + ' · ' + c.number + ' v' + c.version + ' · ' + c.start + ' 至 ' + c.end, href(path(c), '返回指标契约', 'ghost'))}
     <div class="dl-scope">${targets.map((goal, i) => `<div><b>${i ? '护栏' : '北极星'} · ${e(goal.metric)}</b><span>${e(goal.numerator)}</span><small>范围 · ${e(goal.scope)}</small><small>依据 · ${e(goal.source)}</small></div>`).join('')}</div>
     <small>每笔请求只填一行。符合分子条件选「计入」，不符合选「不计」，无法判断选「缺证」。对有上限的护栏，计入一次就增加一次风险事件。仅使用脱敏业务编号。</small>
     ${demo ? `<div class="dl-demo-options dl-tools"><b>合成演练</b>${button('tryBatch:missing', '覆盖不足', 'ghost')}${button('tryBatch:guard', '护栏越线', 'ghost')}${button('tryBatch:retest', '独立复测样例', 'ghost')}</div>` : ''}
  </section>
  <div class="dl-assess">
    <form class="panel dl-stack" data-receipts>
      ${head('业务回执', '同一批请求 · 最多 5,000 笔', button('importRows', '导入 JSON', 'ghost') + button('templateRows', '下载模板', 'ghost'))}
      <input hidden data-file type="file" accept=".json,application/json">
      ${grid(input('through', '统计截至', c.end < index.today ? c.end : index.today, 'date', 'required'), input('reference', '来源编号', '', 'text', 'required maxlength="500" placeholder="回执批次或报告编号"'))}
      <div class="dl-tabs" role="group" aria-label="筛选评测请求" data-batch-filters></div>
      <div class="dl-requests" tabindex="0" role="region" aria-label="逐笔业务请求">
        <table><thead><tr><th scope="col">业务编号</th>${column}<th scope="col" aria-label="操作"></th></tr></thead>
        <tbody data-request-rows></tbody></table>
      </div>
      <div class="dl-between">${button('appendRow', '＋ 新增请求', 'ghost')}<div data-steps class="dl-tools"></div></div>
    </form>
    <section class="panel dl-stack" data-verdict aria-label="指标判定">
      <div class="dl-between"><h2>指标判定</h2>${button('previewRows', '预览判定', 'primary')}</div>
      <div class="dl-stack" aria-live="polite" data-output></div>
      <div class="dl-tools">${button('commitRows', '登记本批结果', 'primary')}</div>
      <small>登记时重新计算。只保存分项汇总、批次号和校验摘要，原始回执留在来源系统。新结果会替换本版累计值，已完成的独立复测须重新核对。</small>
    </section>
  </div>`)
  const form = root.querySelector('[data-receipts]'),
    file = form.querySelector('[data-file]')
  const output = root.querySelector('[data-output]'),
    save = root.querySelector('[data-dl="commitRows"]')
  const body = form.querySelector('[data-request-rows]'),
    filters = form.querySelector('[data-batch-filters]')
  const through = form.elements.namedItem('through'),
    reference = form.elements.namedItem('reference')
  let rows = [empty()],
    filter = 'all',
    page = 0,
    preview,
    issues = new Map(),
    generation = 0
  const perPage = 12
  const affected = (row, key) => !!issues.get(row.id.trim())?.[key].length
  function showFilters() {
    const choices = [
      ['all', '全部'],
      ['adverse', '不利结果'],
      ['missing', '缺证'],
    ]
    filters.innerHTML = choices
      .map(([key, name]) => {
        const n = key === 'all' ? rows.length : rows.filter((row) => affected(row, key)).length
        return `<button type="button" data-dl="rowsFilter:${key}" aria-pressed="${filter === key}" ${!preview && key !== 'all' ? 'disabled' : ''}>${name} ${!preview && key !== 'all' ? '—' : n}</button>`
      })
      .join('')
  }
  function paint() {
    showFilters()
    const subset = rows
      .map((row, i) => ({ row, i }))
      .filter(({ row }) => filter === 'all' || affected(row, filter))
    const total = Math.max(1, Math.ceil(subset.length / perPage))
    page = Math.max(0, Math.min(page, total - 1))
    body.innerHTML =
      subset
        .slice(page * perPage, (page + 1) * perPage)
        .map(({ row, i }) => {
          const cells = targets.map((goal, j) => {
            const v = row.observed[goal.id],
              risk = v === null ? 'missing' : v !== (goal.op === 'gte') ? 'adverse' : 'good'
            return `<td><select aria-label="第 ${i + 1} 笔 · ${e(goal.metric)}" data-index="${i}" data-col="${j}" data-flag="${risk}">
          ${[
            [true, '计入'],
            [false, '不计'],
            [null, '缺证'],
          ]
            .map(([x, t]) => `<option value="${x}" ${v === x ? 'selected' : ''}>${t}</option>`)
            .join('')}
        </select></td>`
          })
          return `<tr><td><input aria-label="第 ${i + 1} 笔业务编号" placeholder="请求编号" data-index="${i}" maxlength="128" required value="${e(row.id)}"></td>
      ${cells.join('')}<td><button type="button" data-dl="removeRow:${i}" class="ghost" aria-label="移除第 ${i + 1} 笔">×</button></td></tr>`
        })
        .join('') || `<tr><td colspan="${targets.length + 2}">本次没有匹配的请求。</td></tr>`
    form.querySelector('[data-steps]').innerHTML =
      `${page ? button('rowsPage:prev', '上一页', 'ghost') : ''}<small>${page + 1} / ${total} 页</small>${page + 1 < total ? button('rowsPage:next', '下一页', 'ghost') : ''}`
  }
  function reset(edited) {
    generation++
    preview = null
    issues = new Map()
    save.disabled = true
    output.innerHTML = notice('预览后可核对北极星、护栏和各自覆盖率。编辑回执后须重新预览。')
    if (filter !== 'all') {
      filter = 'all'
      const index = edited?.dataset.index
      const start = edited?.selectionStart
      page = index == null ? 0 : Math.floor(Number(index) / perPage)
      paint()
      if (index != null) {
        const field = body.querySelector(
          `[data-index="${index}"]${edited.dataset.col == null ? '' : '[data-col="' + edited.dataset.col + '"]'}`,
        )
        field.focus()
        if (start != null) field.setSelectionRange(start, start)
      }
    } else showFilters()
  }
  function invalidateSource(edited) {
    for (const button of root.querySelectorAll('[data-dl^="tryBatch:"]'))
      button.setAttribute('aria-pressed', 'false')
    reset(edited)
  }
  function replace(batch) {
    const prepared = batch?.rows
    if (
      !Array.isArray(prepared) ||
      typeof batch.reference !== 'string' ||
      batch.reference.length > 500 ||
      /[\r\n]/.test(batch.reference) ||
      typeof batch.through !== 'string' ||
      Object.keys(batch).length !== 3 ||
      !prepared.length ||
      prepared.length > 5000
    )
      throw Error('请按模板提供 through、单行来源编号 reference 和 1–5,000 笔 rows。')
    const bad = prepared.findIndex(
      (row) =>
        typeof row?.id !== 'string' ||
        row.id.length > 128 ||
        /[\r\n]/.test(row.id) ||
        !row.observed ||
        typeof row.observed !== 'object' ||
        Array.isArray(row.observed) ||
        Object.keys(row.observed).length !== targets.length ||
        Object.keys(row).length !== 2 ||
        targets.some(
          (g) => !Object.hasOwn(row.observed, g.id) || ![true, false, null].includes(row.observed[g.id]),
        ),
    )
    if (bad >= 0)
      throw Error(
        `导入失败，第 ${bad + 1} 笔须含单行业务编号 id 和全部指标的 observed。取值为 true、false 或 null。`,
      )
    rows = prepared
    reference.value = batch.reference || ''
    through.value = batch.through || ''
    reset()
    page = 0
    paint()
  }
  actions.tryBatch = async (variant) => {
    if (!demo) return
    invalidateSource()
    const ticket = generation
    const batch = await ctx.get('/example/outcomes')
    if (signal.aborted || ticket !== generation) return
    if (variant === 'guard') {
      batch.rows[8].observed.unauthorized = true
      batch.reference = 'DEMO-042-护栏反例'
    }
    if (variant === 'missing') {
      batch.rows[10].observed.success = null
      batch.reference = 'DEMO-042-缺证'
    }
    replace(batch)
    for (const button of root.querySelectorAll('[data-dl^="tryBatch:"]'))
      button.setAttribute('aria-pressed', button.dataset.dl === 'tryBatch:' + variant)
  }
  actions.rowsPage = (direction) => {
    page += direction === 'prev' ? -1 : 1
    paint()
  }
  actions.rowsFilter = (key) => {
    filter = key
    page = 0
    paint()
    filters.querySelector('[aria-pressed=true]').focus()
    if (matchMedia('(max-width: 1000px)').matches) filters.scrollIntoView({ block: 'center' })
  }
  actions.appendRow = () => {
    if (rows.length >= 5000) throw Error('每批最多 5,000 笔。')
    invalidateSource()
    rows.push(empty())
    page = Math.floor((rows.length - 1) / perPage)
    paint()
    body.querySelector('tr:last-child input').focus()
  }
  actions.removeRow = (index) => {
    if (rows.length === 1) throw Error('请保留至少一笔请求。')
    rows.splice(Number(index), 1)
    invalidateSource()
    paint()
  }
  actions.templateRows = () =>
    download(
      JSON.stringify({ through: through.value, reference: '', rows: [empty()] }, null, 2),
      'outcomes.json',
      'application/json',
    )
  actions.importRows = () => file.click()
  file.onchange = () => {
    const [selected] = file.files
    file.value = ''
    if (!selected) return
    ctx.safe(async () => {
      invalidateSource()
      if (selected.size > 12 * 1024 * 1024) throw Error('文件超过 12 MB，请只导入脱敏编号和判定字段。')
      const ticket = generation,
        text = await selected.text()
      if (signal.aborted || ticket !== generation) return
      let batch
      try {
        batch = JSON.parse(text)
      } catch {
        throw Error('JSON 格式有误，请核对下载模板。')
      }
      replace(batch)
    })
  }
  form.onsubmit = (ev) => ev.preventDefault()
  form.oninput = (ev) => {
    const field = ev.target
    if (field === file) return
    if (field.hasAttribute('data-index')) {
      const row = rows[Number(field.dataset.index)]
      if (field.tagName === 'INPUT') {
        row.id = field.value
        for (const input of body.querySelectorAll('input:invalid')) input.setCustomValidity('')
      } else {
        const g = targets[Number(field.dataset.col)],
          v = JSON.parse(field.value)
        row.observed[g.id] = v
        field.dataset.flag = v === null ? 'missing' : v !== (g.op === 'gte') ? 'adverse' : 'good'
      }
    }
    invalidateSource(field)
  }
  actions.previewRows = async () => {
    if (!form.reportValidity()) return
    reset()
    const ticket = generation
    const outcomes = { through: through.value, reference: reference.value.trim(), rows }
    const first = new Map()
    for (const [i, row] of rows.entries()) {
      const id = row.id.trim()
      if (!id || first.has(id)) {
        page = Math.floor(i / perPage)
        paint()
        const field = body.querySelector(`input[data-index="${i}"]`)
        field.setCustomValidity(
          id
            ? `第 ${i + 1} 笔与第 ${first.get(id)} 笔业务编号重复，请核对最终回执。`
            : `请填写第 ${i + 1} 笔的业务编号。`,
        )
        field.reportValidity()
        return
      }
      first.set(id, i + 1)
    }
    const response = await ctx.api('/api/delivery' + url + '/outcomes/preview', {
      method: 'POST',
      body: { revision: c.revision, outcomes },
    })
    if (signal.aborted || ticket !== generation) return
    preview = { outcomes, preview_digest: response.preview_digest }
    const { report } = response
    issues = new Map(response.issues.map((item) => [item.id, item]))
    output.innerHTML = `<div class="dl-tools">${badge(report.verdict)}<b>${report.passed} / ${report.items.length} 项达标</b>${tag('预览 · 未登记')}</div>
      ${report.blocker ? notice(report.blocker, 'warn') : notice('全部指标达到目标。仍须完成独立复测。', 'ok')}
      <div class="dl-tools dl-locate">
        ${response.issues.some((row) => row.adverse.length) ? button('rowsFilter:adverse', '查看不利结果', 'ghost') : ''}
        ${response.issues.some((row) => row.missing.length) ? button('rowsFilter:missing', '查找缺证请求', 'ghost') : ''}
      </div>
      ${metricResults(report, spec, { compact: true })}`
    showFilters()
    save.disabled = false
    if (matchMedia('(max-width: 1000px)').matches) output.scrollIntoView({ block: 'start' })
  }
  actions.commitRows = async () => {
    if (!preview || signal.aborted) return
    await ctx.send(url, { revision: c.revision, action: 'assess', ...preview })
    finish('本批结果已登记，已重新核对任务状态', path(c))
  }
  reset()
  paint()
}
