// This editor only operates on a validated, in-memory directory preview.
const types = [
  ['智能客服', '客服', '客服系统', '客服中心'],
  ['智能质检', '质检', '质检系统', '质检中心'],
  ['工单管理', '工单', '工单中心', '工单系统'],
  ['订单管理', '订单', '订单系统'],
  ['仓储配送', '仓储', '配送', '物流'],
]
const hint = '可以说“把客服改名为售后中心”“把客服的类型改为工单管理”或“取消客服和质检的关联”。'
const clean = text => text.trim().replace(/^[“「『"]([^”」』"]+)[”」』"]$/u, '$1').trim()
const identity = app => [app.instance_id, app.domain, app.id]
const endpoint = (link, side, app) => link[side] === app.id &&
  link[side + '_domain'] === app.domain && link[side + '_instance'] === app.instance_id
const isDuplicateName = (other, app, name) => other !== app &&
  other.instance_id === app.instance_id && other.name.toLowerCase() === name.toLowerCase()
const describe = app => app.instance_name + ' · ' + app.name + ' · ' + app.domain

/**
 * Preview-only edits. A clarification belongs to the same directory, message and scope.
 * @template T
 * @param {T} report
 * @param {string} scope
 * @param {string} message
 * @param {string} [choice]
 * @param {T} [scan] Original directory for this draft, before any renames.
 * @returns {{ok: boolean, report: T, message: string, choices: {key: string, label: string}[]}}
 */
export function adjustDraft(report, scope, message, choice = '', scan = report) {
  const fail = (message, choices = []) => ({ ok: false, report, message, choices })
  const success = (patch, message) => ({ ok: true, report: { ...report, ...patch }, message, choices: [] })
  if (typeof message !== 'string' || message.length > 160 || !Array.isArray(report?.systems) ||
      !Array.isArray(report.candidates)) return fail(hint)
  const text = message.trim().replace(/[。！!]+$/u, '').replace(/^(?:请)?(?:帮我)?(?:把|将)?/u, '').trim()
  if (/绑定|发布|上线|审批|授权|删除系统|新增|添加|字段|自动执行|[,，。；;！!?？\n]/u.test(text))
    return fail('仅能修改当前草稿，不会绑定或发布系统。' + hint)
  const unlink = /^取消\s*(.+?)\s*(?:和|与|跟)\s*(.+?)\s*的?\s*(?:候选)?(?:关联|关系)$/u.exec(text.replace(/^移除|^解除|^删除/u, '取消'))
  const category = /^(.+?)\s*的?\s*(?:业务|系统)?类型\s*(?:改为|改成|调整为|设为|设置为|更改为|修改为)\s*(.+)$/u.exec(text)
  const rename = /^(.+?)\s*(?:的?(?:名称|名字)\s*)?(?:重命名为|改名为|更名为|改叫|改为|改成|换成)\s*(.+)$/u.exec(text)
  const edit = unlink || category || rename
  if (!edit) return fail(hint)

  if (!Array.isArray(scan?.systems) || !Array.isArray(scan.candidates) || scan.tenant !== report.tenant ||
      scan.platform !== report.platform || scan.model_version !== report.model_version)
    return fail('目录或选择范围已变化，请重新扫描后核对。')
  const originals = new Map(scan.systems.map(app => [keyOf(app), app]))
  if (originals.size !== scan.systems.length || originals.size !== report.systems.length ||
      new Set(report.systems.map(keyOf)).size !== originals.size ||
      report.systems.some(app => {
        const original = originals.get(keyOf(app))
        return !original || original.instance_name !== app.instance_name
      }))
    return fail('目录或选择范围已变化，请重新扫描后核对。')
  const visible = report.systems.filter(app => !scope || app.instance_id === scope)
  function matches(input) {
    let name = clean(input)
    const area = /^(北区|南区)\s*的?\s*/u.exec(name)
    if (area) name = clean(name.slice(area[0].length))
    const pool = visible.filter(app => !area || app.instance_name === area[1])
    const aliases = types.find(group => group.includes(name)) || []
    const matchesName = apps => {
      const exact = apps.filter(app => app.name === name || app.name === clean(input))
      if (exact.length) return exact
      return apps.filter(app => aliases.includes(app.name) ||
        (['客服', '客服系统'].includes(name) && app.name === '分部客服'))
    }
    // A rename must not transfer an old, ambiguous instruction to another instance.
    // Resolve both vocabularies, then offer only current, in-scope applications.
    const originalPool = pool.map(app => originals.get(keyOf(app)))
    const keys = new Set([...matchesName(pool), ...matchesName(originalPool)].map(keyOf))
    return pool.filter(app => keys.has(keyOf(app)))
  }
  const left = matches(edit[1])
  const right = unlink ? matches(edit[2]) : []
  if (!left.length || (unlink && !right.length))
    return fail('当前范围内找不到指定系统，请核对分区和系统名称。' + hint)
  const options = []
  const add = (a, b, link) => {
    const key = JSON.stringify([report.tenant, report.platform, report.model_version, scope, text,
      identity(a), a.name, b && identity(b), b?.name, link?.field])
    options.push({ key, label: describe(a) + (b ? ' ↔ ' + describe(b) : ''), a, b, link })
  }
  let removedMatch = false
  if (unlink) {
    for (const a of left) for (const b of right) {
      if (a === b || a.instance_id !== b.instance_id) continue
      const between = link => link.verified === false && (
        (endpoint(link, 'from', a) && endpoint(link, 'to', b)) ||
        (endpoint(link, 'to', a) && endpoint(link, 'from', b)))
      const links = report.candidates.filter(between)
      if (links.length > 1) return fail('这两套系统有多条候选关联，无法唯一确定，未作修改。')
      if (links.length === 1) add(a, b, links[0])
      else if (scan.candidates.some(between)) removedMatch = true
    }
    if (!options.length) return fail('当前范围内没有这条候选关联，未作修改。')
  } else {
    for (const app of left) add(app)
  }
  // Repeating a removal must not target another instance or branch by elimination.
  const ambiguousPair = unlink && left.length > 1 && right.length > 1
  if (!choice && (options.length > 1 || ambiguousPair || removedMatch)) {
    const prompt = removedMatch && options.length === 1 ? '已有匹配的关联被移除，请确认是否也要移除下方关联。' :
      '匹配到多个对象，请选择要修改的系统或关联。'
    return fail(prompt, options.map(({ key, label }) => ({ key, label })))
  }
  const target = choice ? options.find(item => item.key === choice) : options[0]
  if (!target) return fail('目录或选择范围已变化，请重新输入。')
  const { a, b, link } = target
  if (unlink) return success({ candidates: report.candidates.filter(row => row !== link) },
    '已移除' + a.instance_name + '中' + a.name + '与' + b.name + '的候选关联。')

  const value = clean(edit[2])
  const next = category ? types.find(group => group.includes(value))?.[0] : value
  if (!next) return fail('请选择业务类型。可用类型有' + types.map(group => group[0]).join('、') + '。')
  if (!/^[\p{L}\p{N}][\p{L}\p{N} _·()（）-]{0,39}$/u.test(next) ||
      /然后|同时|并且|(?:并|再)(?:把|将|取消|删除|移除|改|设|加|创建|更新)|改名为|取消关联/u.test(next) ||
      (/^(北区|南区)/u.test(next) && !next.startsWith(a.instance_name)))
    return fail('请一次只修改一个名称，名称不超过 40 个字。')
  const old = category ? a.manual_type || a.suggestion?.label || '待确认' : a.name
  if (next === (category ? a.manual_type : a.name)) return fail('当前草稿已使用这个值，未作修改。')
  if (!category && report.systems.some(other=>isDuplicateName(other,a,next)))
    return fail('同一业务实例内的应用不能重名，请换一个名称。')
  const changed = category ? { ...a, manual_type: next } : { ...a, name: next }
  return success({ systems: report.systems.map(item => item === a ? changed : item) },
    a.instance_name + ' · ' + (category ? a.name + '的类型 ' : '') + old + ' → ' + next)
}

// Store the user's effective changes only. A saved name is never an application identity.
const keyOf = app => JSON.stringify(identity(app))
const endsOf = link => ['from', 'to'].map(side =>
  [link[side + '_instance'], link[side + '_domain'], link[side]]).sort()
const linkKey = link => JSON.stringify([endsOf(link), link.field])
const linkFields = ['from_instance', 'from_domain', 'from', 'to_instance', 'to_domain', 'to', 'field']
const validShape = (item, keys) => item && Object.keys(item).every(key => keys.includes(key))
const validName = name => typeof name === 'string' && /^[\p{L}\p{N}][\p{L}\p{N} _·()（）-]{0,39}$/u.test(name)

function patchFor(scan, report) {
  const systems = []
  const current = new Map(report.systems.map(app => [keyOf(app), app]))
  for (const app of scan.systems) {
    const next = current.get(keyOf(app))
    const change = { instance_id: app.instance_id, domain: app.domain, id: app.id }
    if (next.name !== app.name) change.name = next.name
    if (next.manual_type) change.manual_type = next.manual_type
    if (change.name || change.manual_type) systems.push(change)
  }
  const retained = new Set(report.candidates.map(linkKey))
  const removed = scan.candidates.filter(link => !retained.has(linkKey(link)))
    .map(link => Object.fromEntries(linkFields.map(key => [key, link[key]])))
  return {systems, removed}
}
export function hasDraftChanges(scan, report) {
  const patch = patchFor(scan, report)
  return Boolean(patch.systems.length || patch.removed.length)
}
export function sameDraft(scan, left, right) {
  return Boolean(left && right && JSON.stringify(patchFor(scan, left)) === JSON.stringify(patchFor(scan, right)))
}

function applyPatch(scan, patch) {
  if (!validShape(patch,['systems','removed']) || !Array.isArray(patch.systems) ||
      !Array.isArray(patch.removed) || !(patch.systems.length || patch.removed.length)) return null
  const changes = new Map()
  for (const edit of patch.systems) {
    if (!validShape(edit, ['instance_id','domain','id','name','manual_type']) ||
        !('name' in edit || 'manual_type' in edit) ||
        ('name' in edit && !validName(edit.name)) ||
        ('manual_type' in edit && !types.some(t => t[0] === edit.manual_type)) ||
        changes.has(keyOf(edit))) return null
    changes.set(keyOf(edit), edit)
  }
  const systems = scan.systems.map(app => {
    const edit = changes.get(keyOf(app))
    if (!edit || edit.name === app.name || (/^(北区|南区)/u.test(edit.name || '') &&
        !edit.name.startsWith(app.instance_name))) return app
    changes.delete(keyOf(app))
    return {...app, ...edit}
  })
  if (changes.size || systems.some((app,i) => app !== scan.systems[i] &&
      systems.some(other=>isDuplicateName(other,app,app.name)))) return null
  const removed = new Set()
  for (const link of patch.removed) {
    if (!validShape(link,linkFields) || linkFields.some(key=>typeof link[key]!=='string') ||
        removed.has(linkKey(link))) return null
    removed.add(linkKey(link))
  }
  const candidates = scan.candidates.filter(link => link.verified !== false || !removed.delete(linkKey(link)))
  return removed.size ? null : {...scan, systems, candidates}
}

/** @template T @param {T} scan
 * @returns {{revision:number, report:T|null, message:string, invalid?:boolean, repairable?:boolean, outdated?:boolean}}
 */
export function savedDraft(scan) {
  const {saved_draft: saved} = scan
  if (saved === undefined) return {revision:0, report:null, message:''}
  const invalid = {revision:0,report:null,invalid:true,message:'无法核对个人草稿，请重新扫描。'}
  if (!saved || !Number.isSafeInteger(saved.revision) || saved.revision < 1 ||
      typeof saved.model_version!=='string' || !/^[a-f0-9]{12}$/.test(saved.model_version)) return invalid
  if (!scan.complete || saved.model_version !== scan.model_version) {
    return {revision:saved.revision,report:null,outdated:scan.complete,
      message:scan.complete?'目录版本已变化，旧草稿未载入。':'目录不完整，暂时无法载入个人草稿。'}
  }
  // Only the server's same-version, metadata-only reply identifies an
  // unreadable draft. Never offer recovery for a malformed or partial patch.
  if (Object.keys(saved).length === 2 && !Object.hasOwn(saved,'patch') &&
      Object.hasOwn(saved,'model_version') && Object.hasOwn(saved,'revision')) {
    return {...invalid, revision:saved.revision, repairable:true,
      message:'无法核对个人草稿 v'+saved.revision+'，原调整未载入。'}
  }
  const report = applyPatch(scan,saved.patch)
  return report ? {revision:saved.revision, report, message:''} : invalid
}

// Compare the fresh read to the validated scan without relying on array or property order.
function normalized(value) {
  if (Array.isArray(value)) return value.map(normalized).sort((a,b) => {
    const l=JSON.stringify(a),r=JSON.stringify(b)
    return l===r?0:l<r?-1:1
  })
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(Object.keys(value).sort().map(key=>[key,normalized(value[key])]))
}
function directoryStamp(report) {
  const {tenant, platform, model_version, simulated, external_calls, complete, gaps, systems,
    candidates, pages, manifest} = report
  // Pagination and the direction of an unverified pair can change between reads.
  // Validate each page against the complete directory before comparing content.
  if (!complete || !Array.isArray(manifest) || !Array.isArray(pages?.received) ||
      !Array.isArray(systems) || !Array.isArray(candidates) || !pages.expected ||
      pages.expected !== manifest.length || pages.expected !== pages.received.length) mismatch()
  const pending = new Set(pages.received)
  const members = new Set()
  for (const page of manifest) {
    if (!Number.isSafeInteger(page?.page) || page.page < 1 || page.page > pages.expected ||
        !pending.delete(page.page) || page.version !== model_version || !Array.isArray(page.entries)) mismatch()
    const entries = new Set(page.entries.map(keyOf))
    if (entries.size !== page.entries.length) mismatch()
    entries.forEach(key => members.add(key))
  }
  if (members.size !== systems.length || systems.some(app => !members.delete(keyOf(app)))) mismatch()
  const pairs = candidates.map(link => ({
    key: linkKey(link), label: link.label, basis: link.basis, verified: link.verified,
  }))
  return JSON.stringify(normalized({tenant, platform, model_version, simulated, external_calls,
    complete, gaps, systems, pairs, pages}))
}
const route = '/api/capabilities/discovery/'
async function checkedRequest(api, path, body, parent) {
  const timeout = AbortSignal.timeout(15000)
  const signal = parent ? AbortSignal.any([parent,timeout]) : timeout
  try {
    signal.throwIfAborted()
    const response = await api(route + path,{method:'POST',body,signal})
    signal.throwIfAborted()
    return response
  } catch (error) {
    if (timeout.aborted) throw Error('核对超时，请重新扫描。')
    throw error
  }
}
function mismatch() { throw Error('个人草稿或目录已变化，请重新扫描后核对。') }

/** @template T @param {T} scan @param {AbortSignal} [signal] */
export async function restoreDraft(api,scan,revision,signal) {
  const {tenant,platform}=scan
  const fresh=await checkedRequest(api,'preview',{tenant,platform},signal)
  if (!scan.complete || !fresh || directoryStamp(fresh)!==directoryStamp(scan)) mismatch()
  const state=savedDraft({...scan,saved_draft:fresh.saved_draft})
  if (!state.report || state.revision!==revision) mismatch()
  return state
}

/** @template T @param {T} scan @param {T} report @param {AbortSignal} [signal] */
export async function saveDraft(api,scan,report,revision,signal) {
  const {tenant,platform,model_version}=scan
  const patch=patchFor(scan,report)
  if (!scan.complete || !applyPatch(scan,patch)) throw Error('当前目录或调整无法保存，请核对草稿。')
  // The scan survives subsequent saves. Only its original unreadable revision
  // needs the guarded replacement, never a later edit to a recovered draft.
  const original=savedDraft(scan)
  const repair=original.repairable && original.revision===revision
  const ack=await checkedRequest(api,'drafts',{tenant,platform,model_version,
    base_revision:revision,patch,...(repair?{repair_unverified:true}:{})},signal)
  if (!ack || ack.tenant!==tenant || ack.platform!==platform || ack.model_version!==model_version) mismatch()
  const accepted=savedDraft({...scan,saved_draft:ack.saved_draft})
  if (accepted.revision!==revision+1 || !sameDraft(scan,accepted.report,report)) mismatch()
  const state=await restoreDraft(api,scan,accepted.revision,signal)
  if (!sameDraft(scan,state.report,report)) mismatch()
  return state
}


// Use the same effective patch for review and persistence, including changes
// outside the current filter. A reloaded draft has no conversation history.
/** @typedef {{key:string, instanceId:string, instanceName:string,
 * kind:'name'|'type'|'removed', title:string, before:string, after:string}} DraftDifference */
/** @returns {DraftDifference[]} */
export function draftDifferences(scan, report) {
  const patch = patchFor(scan, report)
  const originals = new Map(scan.systems.map(app => [keyOf(app), app]))
  const links = new Map(scan.candidates.map(link => [linkKey(link), link]))
  const rows = []
  function add(app, key, kind, title, before, after) {
    rows.push({key: kind + ':' + key, instanceId: app.instance_id, instanceName: app.instance_name,
      kind, title, before, after})
  }
  for (const edit of patch.systems) {
    const key = keyOf(edit)
    const app = originals.get(key)
    if (edit.name) add(app, key, 'name', app.id + ' · ' + app.domain, app.name, edit.name)
    if (edit.manual_type) add(app, key, 'type', (edit.name || app.name) + ' · ' + app.domain,
      'AI 建议 · ' + app.suggestion.label, '人工指定 · ' + edit.manual_type)
  }
  for (const removal of patch.removed) {
    const key = linkKey(removal)
    const link = links.get(key)
    const [left, right] = ['from','to'].map(side => originals.get(JSON.stringify([
      link[side + '_instance'], link[side + '_domain'], link[side],
    ])))
    const describeEnd = app => left.domain === right.domain ? app.name : app.name + ' (' + app.domain + ')'
    add(left, key, 'removed', link.label ? link.label + ' · ' + link.field : link.field,
      describeEnd(left) + ' ↔ ' + describeEnd(right), '已从草稿移除')
  }
  return rows
}


/** Re-read the original catalog and the caller's personal revision on every review and adoption.
 * @template T
 * @param {T} scan
 * @param {AbortSignal} [signal]
 * @param {{report:T|null,blocked:number}} [expected]
 * @returns {Promise<{report:T|null,blocked:number}>}
 */
export async function reviewDraft(api, scan, revision, signal, expected) {
  const {tenant, platform, model_version, saved_draft: prior} = scan
  const state = savedDraft(scan)
  if (!state.outdated || state.revision !== revision) mismatch()
  const fresh = await checkedRequest(api, 'preview', {tenant, platform}, signal)
  if (!fresh || directoryStamp(fresh) !== directoryStamp(scan) ||
      fresh.saved_draft?.revision !== revision ||
      fresh.saved_draft.model_version !== prior.model_version) mismatch()
  const reply = await checkedRequest(api, 'drafts/review',
    {tenant, platform, model_version, base_revision:revision}, signal)
  if (!reply || reply.tenant !== tenant || reply.platform !== platform ||
      reply.model_version !== model_version || reply.base_revision !== revision ||
      reply.previous_model_version !== prior.model_version ||
      !Number.isSafeInteger(reply.blocked) || reply.blocked < 0) mismatch()
  const {patch, blocked} = reply
  if (!validShape(patch, ['systems','removed']) || !Array.isArray(patch.systems) ||
      !Array.isArray(patch.removed)) mismatch()
  const report = applyPatch(scan,patch)
  if (!report && (patch.systems.length || patch.removed.length || !blocked)) mismatch()
  if (expected && (expected.blocked !== blocked || !sameDraft(scan,expected.report,report))) mismatch()
  return {report,blocked}
}

// Use the current card objects, never names inferred from the chat transcript.
// Keep removed peers visible on later edits to the same system.
/** @template T
 * @param {{systems:T[], candidates:any[]}} scan
 * @param {{systems:T[], candidates:any[]}} previous
 * @param {{systems:T[], candidates:any[]}} report
 * @param {string} scope
 * @returns {{app:T,peers:T[],removed:T[]}[]}
 */
export function liveDraftChanges(scan, previous, report, scope) {
  const apps = new Map(report.systems.map(app => [keyOf(app), app]))
  const affected = new Set()
  for (const before of previous.systems) {
    const key = keyOf(before)
    const after = apps.get(key)
    if (after && (before.name !== after.name || before.manual_type !== after.manual_type)) affected.add(key)
  }
  const retained = new Set(report.candidates.map(linkKey))
  for (const link of previous.candidates) {
    if (retained.has(linkKey(link))) continue
    const keys = endsOf(link).map(end => JSON.stringify(end))
    if (!keys.some(key => affected.has(key))) {
      const first = previous.systems.find(app => endpoint(link,'from',app))
      if (first) affected.add(keyOf(first))
    }
  }
  const rows = []
  for (const key of affected) {
    const app = apps.get(key)
    if (!app || (scope && app.instance_id !== scope)) continue
    const peers = new Set(), removed = new Set()
    for (const link of scan.candidates) {
      const ends = endsOf(link).map(end => JSON.stringify(end))
      if (!ends.includes(key)) continue
      const peer = apps.get(ends.find(end => end !== key))
      if (peer) (retained.has(linkKey(link)) ? peers : removed).add(peer)
    }
    rows.push({app,peers:[...peers],removed:[...removed]})
  }
  return rows
}


// Undo follows the actual affected instance, even for an edit made with every
// instance visible. A loaded revision can contain several instances in one step.
/** @template {{report:any}} E
 * @param {any} scan
 * @param {E[]} edits
 * @param {string} scope
 */
export function draftHistory(scan, edits, scope) {
  const before = index => index ? edits[index - 1].report : scan
  let last = -1
  const visible = edits.filter(({report}, index) => {
    if (scope && !liveDraftChanges(scan, before(index), report, scope).length) return false
    last = index
    return true
  })
  function restore(reset) {
    if (last < 0) return edits
    if (!scope) return reset ? [] : edits.slice(0, last)

    // Rebase each later snapshot, so undoing another instance cannot bring
    // back a discarded name, type or relation. Preserve the original ordering.
    const start = reset ? 0 : last
    const basis = before(start)
    const apps = new Map(basis.systems.map(app => [keyOf(app), app]))
    const retained = new Set(basis.candidates.map(linkKey))
    const next = edits.slice(0, start)
    for (const entry of edits.slice(start)) {
      const current = entry.report
      const other = new Set(current.candidates.map(linkKey))
      const report = {
        ...current,
        systems: current.systems.map(app => app.instance_id === scope ? apps.get(keyOf(app)) : app),
        candidates: scan.candidates.filter(link =>
          (link.from_instance === scope ? retained : other).has(linkKey(link))),
      }
      if (!sameDraft(scan, next.at(-1)?.report ?? scan, report)) next.push({...entry, report})
    }
    return next
  }
  return {visible, previous: last < 0 ? scan : before(last), restore}
}

// Restored fields no longer appear in the diff against the scan. They still
// matter when replacing a saved revision, especially outside the active filter.
export function revertedDraftChanges(scan, saved, current) {
  if (!saved) return []
  const remaining = new Set(draftDifferences(scan, current).map(row => row.key))
  return draftDifferences(scan, saved).filter(row => !remaining.has(row.key))
}

