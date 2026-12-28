// Shared by the native and Next workbenches. Only route-scoped API calls own data.
export const enc = encodeURIComponent
export const e = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  )
export const href = (route, text, style = '') =>
  `<a href="#delivery${e(route ? '/' + route : '')}" class="${style ? 'btn ' + style : ''}">${e(text)}</a>`
export const link = (url, text) => `<a href="#${e(url)}">${e(text)} <span aria-hidden="true">↗</span></a>`
export const button = (action, label, style = '') =>
  `<button type="button" class="${style}" data-dl="${e(action)}">${e(label)}</button>`
export const tag = (label, kind = '') => `<span class="dl-tag ${kind}">${e(label)}</span>`
export const notice = (text, kind = '') => `<p class="dl-notice ${kind}" role="status">${e(text)}</p>`
export const head = (title, description, buttons = '') =>
  `<div class="dl-between"><div><h2>${e(title)}</h2><p class="muted">${e(description)}</p></div><div class="dl-tools">${buttons}</div></div>`
export const when = (value) => (value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—')
export const input = (name, label, value = '', type = 'text', attrs = 'required maxlength="128"') =>
  `<label class="field">${e(label)}<input name="${e(name)}" type="${type}" value="${e(value)}" ${attrs}></label>`
export const number = (name, label, value, min = 0, max = 1e9, step = 1) =>
  input(name, label, value, 'number', `required min="${min}" max="${max}" step="${step}"`)
export const textarea = (name, label, value = '', attrs = 'required maxlength="500" rows="3"') =>
  `<label class="field">${e(label)}<textarea name="${e(name)}" ${attrs}>${e(value)}</textarea></label>`
export const options = (items, selected) =>
  items
    .map(
      ([value, title]) =>
        `<option value="${e(value)}" ${String(value) === String(selected) ? 'selected' : ''}>${e(title)}</option>`,
    )
    .join('')
export const select = (name, label, items, value, attrs = 'required') =>
  `<label class="field">${e(label)}<select name="${e(name)}" ${attrs}>${options(items, value)}</select></label>`
export const grid = (...entries) => `<div class="dl-fields">${entries.join('')}</div>`
export const note = () => textarea('note', '核对意见或原因')
export const eventLabels = {
  create: '新建草稿',
  edit: '更新草稿',
  activate: '启用并冻结',
  archive: '归档',
  revise: '发起修订',
  discard: '废弃草稿',
  measure: '登记统计',
  assess: '核算业务回执',
  retract: '撤回统计',
  submit: '提交凭据',
  accept: '独立验收',
  reject: '退回',
  withdraw: '撤回',
  refresh: '重新核实',
  invalidate: '依据失效',
  reported: '发现问题',
  reopen: '复开',
  due: '到期复查',
  cancel: '撤回申请',
  retest: '复验回读',
  rerun: '发起复验',
  dismiss: '驳回',
  observe: '继续观察',
  resolve: '确认解决',
  successor: '生成后继快照',
  request: '申请独立核准',
  deny: '驳回请求',
  assign: '转派',
  watch: '补样后复验',
  failed: '执行失败',
  case_result: '原单回执',
  adopt: '采纳',
  defer: '搁置',
  receipt: '录入外部回执',
  verify: '独立复算',
  rollback: '回退回执',
  confirm_rollback: '核实回退',
  confirm: '确认口径',
  structure: '结构变化',
  incomplete: '未覆盖原指标',
}
// Keep the detail screen and its downloaded history on the same source identifiers.
export function eventReferences(detail) {
  return [
    detail.claim?.proof?.reference || detail.reference || detail.measure?.reference,
    detail.measures && Object.values(detail.measures)[0]?.reference,
  ].filter(Boolean)
}

export function eventRecheck(detail) {
  const tasks = detail.expired || detail.invalidated
  return tasks?.length ? '需复验 ' + tasks.join('、') : ''
}

export function timeline(events = [], name = (x) => x) {
  return `<ol class="dl-timeline">${events
    .map((row) => {
      const d = row.detail
      const notes = [
        d.task,
        d.clause,
        d.version,
        ...eventReferences(d),
        d.verdict && status[d.verdict],
        d.note || d.reason,
        d.claim?.proof?.note,
        d.successor,
        eventRecheck(d),
      ].filter(Boolean)
      return `<li><div class="dl-between"><b>${e(eventLabels[row.action] || row.action)} · ${e(name(row.actor))}</b><small>${when(row.at)}</small></div>${notes.length ? `<p>${notes.map(e).join(' · ')}</p>` : ''}</li>`
    })
    .join('')}</ol>`
}
export const day = (date, n) => {
  const d = new Date(date + 'T00:00:00Z')
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}
export const path = (c) => `contract/${enc(c.id)}/${c.version}`
export const keys = (c) => ({ id: c.id, version: c.version, revision: c.revision })
export const meter = (percent, tone = '') =>
  `<div class="dl-meter ${tone}" role="meter" aria-label="进度" aria-valuenow="${Number(percent)}" aria-valuemin="0" aria-valuemax="100"><i style="width:${Math.max(0, Math.min(100, Number(percent)))}%"></i></div>`
export const metrics = (items) =>
  `<div class="dl-stats">${items.map(([label, value, description, percent, color]) => `<div><span>${e(label)}</span><strong>${e(value)}</strong>${percent != null ? meter(percent, color) : ''}<small>${e(description)}</small></div>`).join('')}</div>`
export const format = (n) =>
  n == null ? '—' : Number(n.toFixed(3)).toLocaleString('zh-CN', { maximumFractionDigits: 3 })
export const status = {
  active: '执行中',
  draft: '草稿',
  archived: '历史版本',
  discarded: '已废弃',
  signed: '签收已核验',
  demo: '演练已完成',
  awaiting_signoff: '待客户签收',
  awaiting_review: '待独立复测',
  recheck: '待重新核实',
  ready: '可提交',
  submitted: '待验收',
  accepted: '已验收',
  returned: '已退回',
  blocked: '前置未满足',
  fail: '未达标',
  pass: '达标',
  unknown: '待核实',
  collecting: '收集中',
  pending: '待审批',
  open: '待办理',
  watch: '待补样',
  running: '复验中',
  verify: '待复核',
  resolved: '已解决',
  dismissed: '已驳回',
  linked: '已交接',
  authorization: '待核准',
  observing: '观察中',
  handoff: '待交接',
  rejected: '已驳回',
  failed: '未通过',
  withdrawn: '已撤回',
  trial: '仅采纳为演练方案',
  deferred: '已搁置',
  adopted: '采纳 · 待外部回执',
  insufficient: '样本不足',
  confirmed: '已核实外部回执',
  regressed: '退化或未改善',
  rollback_reported: '回退待核实',
  rolled_back: '已核实回退',
  verified: '已验证',
  stale: '依赖变化',
}
export const badge = (state) =>
  tag(
    status[state] || state,
    ['accepted', 'verified', 'pass', 'signed', 'confirmed', 'resolved'].includes(state)
      ? 'ok'
      : [
            'unknown',
            'submitted',
            'verify',
            'authorization',
            'recheck',
            'pending',
            'awaiting_signoff',
            'adopted',
            'rollback_reported',
          ].includes(state)
        ? 'warn'
        : ['fail', 'regressed', 'failed', 'returned', 'stale'].includes(state)
          ? 'bad'
          : '',
  )
export const proofKinds = {
  any: '不限来源',
  document: '文档或外部凭据',
  case: '问题单',
  evaluation: '正式评测',
  work: '已解决的复验待办',
  debug: '通用调试报告',
  mapping: '业务口径',
  voice_job: '语音评测运行',
  date: '日期独立验收',
  promotion: '已核实外部回执',
}
export function download(content, name, type = 'text/markdown') {
  const url = URL.createObjectURL(new Blob([content], { type: type + ';charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 3000)
}
