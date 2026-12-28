import { h, opts, badge, button, readLocal, time, tip } from './cap_ui.js'

const field = (label, name, contents) =>
  `<label class="field">${h(label)}<select aria-label="${h(label)}" name="${h(name)}">${contents}</select></label>`
const base = '/api/debug'
const protocol = 'fdg/debug@1'
const fields = { case_id: '业务编号', expected: '预期值', baseline: '原输出', candidate: '候选输出' }
const outcomes = {
  improved: '有改善',
  regression: '出现退化',
  unchanged: '正确数未变',
  incomplete: '证据不全',
}
const verdicts = {
  fixed: '已修复',
  regressed: '退化',
  failed: '仍错误',
  missing: '缺证',
  passed: '保持正确',
}
const changes = {
  regressed: '较上轮退化',
  lost: '失去可比',
  fixed: '较上轮修复',
  gained: '新增可比',
  failed: '两轮都错',
  passed: '两轮都对',
  neither: '两轮缺证',
}
const example = [
  { 单号: 'Q-01', 标准: '待核对', 原版: '已完成', 新版: '待核对' },
  { 单号: 'Q-02', 标准: '已完成', 原版: '已完成', 新版: '已完成' },
  { 单号: 'Q-03', 标准: '已拒绝', 原版: '已拒绝', 新版: '已拒绝' },
]
const source = (run) => (run.source === 'example' ? '合成演练' : '自备数据')
const version = (run) => `${h(run.baseline_version)} → ${h(run.candidate_version)}`
const escapeId = encodeURIComponent
const group = (name, label, count, contents) =>
  `<section class="panel cap-stack" data-shelf="${name}" tabindex="-1">
    <div class="cap-header"><h2>${label}</h2>${badge(count + ' 条', 'gray')}</div>
    ${count ? `<div class="cap-scroll dbg-shelf cap-stack" tabindex="0" role="region" aria-label="${label}列表">${contents}</div>` : contents}
  </section>`
const outcome = (key, followup = false) =>
  badge((followup && key !== 'incomplete' ? '较原版' : '') + outcomes[key], key === 'improved' ? 'good' : key === 'unchanged' ? 'gray' : key === 'regression' ? 'bad' : 'warn')
const literal = (row, key) => row.literals?.[key] ?? JSON.stringify(row[key])
const rawValue = (value, text) =>
  value == null || (typeof value === 'string' && !value.trim())
    ? '<span class="dbg-empty">缺值</span>'
    : h(text)

function method(lesson) {
  return `<article class="dbg-lesson">
    <div class="cap-header"><strong>${h(lesson.title)}</strong>${outcome(lesson.outcome)}</div>
    <small>${h(lesson.target_name)} · ${version(lesson)} · ${source(lesson)} · ${lesson.summary.paired} 条</small>
    <dl><dt>判断依据</dt><dd>${h(lesson.reason)}</dd>
    <dt>调整方法</dt><dd>${h(lesson.action)}</dd>
    <dt>不适用</dt><dd>${h(lesson.boundary)}</dd></dl></article>`
}

function feedback(lesson) {
  const counts = (label, stats) => {
    return Object.keys(stats).length
      ? `<span>${label} · 改善 ${stats.improved || 0} · 退化 ${stats.regression || 0} · 持平 ${stats.unchanged || 0}${stats.incomplete ? ` · 另有 ${stats.incomplete} 次缺证` : ''}</span>`
      : ''
  }
  return `<div class="dbg-counts"><b>复验 ${lesson.retests} 次</b>${counts('合成演练', lesson.breakdown.example)}${counts('自备数据', lesson.breakdown.local)}</div>`
}

function historyWarning(delta) {
  if (!delta) return ''
  const warnings = ['regressed', 'lost'].filter((k) => delta[k]).map((k) => changes[k] + ' ' + delta[k])
  return warnings.length ? `<small class="dbg-mark regressed">${warnings.join(' · ')}</small>` : ''
}

function library(data, current, report) {
  const cards = data.lessons
    .map(
      (l) => `<div class="dbg-card">
    ${method(l)}
    ${feedback(l)}
    <div class="row">${button('复用经验', 'reuse', false, `data-id="${h(l.id)}"`)}
    ${l.mine ? button('看原报告', 'read', false, `data-id="${h(l.run_id)}"`) + button('停用', 'retire', false, `data-id="${h(l.id)}"`) : ''}</div>
  </div>`,
    )
    .join('')
  const history = data.runs
    .map(
      (
        r,
      ) => `<button type="button" class="dbg-history" data-cap="read" data-id="${h(r.id)}" ${current === r.id ? 'aria-current="true"' : ''}>
    <span><b>${h(r.target_name)}</b> · ${version(r)}<small>${h(time(r.created_at))} · ${source(r)} · ${r.summary.total} 条</small>${historyWarning(report?.id === r.id ? report.vs_parent : r.vs_parent)}</span>${outcome(r.outcome, r.parent_id)}
  </button>`,
    )
    .join('')
  return `<aside class="cap-stack">
    ${group('lessons', '租户经验', data.lessons.length, cards ? `<small>仅作参考。按系统与对照内容去重，缺证不计入复验次数。</small>${cards}` : '<p class="dbg-empty">还没有经验。核对完一组输出后，记录为什么改、怎么改，以及何时不适用。</p>')}
    ${group('history', '我的调试记录', data.runs.length, history || '<p class="dbg-empty">运行对照后可在这里回看，或继续调试下一版。</p>')}
  </aside>`
}

function lookup(total) {
  return `<div class="dbg-lookup">
    <input type="search" aria-label="查找业务编号" placeholder="查找业务编号" autocomplete="off">
    <small aria-live="polite" data-matches>显示 ${total} / ${total} 条</small>
  </div><p class="dbg-empty" data-no-match hidden>没有符合条件的业务编号</p>`
}

const allRows = (active) => button('全部', 'filter', false, `aria-pressed="${active}"`)
function filters(report, by, only = '') {
  const [labels, counts] = by === 'change' ? [changes, report.vs_parent] : [verdicts, report.summary]
  if (!counts) return ''
  return Object.keys(labels)
    .filter((key) => counts[key] && (!only || only === by + '.' + key))
    .map((key) => button(labels[key] + ' ' + counts[key], 'filter', false,
      `data-by="${by}" data-key="${key}" aria-pressed="${!!only}"`))
    .join('')
}

function roundSummary(report) {
  const delta = report.vs_parent
  if (!delta) return ''
  const score = delta.paired ? `正确 ${delta.previous_correct} → ${delta.candidate_correct}` : '正确数不可计算'
  return `<section class="dbg-round" aria-label="与上轮对照">
    <div class="cap-header"><strong>上轮 ${h(delta.previous_version)} → 本轮 ${h(report.candidate_version)}</strong>
      <span>共同可比 ${delta.paired} / ${report.summary.total} · ${score}</span></div>
    <div class="row dbg-filters" role="group" aria-label="按上轮变化筛选">${filters(report, 'change')}</div>
  </section>`
}

// Filtering affects only the visible rows. A retest always retains the entire original batch.
function wireLookup(body, rows) {
  const area = body.querySelector('[data-list]')
  if (!area) return
  const search = body.querySelector('.dbg-lookup input')
  const matches = body.querySelector('[data-matches]')
  const empty = body.querySelector('[data-no-match]')
  const entries = area.querySelectorAll('[data-verdict], [data-candidate]')
  const buttons = body.querySelectorAll('[data-cap=filter]')
  const select = (filter) => {
    for (const item of buttons) item.setAttribute('aria-pressed', String(item === filter))
  }
  const update = () => {
    const query = search.value.trim().toLowerCase()
    const { key, by } = body.querySelector('[data-cap=filter][aria-pressed=true]')?.dataset || {}
    let count = 0
    entries.forEach((el, i) => {
      const row = rows[i]
      el.hidden = (key && row[by] !== key) || !String(row.case_id).toLowerCase().includes(query)
      if (!el.hidden) count++
    })
    matches.textContent = `显示 ${count} / ${rows.length} 条`
    empty.hidden = count !== 0
    area.hidden = !count
    area.scrollTop = 0
  }
  search.oninput = update
  area.addEventListener('invalid', (event) => {
    if (event.target.closest('[hidden]')) {
      search.value = ''
      select(body.querySelector('[data-cap=filter]:not([data-key])'))
      update()
    }
  }, true)
  for (const filter of buttons) {
    filter.onclick = () => {
      select(filter)
      update()
    }
  }
  if (body.querySelector('[data-candidates] [data-key]')) update()
}

function caseEditor(parent, focus) {
  if (!parent) return ''
  const selected = focus && (filters(parent, 'change', focus) || filters(parent, 'verdict', focus))
  const editors = parent.rows
    .map(
      (r, i) => `<label class="field" data-candidate>
    <b>${h(r.case_id)}</b><small>预期 ${h(literal(r, 'expected'))} · 原输出 ${h(literal(r, 'baseline'))}</small>
    <input data-edit="${i}" aria-label="${h(r.case_id)} 的候选输出" value="${h(literal(r, 'candidate'))}" required>
  </label>`,
    )
    .join('')
  return `<div data-candidates class="cap-inset cap-stack"><strong>逐笔调整候选输出</strong>
    <small>按 JSON 格式填写，文本保留双引号。下方数据同步更新。直接改原始数据将退出逐笔编辑。</small>
    ${selected ? `<div class="row dbg-filters"><small>沿用上份报告的筛选 · 仍提交全部 ${parent.rows.length} 条</small>
      ${allRows(false)}${selected}</div>` : ''}
    ${lookup(parent.rows.length)}
    <div class="cap-form cap-scroll dbg-editors" role="region" tabindex="0" aria-label="逐笔编辑" data-list>${editors}</div></div>`
}

function connectEditors(form, report) {
  const wrap = form.querySelector('[data-candidates]')
  // Only one candidate changes per keystroke. Keep the frozen JSON literals
  // (including 1.0) and other rows intact while updating the full export.
  const columns = Object.keys(fields).map((key) => [key, JSON.stringify(report.mapping[key])])
  const line = (row, value) => {
    const pairs = []
    for (const [key, name] of columns) {
      const text = key === 'candidate' ? value : literal(row, key)
      if (text === 'null' && row.omitted?.includes(key)) continue
      pairs.push(name + ':' + text)
    }
    return '{' + pairs.join(',') + '}'
  }
  const rows = report.rows.map((row) => line(row, literal(row, 'candidate')))
  // A valid import near 3 MiB can overflow just from expanded column names
  // or pretty-printing. Keep the mapped names and count UTF-8 bytes per row.
  const encoder = new TextEncoder()
  const size = (text) => encoder.encode(text).length
  let prettyBytes = rows.reduce((n, row) => n + size(row) + 2, 2)
  const render = () => {
    form.elements.records.value = prettyBytes <= 3 * 1024 * 1024
      ? '[\n' + rows.join(',\n') + '\n]'
      : '[' + rows.join(',') + ']'
  }
  wrap.oninput = (e) => {
    const input = e.target
    if (!input.matches('[data-edit]')) return
    try {
      const value = JSON.parse(input.value)
      if (value !== null && typeof value === 'object') throw Error()
      input.setCustomValidity('')
    } catch {
      input.setCustomValidity('请输入 JSON 文本、数字、布尔值或 null。')
    }
    const index = Number(input.dataset.edit)
    const next = line(report.rows[index], input.value)
    prettyBytes += size(next) - size(rows[index])
    rows[index] = next
    render()
  }
  render()
}

function editor(data, selected, parent, focus) {
  const choices = data.targets.map((t) => [t.id, t.name + ' · ' + t.id])
  const input = (label, key, value = '') =>
    `<label class="field">${label}<input name="${key}" required maxlength="80" value="${h(value)}" ${parent && key === 'baseline_version' ? 'readonly' : ''}></label>`
  return `<form class="cap-stack" id="dbg-form">
    <section class="panel cap-stack">
      <div class="cap-header"><h2>1　系统与样本</h2>${parent ? button('新建对照', 'new') : button('填入合成示例', 'example')}</div>
      ${parent ? tip(`沿用 ${version(parent)} 的原版与预期。请填写新候选版本，只改每笔候选输出。`) : ''}
      <label class="field">目标系统<select name="target" aria-label="目标系统" required ${parent ? 'disabled' : ''}>${opts([['', '请选择已绑定的系统'], ...choices], selected)}</select></label>
      <div class="cap-form">${input('原版本', 'baseline_version', parent?.baseline_version)}${input('候选版本', 'candidate_version')}</div>
      ${caseEditor(parent, focus)}
      <div class="cap-file"><label class="field">读取本地文件<input type="file" name="upload" accept=".json,.csv"></label>
      ${field(
        '数据格式',
        'format',
        opts([
          ['json', 'JSON'],
          ['csv', 'CSV'],
        ]),
      )}</div>
      <label class="field">对照数据<textarea required spellcheck="false" name="records" class="cap-src" rows="6" placeholder="每行一笔业务，包含唯一编号、预期值、原输出和候选输出。支持自定义列名。"></textarea></label>
      <div class="cap-header"><small>仅用脱敏数据 · 最多 500 条 · 3 MiB</small>${button('识别字段', 'inspect')}</div>
    </section>
    <section class="panel cap-stack">
      <div class="cap-header"><h2>2　核对字段</h2><small data-total></small></div>
      <div data-mapping class="cap-form"></div><div data-reuse-mapping hidden></div>
      <small>按值和类型精确匹配。缺值单列，未选择的列不写入报告。切换系统会清空输入。</small>
      <div class="cap-header"><small data-kind></small>${button('运行对照', 'compare', true, 'disabled')}</div>
    </section>
  </form>`
}

function results(r, data) {
  const s = r.summary
  const saved = data.lessons.find((l) => l.run_id === r.id)
  const score = (count) => (s.paired ? `${count} / ${s.paired}` : '不可计算')
  const columns = [
    ['expected', fields.expected],
    ['baseline', fields.baseline],
    ...(r.vs_parent ? [['previous', '上轮输出']] : []),
    ['candidate', fields.candidate],
  ]
  const rows = r.rows
    .map(
      (row) => `<li data-verdict="${row.verdict}" data-change="${row.change || ''}">
    <div><b>${h(row.case_id)}</b>
      <span class="dbg-mark ${row.verdict}">${r.vs_parent ? '较原版' : ''}${verdicts[row.verdict]}</span>
      ${r.vs_parent ? `<span class="dbg-mark ${row.change}">${changes[row.change]}</span>` : ''}</div>
    ${columns.map(([key, label]) => `<span><small>${label}</small>${rawValue(row[key], literal(row, key))}</span>`).join('')}
  </li>`,
    )
    .join('')
  const delta = r.vs_parent
  let reason = `与原版相比，${s.paired} 条可比，修复 ${s.fixed} 条，退化 ${s.regressed} 条。`
  if (delta) {
    reason += delta.paired
      ? `与上轮共同可比 ${delta.paired} 条，修复 ${delta.fixed} 条，退化 ${delta.regressed} 条。`
      : '与上轮没有共同可比的样本，无法判定跨轮改善。'
    if (delta.gained) reason += `本轮新增可比 ${delta.gained} 条。`
  }
  const note = `<form class="panel cap-stack" id="dbg-note">
    <h2>沉淀经验</h2>
    <small>本租户的 FDE 能看到以下内容、来源系统和统计。逐笔明细仅本人可见。</small>
    <label class="field">经验名称<input required name="title" maxlength="80" placeholder="例如，确认结果后再回复完成"></label>
    <label class="field">判断依据<textarea required name="reason" aria-label="判断依据" maxlength="600" rows="${delta ? 4 : 2}" placeholder="哪些证据改变了你的判断？">${reason}</textarea></label>
    <label class="field">调整方法<textarea required name="action" maxlength="600" rows="2" placeholder="下次可以重复哪些步骤？"></textarea></label>
    <label class="field">不适用条件<textarea required name="boundary" maxlength="600" rows="2" placeholder="什么时候应停下来补证或换方法？"></textarea></label>
    <label class="cap-check"><input type="checkbox" name="share_mapping">同时分享四个字段名，供下次映射</label>
    <small>${Object.values(r.mapping).map(h).join(' · ')}</small>
    <div class="cap-header"><small>只分享脱敏方法，不会自动修改系统。</small>${button('保存为租户经验', 'save', true)}</div>
  </form>`
  return `<section class="panel cap-stack" data-report>
    <div class="dbg-report-head">
      <div><div class="row"><h2>${h(r.target_name)} · ${version(r)}</h2>${outcome(r.outcome, r.parent_id)}</div>
      <small>${h(r.target)} · ${h(time(r.created_at))} · ${source(r)}</small></div>
      <div class="row dbg-actions">${button('继续调试', 'follow', true)}${button('新建对照', 'new')}${r.parent_id ? button('查看上轮', 'read', false, `data-id="${h(r.parent_id)}"`) : ''}</div>
    </div>
    <div class="dbg-metrics" data-outcome="${h(r.outcome)}"><div>原版正确<b>${score(s.baseline_correct)}</b></div>
      <div>候选正确<b>${score(s.candidate_correct)}</b></div><div><b class="dbg-paired">可比较 ${s.paired} / ${s.total}</b><span>缺证 ${s.missing}</span></div></div>
    ${roundSummary(r)}
    ${delta && (delta.regressed || delta.lost) ? `<a class="btn" href="#delivery/work/${encodeURIComponent(r.id)}">查看退化与缺证待办</a>` : ''}
    <div class="dbg-toolbar">
    <div class="row dbg-filters" role="group" aria-label="按原版结果筛选">${allRows(true)}${r.vs_parent ? '<small>较原版</small>' : ''}${filters(r, 'verdict')}</div>
    ${lookup(s.total)}
    </div>
    <div class="dbg-cases cap-scroll${r.vs_parent ? ' dbg-rounds' : ''}" role="region" tabindex="0" aria-label="逐笔对照" data-list>
      <div class="dbg-columns" aria-hidden="true"><span>业务编号</span>${columns.map(([, label]) => `<span>${label}</span>`).join('')}</div>
      <ul>${rows}</ul>
    </div>
    <details><summary>对照依据与字段映射</summary><p>${h(r.protocol)} · 同一编号下各版与预期按值和类型严格匹配。缺证不进分母，修复和退化分别统计。</p>
    ${r.vs_parent ? '<p>报告结论和经验统计以原版为准。与上轮比较时只看两份报告都可判的样本。新增可比、失去可比和两轮缺证单列，不计入修复或退化。</p>' : ''}${Object.entries(
      r.mapping,
    )
      .map(([k, v]) => `<div>${fields[k]} ← ${h(v)}</div>`)
      .join('')}</details>
  </section>
  ${saved ? tip('经验已保存 · ' + h(saved.title)) : r.lesson_retired ? tip('本报告提炼的经验已停用，原始报告保留。') : s.missing ? tip('证据不全，暂不保存经验。候选输出缺失可继续调试，原版或预期缺失请补齐后新建对照。', true) : note}`
}

export async function debugWorkspace(ctx, body, params) {
  const { api, user, go, signal } = ctx
  const error = ctx.root.querySelector('[data-cap-errors]')
  const url = (values) => 'connections/debug?' + new URLSearchParams({ tenant: user.tenant, ...values })
  const data = await api(base)
  if (data.tenant !== user.tenant || data.protocol !== protocol)
    throw Error('工作区或调试协议已变化，请重新进入。')
  const target = (id) => data.targets.find((t) => t.id === id)
  const reset = (message) => {
    body.innerHTML = tip(h(message) + ' <a href="#connections/debug">重新选择</a>', true)
  }
  if (
    params.toString() &&
    (params.get('tenant') !== user.tenant || (params.has('target') && !target(params.get('target'))))
  ) {
    reset('原租户或目标已变化，未沿用旧设置。')
    return
  }
  if (!data.targets.length) {
    body.innerHTML = tip('暂无可调试系统。请联系管理员绑定目标。<a href="#workspace">查看系统配置</a>')
    return
  }
  const current = params.get('run'),
    follow = params.get('parent')
  const id = current || follow
  let report
  if (id) {
    if (!data.runs.some((r) => r.id === id)) {
      reset('找不到可回读的调试记录。')
      return
    }
    report = await api(base + '/runs/' + escapeId(id))
    if (report.id !== id || report.binding !== target(report.target)?.binding) {
      reset('记录与目标不一致。')
      return
    }
  }
  const lessonId = report?.lesson_id || (!id && params.get('lesson')) || ''
  const lesson = data.lessons.find((l) => l.id === lessonId)
  if (!current && lessonId && !lesson) {
    reset('原经验已停用或来源有变化。')
    return
  }
  const selected = report?.target || params.get('target') || ''
  const reference = lesson
    ? `<section class="panel cap-stack dbg-ref"><div class="cap-header"><h2>${current ? '已引用经验' : '参考经验'}</h2>${!current ? button('取消引用', 'new') : ''}</div>${method(lesson)}<small>只复用判断方法。数据和版本由本次调试独立提供。</small></section>`
    : lessonId
      ? tip('原经验已停用或不可用。', true)
      : ''
  body.innerHTML = `<div class="dbg-shortcuts">
    ${button('租户经验 · ' + data.lessons.length, 'jump', false, 'data-to="lessons"')}
    ${button('调试记录 · ' + data.runs.length, 'jump', false, 'data-to="history"')}
   </div>
   <div class="dbg-layout"><div class="cap-stack">${reference}${current ? results(report, data) : editor(data, selected, follow ? report : null, params.get('focus'))}
   <small>本地离线评测 · 不调用目标系统，不代表业务已完成或策略已发布。</small></div>${library(data, current, report)}</div>`
  if (report) wireLookup(body, report.rows)
  const form = body.querySelector('#dbg-form')
  const controls = form?.elements
  let origin = follow ? report.source : 'local'
  const post = (path, payload) => api(base + path, { method: 'POST', body: payload })
  const setMapping = (info) => {
    const reuse = body.querySelector('[data-reuse-mapping]')
    reuse.hidden = !info || !lesson?.mapping || !!follow
    if (!reuse.hidden) {
      const matches = Object.values(lesson.mapping).every((key) => info.columns.includes(key))
      reuse.innerHTML = matches
        ? button('采用经验中的字段映射', 'useMapping') +
          ' ' +
          Object.values(lesson.mapping).map(h).join(' · ')
        : tip('经验中的字段与本次数据不完全匹配，请手动核对。', true)
    }
    const mapping = body.querySelector('[data-mapping]')
    mapping.innerHTML = info
      ? Object.entries(fields)
          .map(([key, label]) =>
            field(
              label,
              key,
              opts([['', '请选择'], ...info.columns.map((c) => [c, c])], info.mapping[key]),
            ),
          )
          .join('')
      : ''
    body.querySelector('[data-total]').textContent = info ? info.total + ' 条' : '请先识别字段'
    body.querySelector('[data-kind]').textContent = origin === 'example' ? '合成演练' : '本地离线对照'
    body.querySelector('[data-cap="compare"]').disabled = !info
  }
  const requestMapping = async () => {
    setMapping(null)
    const info = await post('/inspect', { format: controls.format.value, content: controls.records.value })
    if (form.querySelector('[data-candidates]')) info.mapping = report.mapping
    setMapping(info)
  }
  function clearInput() {
    controls.upload.value = ''
    controls.records.value = ''
    controls.baseline_version.value = ''
    controls.candidate_version.value = ''
    controls.format.value = 'json'
    origin = 'local'
    setMapping(null)
  }
  if (form) {
    setMapping(null)
    controls.target.onchange = clearInput
    controls.records.oninput = controls.format.onchange = () => {
      form.querySelector('[data-candidates]')?.remove()
      controls.upload.value = ''
      setMapping(null)
    }
    if (follow) {
      connectEditors(form, report)
      setMapping({
        columns: Object.values(report.mapping),
        mapping: report.mapping,
        total: report.rows.length,
      })
    }
    controls.upload.onchange = () =>
      execute(async () => {
        const file = controls.upload.files[0]
        if (!file) return
        form.querySelector('[data-candidates]')?.remove()
        setMapping(null)
        controls.records.value = ''
        controls.records.value = await readLocal(file)
        controls.format.value = /\.csv$/i.test(file.name) ? 'csv' : 'json'
        if (!follow) origin = 'local'
        await requestMapping()
      })
  }

  const actions = {
    example() {
      if (!controls.target.value) {
        controls.target.reportValidity()
        return
      }
      origin = 'example'
      controls.upload.value = ''
      controls.records.value = JSON.stringify(example, null, 2)
      controls.format.value = 'json'
      controls.baseline_version.value = 'v1'
      controls.candidate_version.value = 'v2'
      setMapping({
        columns: Object.keys(example[0]),
        mapping: { case_id: '单号', expected: '标准', baseline: '原版', candidate: '新版' },
        total: example.length,
      })
    },
    inspect: requestMapping,
    useMapping() {
      for (const [key, name] of Object.entries(lesson.mapping)) controls[key].value = name
    },
    async compare() {
      if (!form.reportValidity()) return
      const binding = target(controls.target.value)
      const mapping = Object.fromEntries(Object.keys(fields).map((key) => [key, controls[key].value]))
      if (!binding || Object.values(mapping).some((x) => !x))
        throw Error('请核对目标系统，并为四项各选择一列。')
      const payload = {
        target: binding.id,
        binding: binding.binding,
        format: controls.format.value,
        baseline_version: controls.baseline_version.value,
        candidate_version: controls.candidate_version.value,
        records: controls.records.value,
        mapping,
        source: origin,
        lesson_id: lessonId,
        parent_id: follow || '',
      }
      const receipt = await post('/runs', payload)
      if (
        !receipt.id ||
        receipt.binding !== binding.binding ||
        receipt.target !== binding.id ||
        receipt.lesson_id !== lessonId
      )
        throw Error('结果待核对，请从调试记录回看。')
      go(url({ run: receipt.id }))
    },
    read: (b) => go(url({ run: b.dataset.id })),
    follow() {
      const filter = body.querySelector('[data-cap=filter][aria-pressed=true]')?.dataset
      const focus = filter?.key ? { focus: filter.by + '.' + filter.key } : {}
      go(url({ parent: current, ...focus }))
    },
    new: () => go('connections/debug'),
    reuse: (b) => go(url({ lesson: b.dataset.id })),
    async save(b) {
      const note = b.form
      if (!note.reportValidity()) return
      const saved = await post('/runs/' + escapeId(current) + '/lessons', {
        ...Object.fromEntries(new FormData(note)),
        share_mapping: note.elements.share_mapping.checked,
      })
      const verified = await api(base)
      if (
        saved.run_id !== current ||
        verified.tenant !== user.tenant ||
        !verified.lessons.some((l) => l.id === saved.id && l.run_id === current)
      )
        throw Error('保存结果待核对，请刷新后查看租户经验。')
      await debugWorkspace(ctx, body, params)
      body.querySelector('.cap-hint')?.scrollIntoView({ block: 'nearest' })
    },
    async retire(b) {
      if (!window.confirm('停用后本租户将不能再引用这条经验，已保存的调试报告仍保留。确认停用？')) return
      await post('/lessons/' + escapeId(b.dataset.id) + '/retire', {})
      await debugWorkspace(ctx, body, params)
    },
  }
  let busy = false
  async function execute(fn) {
    if (busy || signal?.aborted) return
    busy = true
    body.inert = true
    body.setAttribute('aria-busy', 'true')
    error.textContent = ''
    try {
      await fn()
    } catch (e) {
      if (signal?.aborted) return
      if ([401, 403].includes(e.status)) body.replaceChildren()
      error.textContent = e.message || '未能核对结果，请重试。'
      error.scrollIntoView({ block: 'nearest' })
    } finally {
      busy = false
      body.inert = false
      body.removeAttribute('aria-busy')
    }
  }
  body.onclick = (e) => {
    const b = e.target.closest('button[data-cap]')
    if (b?.dataset.cap === 'jump') {
      const shelf = body.querySelector(`[data-shelf="${b.dataset.to}"]`)
      shelf.focus({ preventScroll: true })
      shelf.scrollIntoView({ block: 'start' })
      return
    }
    if (b?.form && ['compare', 'save'].includes(b.dataset.cap) && !b.form.reportValidity()) return
    if (b?.dataset.cap === 'example' && !controls.target.reportValidity()) return
    if (b && !b.disabled && actions[b.dataset.cap]) execute(() => actions[b.dataset.cap](b))
  }
  body.onsubmit = (e) => {
    e.preventDefault()
    e.target.querySelector('button.primary')?.click()
  }
}
