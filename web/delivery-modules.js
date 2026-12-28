// A definition can only compose these renderers. Commands come from the current
// contract read, never the imported document or a previous preview.
import {
  e,
  grid,
  button,
  input,
  textarea,
  select,
  proofKinds,
  tag,
  head,
  href,
  enc,
  link,
  notice,
  download,
} from './delivery-ui.js'

import { isMetric, goals, bound } from './delivery-metrics.js'

const format = 'fdg.delivery/v1'
const encode = (definition) => JSON.stringify({ format, definition }, null, 2)
export const exportDsl = (c) =>
  download(encode(c.definition), 'FDG-' + c.id + '-v' + c.version + '.json', 'application/json')

function criteria(spec, task) {
  const rows = bound(task).map((id) => {
    if (id === 'voice' && spec.voice) return '语音合同 v' + spec.voice.version + ' · 全期指标及护栏'
    const c = goals(spec).find((x) => x.id === id)
    const role = isMetric(spec) ? (spec.north_star?.id === id ? '北极星' : '护栏') : id
    return c
      ? `${role} · ${c.metric} ${c.op === 'gte' ? '≥' : '≤'} ${c.threshold}%　可判 ≥ ${c.minimum} ${c.unit}　覆盖 ≥ ${c.coverage}%`
      : id + ' · 指标待核对'
  })
  return `<div class="dl-criteria">${rows.map((x) => `<div>${e(x)}</div>`).join('')}</div>`
}

function evidence(ctx, spec, task, sign) {
  const choices = Object.entries(proofKinds).filter(
    ([k]) =>
      k !== 'any' &&
      (k !== 'voice_job' || spec.voice) &&
      (ctx.user.mode === 'full' || !['voice_job', 'date', 'mapping', 'promotion'].includes(k)) &&
      (sign ? k === 'document' : task.evidence === 'any' || task.evidence === k),
  )
  return `${select('kind', '来源类型', choices, sign ? 'document' : task.evidence)}
    <div data-available hidden></div>
    ${input('reference', sign ? '客户签收凭据编号' : '凭据编号或来源 ID', '', 'text', 'required maxlength="500"')}
    ${sign ? grid(input('signer', '约定验收代表', spec.signatory, 'text', 'required readonly'), input('received', '实际签收日', ctx.index.today, 'date', 'required')) : ''}
    ${textarea('note', sign ? '核实方式和签收范围' : '交付说明')}
    <small>${sign ? '只登记已取得的外部签收凭据，由独立验收人复核。' : '内部来源会复查授权和版本。外部凭据请填写可复核编号，不要粘贴客户资料或密钥。'}</small>`
}

// Only predefined workbench routes can be reached from a workflow guide.
const stages = {
  scope: {
    title: '和业务方确认成功条件',
    steps: [
      '按业务请求去重，确认目标、统计周期和分母。',
      '列明要核对的外部结果、回传期限与负责人，保留双方认可的口径编号。',
    ],
    links: [
      ['guide', '流程指引'],
      ['workspace', '核对接入范围'],
    ],
  },
  data: {
    title: '对齐证据，再冻结样本',
    steps: [
      '用同一请求核对来源、主键、事件时间与可见时间。只读项目保留不可见项。',
      '选取高风险样本，邀请两名专家独立盲标。分歧交仲裁，负责人复核后冻结金标。已有适用金标可直接核对版本。',
    ],
    links: [
      ['modeling', '业务建模'],
      ['reviews', '选样与分发'],
      ['insights', '核对金标'],
    ],
  },
  baseline: {
    title: '定位第一处可证偏差',
    steps: [
      '锁定样本、金标版本和证据范围，逐个检查点比较预期与观测。',
      '记录首次失败与后续恢复，缺证单列。提交基线时保留失败记录，供下一步整改。',
    ],
    links: [
      ['samples', '查看样本'],
      ['rubrics', '判定规则'],
      ['cases', '问题跟进'],
    ],
  },
  improve: {
    title: '同批对照，逐笔检查修复和退化',
    steps: [
      '固定原版、预期和业务编号，一轮只改一处。核对双方共同可判量。',
      '筛选退化和缺证，补齐回执后用同一批请求复跑，再查较上轮是否反复。',
    ],
    links: [
      ['connections/debug', '通用调试'],
      ['optimization/flows', '隔离回放配置'],
      ['delivery/work', '复验待办'],
    ],
  },
  verify: {
    title: '独立复测并核对全期指标',
    steps: [
      '使用未参与调优的独立样本，按冻结规则检查成功率、覆盖率和保护指标。',
      '在指标区核对全期证据。开发集结果单列，缺少回执时先补证。涉及线上实验须独立审批并核对恢复回执。',
    ],
    links: [
      ['insights', '评测与分析'],
      ['experiments', '实验与审批'],
    ],
  },
  handover: {
    title: '核验原件，交接复验方法',
    steps: [
      '核对版本、未决问题、复验步骤和恢复路径，取得外部客户签收原件。',
      '登记本版签收编号、代表和日期，由指定验收人独立核实，再导出进度。',
    ],
    links: [['delivery/work', '复验待办']],
  },
}

function guide(stage, active) {
  const { title, steps, links } = stages[stage]
  return `<details class="dl-guide" ${active ? 'open' : ''}>
    <summary>${e(title)}</summary>
    <ol>${steps.map((item) => `<li>${e(item)}</li>`).join('')}</ol>
    ${active ? `<div class="dl-tools">${links.map(([route, label]) => link(route, label)).join('')}</div>` : ''}
    </details>`
}

const catalog = {
  guide: {
    name: '操作指引',
    summary: (_, __, block, active) => guide(block.stage, active),
    fields: (_, __, ___, block) => `<small>${e(stages[block.stage].title)}</small>`,
  },
  evaluation: {
    name: '金标评测',
    launch: '开始评测',
    fields: (_, __, ___, block) =>
      notice(
        `${block.sample} v${block.sample_revision} · 金标 v${block.gold_version} · ${block.mode === 'full' ? '对话与状态' : '仅输入输出'} · 全字段`,
      ),
  },
  comparison: {
    name: '版本对照',
    launch: '版本对照',
    fields: (_, __, task, block) =>
      notice(
        `${block.target} · ${block.source === 'example' ? '合成演练' : '自备数据'} · 须完整配对${block.require_no_regression || task.kind === 'review' ? '且无退化' : ''}`,
      ),
  },
  criteria: {
    name: '指标口径',
    fields: (_, spec, task) => criteria(spec, task),
    summary: (spec, task) => criteria(spec, task),
  },
  checklist: {
    name: '核对清单',
    fields: (_, __, ___, { items }) =>
      `<fieldset class="dl-proof-list"><legend>逐项核对</legend>${items
        .map(
          (item) =>
            `<label><input type="checkbox" data-confirm required value="${e(item)}"> ${e(item)}</label>`,
        )
        .join('')}</fieldset>`,
    summary: (_, task, { items }) => `<details ${task.state === 'submitted' ? 'open' : ''}>
      <summary>${task.claim ? '执行人已核对' : '核对清单'} · ${items.length} 项</summary>
      <ul>${(task.claim?.proof.checks || items).map((x) => `<li>${e(x)}</li>`).join('')}</ul></details>`,
  },
  evidence: {
    name: '交付凭据',
    fields: (ctx, spec, task) => evidence(ctx, spec, task, false),
    commands: { submit: '提交凭据', withdraw: '撤回凭据' },
  },
  signoff: {
    name: '客户签收',
    fields: (ctx, spec, task) => evidence(ctx, spec, task, true),
    commands: { submit: '登记客户签收', withdraw: '撤回凭据' },
  },
  approval: {
    name: '独立验收',
    commands: { accept: '验收通过', reject: '退回' },
  },
}

export function taskPage(c, task, allowed, role) {
  const active = allowed.includes('submit')
  const buttons = [],
    summary = []
  for (const block of task.modules) {
    const renderer = catalog[block.type]
    if (renderer.summary) summary.push(renderer.summary(c.definition, task, block, active))
    if (role === 'auditor') continue
    if (block.type === 'criteria' && task.kind === 'review' && c.state === 'active')
      summary.push(button('jumpToMeasures', '核对全期指标', 'ghost'))
    if (renderer.launch && active)
      buttons.push(href(`evaluate/${enc(c.id)}/${c.version}/${enc(task.id)}`, renderer.launch, 'primary'))
    for (const [action, label] of Object.entries(renderer.commands || {})) {
      if (!allowed.includes(action)) continue
      const text = action === 'accept' && task.kind === 'signoff' ? '核实签收' : label
      buttons.push(
        button(
          action + ':' + task.id,
          text,
          action === 'accept' || (action === 'submit' && !buttons.length) ? 'primary' : 'ghost',
        ),
      )
    }
  }
  return { summary: summary.join(''), buttons: buttons.join('') }
}

export const submissionFields = (ctx, spec, task) =>
  task.modules.map((block) => catalog[block.type].fields?.(ctx, spec, task, block) || '').join('')

export function moduleEditor(task) {
  const items = task.modules.find((m) => m.type === 'checklist')?.items || []
  return `<fieldset class="dl-stack"><legend>任务页面</legend>
    <label><input type="checkbox" data-criteria ${task.modules.some((m) => m.type === 'criteria') ? 'checked' : ''}> 展示关联指标与门槛</label>
    <label class="field">提交前核对清单（可选，每行一项，最多 12 项）<textarea rows="2" data-list>${e(items.join('\n'))}</textarea></label>
    <small>${task.modules
      .filter((m) => !['criteria', 'checklist'].includes(m.type))
      .map((m) => catalog[m.type].name)
      .join(' → ')} · 可在「编辑 DSL」中调整</small></fieldset>`
}

export function readModules(node, task) {
  const items = node
    .querySelector('[data-list]')
    .value.split('\n')
    .map((x) => x.trim())
    .filter(Boolean)
  const criteria = node.querySelector('[data-criteria]').checked
  // Preserve the declared order of all blocks, including ones edited only as JSON.
  const before = task.modules
    .slice(0, -2)
    .filter((m) => (m.type === 'criteria' ? criteria : m.type === 'checklist' ? items.length : true))
    .map((m) => (m.type === 'checklist' ? { type: 'checklist', items } : m))
  if (criteria && !before.some((m) => m.type === 'criteria')) before.unshift({ type: 'criteria' })
  if (items.length && !before.some((m) => m.type === 'checklist')) before.push({ type: 'checklist', items })
  return [...before, ...task.modules.slice(-2)]
}

function preview(ctx, target, spec, source) {
  const tasks = spec.tasks
  target.innerHTML = `<div class="dl-between"><b>${e(spec.title)}</b>${tag(tasks.length + ' 项任务 · 100%', 'ok')}</div>
    ${select(
      'previewTask',
      '预览任务',
      tasks.map((t) => [t.id, t.id + ' · ' + t.name + ' · ' + t.weight + '%']),
      tasks[0].id,
    )}
    <div data-surface class="dl-stack"></div>`
  const picker = target.querySelector('select')
  const show = () => {
    const task = tasks[picker.selectedIndex]
    // Task IDs are short ASCII codes validated by the delivery schema. Keep the
    // editable text untouched, including its whitespace and cursor position.
    const lines = source.value.split('\n')
    const key = new RegExp('"id"\\s*:\\s*"' + task.id + '"')
    const start = lines.findIndex((line) => /"tasks"\s*:/.test(line))
    const line = lines.findIndex((text, i) => i >= start && key.test(text))
    if (line >= 0) {
      const style = getComputedStyle(source)
      source.scrollTop =
        Math.max(0, line - 1) * parseFloat(style.lineHeight) + parseFloat(style.paddingTop) - 4
    }
    target.querySelector('[data-surface]').innerHTML = `<div><b>${e(task.deliverable)}</b>
      <small>${task.depends.length ? '前置 ' + e(task.depends.join('、')) : '无前置'}　·　${e(task.due)} 截止</small></div>
      <div class="dl-tools">${task.modules.map((m) => tag(catalog[m.type].name)).join('<span aria-hidden="true">→</span>')}</div>
      <fieldset disabled class="dl-stack"><legend>${e(ctx.person(task.owner))} 提交 · 预览</legend>
        ${submissionFields(ctx, spec, task)}
      </fieldset>
      <small>提交后由 ${e(ctx.person(task.reviewer))} 独立验收，可通过或退回。</small>`
  }
  picker.onchange = show
  show()
}

export function editDsl(ctx, spec, original, back) {
  const { main, root, actions, signal } = ctx
  main(`<section class="panel dl-stack" data-dsl>
    ${head('交付 DSL', 'fdg.delivery/v1　·　校验不会写入数据，应用后仍需保存草稿。', button('cancelDsl', '取消编辑', 'ghost') + button('previewDsl', '校验并预览') + button('applyDsl', '应用到表单', 'primary'))}
    <div class="dl-dsl-columns">
      <div class="dl-stack">
        <div class="dl-between"><label for="dl-source"><b>契约定义</b> · <span role="status" data-result></span></label>
        <div class="dl-tools">${original ? '' : button('exampleDsl', '填入示例')}${button('fileDsl', '导入 JSON')}</div></div>
        <input type="file" accept=".json,application/json" hidden data-file>
        <textarea id="dl-source" spellcheck="false" autocomplete="off" autocapitalize="off"></textarea>
        <small>只填写业务定义，勿粘贴账号密码、客户原文或令牌。示例请在独立演练库使用。</small>
      </div>
      <div class="dl-stack dl-dsl-preview" data-preview></div>
    </div>
  </section>`)
  const source = root.querySelector('#dl-source'),
    target = root.querySelector('[data-preview]')
  const apply = root.querySelector('[data-dl=applyDsl]'),
    file = root.querySelector('[data-file]')
  const status = root.querySelector('[data-result]')
  let current,
    sequence = 0
  function reset() {
    sequence++
    current = null
    apply.disabled = true
    status.textContent = '尚未校验'
    target.innerHTML = `<h3>任务页面预览</h3><p class="muted">校验后可切换任务，核对指标、清单和凭据字段。</p>
      ${notice('定义 north_star 和 guards。省略 tasks 时，系统按观察期生成五项任务，最后一项为独立复测。')}`
  }
  source.value = encode(spec)
  source.oninput = reset
  reset()
  source.focus()
  actions.cancelDsl = () => back()
  actions.fileDsl = () => file.click()
  file.onchange = () => {
    const [picked] = file.files
    file.value = ''
    if (!picked) return
    ctx.safe(async () => {
      const ticket = sequence
      const value = await picked.text()
      if (signal.aborted || ticket !== sequence) return
      source.value = value
      source.scrollTop = 0
      reset()
    })
  }
  actions.exampleDsl = async () => {
    const ticket = sequence
    const doc = await ctx.get('/example')
    if (signal.aborted || ticket !== sequence) return
    source.value = JSON.stringify(doc, null, 2)
    source.scrollTop = 0
    reset()
  }
  actions.previewDsl = async () => {
    reset()
    const ticket = sequence
    let body
    try {
      body = JSON.parse(source.value)
    } catch {
      throw Error('JSON 格式有误，请核对双引号、逗号和括号。')
    }
    if (body?.format !== format) throw Error('仅支持格式 ' + format + '。')
    const doc = await ctx.api('/api/delivery/preview', { method: 'POST', body })
    if (signal.aborted || ticket !== sequence) return
    if (
      original &&
      ['customer', 'number', 'project'].some((k) => doc.definition[k] !== original.definition[k])
    )
      throw Error('标识、所属项目和契约类型已绑定，请在原定义上修改。')
    preview(ctx, target, doc.definition, source)
    current = doc.definition
    status.textContent = '校验通过 · 尚未保存'
    apply.disabled = false
  }
  actions.applyDsl = () => {
    if (current) back(current)
  }
}
