// A missing acknowledgement is never a reason to submit a second write.
// Both renderers keep one immutable request until its outcome is known.
export const progressLabels = {
  write: '记录并继续',
  lookup: '核对提交结果',
  retry: '按原内容重试',
  changed: '刷新记录',
}

// The link can expire after a write but before its read-back. Preserve only
// a receipt returned to this form, and never infer live progress from it.
export function unavailableFeedback(attempt) {
  if (!attempt || attempt.rejected)
    return '链接已失效，本次内容未登记。请保留填写的内容，从原服务渠道获取新链接。'
  if (typeof attempt.expected === 'string' && /^fb_[A-Za-z0-9_-]{20}$/.test(attempt.expected))
    return (
      '已收到反馈回执 ' +
      attempt.expected +
      '。链接已失效，无法核对最新进度。请保留回执，向原服务渠道查询，勿重复提交。'
    )
  return '链接已失效，登记结果尚未确认。请保留填写的内容，先向原服务渠道核实，勿重复提交。'
}

export async function recordProgress(api, caseId, body, stage) {
  const path = '/api/cases/' + encodeURIComponent(caseId)
  const matches = (r) => r?.operation_id === body.operation_id && r.version === body.version + 1
  const unknown = {
    stage: 'lookup',
    message: '暂时无法核实本次提交。请先核对提交结果，避免重复记录。',
  }
  const done = {
    stage: 'done',
    message: '本次记录已核实，当前进度以最新版本为准。',
  }
  if (stage !== 'lookup') {
    try {
      const reply = await api(path, { method: 'POST', body })
      if (matches(reply)) return done
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) throw error
    }
  }
  let receipt
  try {
    receipt = await api(path + '/receipt', { method: 'POST', body })
  } catch {
    return unknown
  }
  if (receipt?.recorded === true && matches(receipt) && receipt.current_version >= receipt.version)
    return done
  if (receipt?.recorded !== false || !Number.isSafeInteger(receipt.current_version)) return unknown
  if (receipt.current_version !== body.version) {
    return {
      stage: 'changed',
      message: '问题单已变化，未查到本次操作的回执。请刷新记录核对最新进度。',
    }
  }
  return {
    stage: 'retry',
    message: '尚未查到本次操作，问题单版本未变。可按原内容重试。',
  }
}

// A visitor can close a page between the write and its acknowledgement.
// Persist only an opaque link fingerprint and random operation, never the
// bearer URL, feedback, choice of follow-up, or receipt. A tab keeps its own
// operation. After a tab closes never guess between competing submissions.
const feedbackPrefix = 'fdg:feedback:1:'
const day = 24 * 60 * 60 * 1000

async function feedbackScope(path) {
  if (!globalThis.crypto?.subtle) return ''
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(path))
  return (
    feedbackPrefix +
    Array.from(new Uint8Array(bytes), (n) => n.toString(16).padStart(2, '0')).join('') +
    ':'
  )
}

function attempts(store, scope) {
  const ids = []
  for (const key of Object.keys(store)) {
    if (!key.startsWith(feedbackPrefix)) continue
    const end = Number(store.getItem(key))
    if (!(end > Date.now() && end <= Date.now() + day)) {
      store.removeItem(key)
      continue
    }
    const id = key.slice(scope.length)
    if (key.startsWith(scope) && /^[a-f0-9-]{36}$/.test(id)) ids.push(id)
  }
  return ids
}

export function rememberFeedback(scope, operation) {
  if (!scope) return
  const end = String(Date.now() + day)
  try {
    for (const id of attempts(sessionStorage, scope)) sessionStorage.removeItem(scope + id)
    sessionStorage.setItem(scope + operation, end)
  } catch {
    /* Storage can be disabled on a shared device. */
  }
  try {
    localStorage.setItem(scope + operation, end)
  } catch {
    /* The live form can still reconcile in memory. */
  }
}

export function feedbackReader(api) {
  return async (path, options = {}) => {
    const scope = await feedbackScope(path)
    let tab = [],
      browser = []
    if (scope) {
      try {
        tab = attempts(sessionStorage, scope)
      } catch {
        /* private mode */
      }
      try {
        browser = attempts(localStorage, scope)
      } catch {
        /* private mode */
      }
    }
    const ids = tab.length ? tab : browser
    const operation = ids.length === 1 ? ids[0] : null
    let data
    try {
      data = await api(
        path,
        operation ? { ...options, headers: { 'X-FDG-Feedback-Operation': operation } } : options,
      )
    } catch (error) {
      if (error.status !== 404) throw error
      // An expired link cannot distinguish a lost receipt from an unsent form.
      // Do not reveal whether a previous visitor used this link on this device.
      return {
        unavailable: true,
        notice: '此链接无法查询登记结果。若曾提交，请先向原服务渠道核实，勿重复提交。若尚未填写，请从原服务渠道获取新链接。',
      }
    }
    const receipt = data.receipt
    if (
      (receipt && (!receipt.receipt || typeof receipt.followup !== 'boolean')) ||
      (operation && !receipt && data.submission !== 'missing')
    ) {
      throw Error('暂时无法核对上次提交，请重试查询，勿重复提交。')
    }
    let notice = ''
    if (receipt && !(operation && data.submission === 'matched')) {
      notice =
        operation && data.submission === 'other'
          ? '此链接已有一份反馈，本次内容未登记。请从原服务渠道获取新链接。'
          : '此回执仅对应链接中已登记的一份反馈。无法确认是否为你上次填写的内容，请向原服务渠道核实。'
    } else if (!receipt && ids.length) {
      notice = '尚未查到上次提交的记录。关闭页面后未保存草稿，请先向原服务渠道核实，再重新填写。'
    }
    return { ...data, scope, notice }
  }
}

// Acknowledgement is immutable, but the associated case can reopen while the
// customer is away. A refresh may only update the same receipt, never resubmit.
export function watchFeedbackProgress(api, path, receipt, update) {
  const failure = { error: '暂时无法核实最新进度，请稍后刷新或向原服务渠道查询，勿重复提交。' }
  let active
  function cancel() {
    active?.abort()
    active = undefined
  }
  async function refresh() {
    cancel()
    const request = new AbortController()
    active = request
    update({ loading: true })
    const timeout = setTimeout(() => {
      if (active !== request) return
      cancel()
      update(failure)
    }, 15000)
    try {
      const result = await api(path, { signal: request.signal })
      if (request !== active) return
      if (
        result?.receipt?.receipt !== receipt ||
        result.receipt.followup !== true ||
        typeof result.progress !== 'string' ||
        !result.progress.trim()
      )
        throw Error('反馈进度与原回执不符')
      update({ progress: result.progress })
    } catch (error) {
      if (request !== active) return
      if (error.status === 404) {
        dispose()
        update({ expired: true })
      } else {
        update(failure)
      }
    } finally {
      clearTimeout(timeout)
      if (active === request) active = undefined
    }
  }

  function resume() {
    if (document.hidden) {
      cancel()
      update({ loading: true })
    } else void refresh()
  }
  function dispose() {
    cancel()
    document.removeEventListener('visibilitychange', resume)
  }
  document.addEventListener('visibilitychange', resume)
  if (document.hidden) resume()
  return { refresh, dispose }
}

// Both clients keep an exact report lookup or a directional batch in the hash.
// A case link is resolved by the server, never inferred from a URL parameter.
export function reportLocation(mode = '', report = '', before = '', after = '') {
  const params = new URLSearchParams()
  if (mode) params.set('mode', mode)
  if (report) params.set('report_id', report)
  if (before) params.set('before', before)
  if (after) params.set('after', after)
  return params.size ? 'insights/?' + params : 'insights'
}

export function reportView(hash) {
  const params = new URLSearchParams(hash.split('?')[1] || '')
  for (const name of Array.from(params.keys())) {
    if (!['mode', 'report_id', 'before', 'after'].includes(name)) params.delete(name)
  }
  return {
    mode: params.get('mode') || '',
    report: params.get('report_id') || '',
    path: '/api/insights' + (params.size ? '?' + params : ''),
    rules: '#rubrics/?from=insights' + (params.size ? '&' + params : ''),
    returnTo: '#insights' + (params.size ? '/?' + params : ''),
  }
}

// The rule catalogue is read-only for FDEs. Reconstruct a local return path
// from the allowed filters, never from a supplied URL or a client-side case ID.
export function reportReturn(hash) {
  const source = new URLSearchParams(hash.split('?')[1] || '')
  return source.get('from') === 'insights' ? reportView(hash).returnTo : ''
}

export function matchesReportQuery(data, mode, report) {
  if (!Array.isArray(data?.runs)) return false
  if (mode && data.runs.some(row => row?.report?.mode !== mode)) return false
  if (!report) return !data.case_id
  if (!data.runs.length) return data.total === 0 && !data.case_id
  return data.total === 1 && data.runs.length === 1 && data.runs[0]?.id === report
}

export const ruleGuidance =
  '未单独配置的字段按精确匹配 v0 判定。记录完整时，已有明确不符的字段就判为失败，即使其他字段缺失。没有反例但证据不足时记为未知。'

// A retry must use the same operation and exact original draft. Across tabs we
// keep only a random operation scoped to the authenticated actor and source.
export function manualCaseFlow(api, user, sampleId) {
  let key = '', operation = '', draft = null
  let reentered = false
  const unfinished = new Set()
  const receipts = new Map()
  const edit = (message = '') => ({ stage: 'write', id: '', message })
  const resolve = (message) => ({ stage: 'resolve', id: '', message })
  const reference = () => '登记号 ' + operation.slice(0, 8) + '。'
  const uncertain = () => ({
    stage: 'lookup', id: '',
    message: reference() + '暂时无法核实建单结果，请先核对建单回执，勿重复登记。',
  })
  // A second form may already contain an independent draft when the first
  // tab loses its reply. Discover prior operations only on entry, never submit
  // the current draft under an operation discovered in a neighbouring tab.
  function pending() {
    if (!key) return []
    try {
      const own = sessionStorage.getItem(key)
      if (own && /^[a-f0-9-]{36}$/.test(own)) return [own]
    } catch { /* Same-tab recovery may be disabled. */ }
    try {
      return Object.keys(localStorage)
        .filter((name) => name.startsWith(key))
        .map((name) => name.slice(key.length))
        .filter((id) => /^[a-f0-9-]{36}$/.test(id))
    } catch { return [] }
  }
  function remember() {
    if (!key) return
    try { sessionStorage.setItem(key, operation) } catch { /* private mode */ }
    try { localStorage.setItem(key + operation, '1') } catch { /* private mode */ }
  }
  function forget(id) {
    if (!key || !id) return
    try {
      if (sessionStorage.getItem(key) === id) sessionStorage.removeItem(key)
    } catch { /* private mode */ }
    try { localStorage.removeItem(key + id) } catch { /* private mode */ }
  }
  function clear() {
    forget(operation)
    operation = ''
    draft = null
    reentered = false
  }
  function matches(row, expected = operation) {
    return row?.operation_id === expected && row.sample_id === sampleId
  }
  function completed(row, expected = operation) {
    return matches(row, expected) && typeof row.id === 'string' && /^BC_[A-Za-z0-9_-]+$/.test(row.id)
      && Number.isSafeInteger(row.sample_revision) && row.sample_revision > 0
  }
  const done = (row) => ({ stage: 'done', id: row.id, message: '已核对原问题单，请以单内记录为准。' })
  function readReceipt(id) {
    const body = { sample_id: sampleId, operation_id: id }
    if (reentered && draft && id === operation) {
      const { title, reason, sample_revision } = draft
      body.draft = { sample_id: sampleId, title, reason, sample_revision }
    }
    return api('/api/cases/creation-receipt', {
      method: 'POST', body,
    })
  }
  async function lookup(rejected = '') {
    let row
    try { row = await readReceipt(operation) } catch { return uncertain() }
    if (completed(row)) {
      if (!reentered || !draft || row.draft_matches === true) return done(row)
      if (row.draft_matches !== false) return uncertain()
      receipts.set(row.id, operation)
      clear()
      return resolve('原登记已生成问题单，内容与本次填写不同。当前填写的内容尚未登记。请查看原单，确有另一项诉求时再另建。')
    }
    if (!matches(row) || row.id !== null) return uncertain()
    if (rejected) {
      clear()
      return edit(rejected)
    }
    if (!draft) {
      unfinished.add(operation)
      return resolve('尚未查到原登记的回执。请按登记号继续并重新填写原内容，或另建新诉求。')
    }
    return { stage: 'retry', id: '', message: reference() + '未查到本次建单回执。可按原内容重试。' }
  }
  async function resume() {
    if (user && globalThis.crypto?.subtle) {
      const scope = JSON.stringify([user.tenant, user.id, sampleId])
      const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(scope))
      key = 'fdg.case.' + Array.from(new Uint8Array(bytes), (n) => n.toString(16).padStart(2, '0')).join('') + ':'
    }
    const ids = pending()
    receipts.clear()
    unfinished.clear()
    if (ids.length > 1) {
      // A read must never bind another tab's operation to this form.
      for (const id of ids) {
        try {
          const row = await readReceipt(id)
          if (completed(row, id)) receipts.set(row.id, id)
          else if (matches(row, id) && row.id === null) unfinished.add(id)
        } catch { /* Preserve this pending ID for the next visit. */ }
      }
      const missing = ids.length - receipts.size - unfinished.size
      return resolve('有多笔建单结果待核对。' +
        (missing ? missing + ' 笔未核实，请重新进入此页核对。' : '') +
        (unfinished.size ? '尚未查到回执的登记，请按原登记号继续。' : '') +
        '请逐笔查看，只有新诉求才需另建问题单。')
    }
    if (!ids.length) return edit()
    operation = ids[0]
    remember()
    return lookup()
  }
  function begin(id) {
    if (id && !unfinished.has(id)) return resolve('请重新核对登记号。')
    operation = id
    reentered = Boolean(id)
    if (id) {
      unfinished.delete(id)
      remember()
      return edit(reference() + '请重新填写原内容。提交时会沿用该登记号。')
    }
    return edit('本次将创建独立问题单，原登记仍可按原号核对。')
  }
  async function submit(stage, fields) {
    if (stage === 'lookup') return lookup()
    if (!draft) {
      operation ||= crypto.randomUUID()
      draft = { ...fields, sample_id: sampleId, operation_id: operation }
      remember()
    }
    try {
      const row = await api('/api/cases', { method: 'POST', body: draft })
      if (completed(row) && row.sample_revision === draft.sample_revision) return done(row)
    } catch (error) {
      if (error.status === 409) return lookup(error.message)
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        clear()
        return edit(error.message)
      }
    }
    return lookup()
  }
  function choose(caseId) {
    if (draft || !receipts.has(caseId)) return false
    forget(receipts.get(caseId))
    receipts.delete(caseId)
    return true
  }
  function options() {
    const ids = Array.from(unfinished)
    return ids.map(id => {
      const code = id.slice(0, 8)
      return { id, code: ids.some(other => other !== id && other.startsWith(code)) ? id : code }
    })
  }
  return { resume, submit, clear, choices: () => Array.from(receipts.keys()), choose, options, begin }
}
