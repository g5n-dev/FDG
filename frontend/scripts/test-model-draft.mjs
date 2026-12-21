import * as drafts from '../../web/model-draft.js'
import test from 'node:test'
import assert from 'node:assert/strict'
import { adjustDraft } from '../../web/model-draft.js'

const app = (id, name, instance_id = 'main', domain = 'portal.office.invalid') => ({
  id,
  name,
  domain,
  instance_id,
  instance_name: { main: '默认实例', north: '北区', south: '南区' }[instance_id],
  fields: [{ key: 'conversation_id', label: '会话编号' }],
  suggestion: { label: '待确认', signals: [] },
})
const link = (a, b) => ({
  from_instance: a.instance_id,
  from_domain: a.domain,
  from: a.id,
  to_instance: b.instance_id,
  to_domain: b.domain,
  to: b.id,
  verified: false,
  field: 'conversation_id',
})
function preview(instances = ['north', 'south']) {
  const systems = instances.flatMap((i) => [app('service', '智能客服', i), app('quality', '智能质检', i)])
  return {
    tenant: 'jc',
    platform: 'shared',
    model_version: 'v1',
    systems,
    candidates: instances.map((_, i) => link(systems[2 * i], systems[2 * i + 1])),
  }
}
const noop = (p, scope, msg, key) => {
  const backup = structuredClone(p)
  const r = adjustDraft(p, scope, msg, key)
  assert.equal(r.ok, false)
  assert.ok(r.message)
  assert.deepEqual(r.report, backup)
  assert.deepEqual(p, backup)
  return r
}

test('同名先选实例，原始建议和字段不变，改名后继续调整类型及关联', () => {
  const p = preview(),
    backup = structuredClone(p)
  const cmd = '把客服改名为售后中心'
  const q = noop(p, '', cmd)
  assert.equal(q.choices.length, 2)
  const choice = q.choices.find((x) => x.label.includes('南区'))
  const r = adjustDraft(p, '', cmd, choice.key)
  assert.ok(r.ok)
  assert.notEqual(r.report, p)
  assert.match(r.message, /智能客服.*→.*售后中心/)
  assert.deepEqual(
    r.report.systems.map((x) => x.name),
    ['智能客服', '智能质检', '售后中心', '智能质检'],
  )
  const s = adjustDraft(r.report, 'south', '把售后中心的类型改为工单管理')
  assert.ok(s.ok)
  assert.equal(s.report.systems[2].manual_type, '工单管理')
  assert.deepEqual(s.report.systems[2].suggestion, backup.systems[2].suggestion)
  assert.deepEqual(s.report.systems[2].fields, backup.systems[2].fields)
  assert.equal(r.report.systems[2].manual_type, undefined)
  const cleared = adjustDraft(s.report, '', '取消售后中心和质检的关联')
  assert.ok(cleared.ok)
  assert.deepEqual(cleared.report.candidates, [p.candidates[0]])
  assert.deepEqual(p, backup)
  noop(cleared.report, '', '取消售后中心和质检的关联')
})
test('显式分区、筛选范围、过期澄清均不可跨区', () => {
  const p = preview()
  for (const [scope, cmd] of [
    ['', '把南区客服改名为售后中心'],
    ['south', '请把客服重命名为「售后中心」。'],
  ]) {
    const r = adjustDraft(p, scope, cmd)
    assert.ok(r.ok)
    assert.equal(r.report.systems[2].name, '售后中心')
    assert.deepEqual(r.report.systems[0], p.systems[0])
  }
  const cmd = '把客服改名为售后中心'
  const key = noop(p, '', cmd).choices.find((x) => x.label.includes('南区')).key
  noop(p, 'north', '把南区客服改名为售后中心')
  noop(p, 'north', cmd, key)
  noop({ ...p, tenant: 'hl' }, '', cmd, key)
  noop({ ...p, model_version: 'v2' }, '', cmd, key)
  noop(p, '', '把客服改名为热线中心', key)
  noop(p, '', '取消南区客服和北区质检的关联')
  noop(p, 'north', '取消南区客服和质检的关联')
})
test('默认系统、跨域同编号分部、工单及反向关联', () => {
  const p = preview(['main'])
  p.systems.push(
    app('service', '分部客服', 'main', 'east.office.invalid'),
    app('tickets', '工单中心', 'main', 'tickets.office.invalid'),
  )
  p.candidates.push(link(p.systems[2], p.systems[1]), link(p.systems[0], p.systems[3]))
  const branch = adjustDraft(p, '', '将分部客服改名为东区热线')
  assert.ok(branch.ok)
  assert.equal(branch.report.systems[2].name, '东区热线')
  assert.deepEqual(branch.report.systems[0], p.systems[0])
  const tickets = adjustDraft(branch.report, '', '工单的业务类型改成订单管理')
  assert.ok(tickets.ok)
  assert.equal(tickets.report.systems[3].manual_type, '订单管理')
  const q = adjustDraft(tickets.report, '', '移除质检与东区热线的候选关联')
  assert.ok(q.ok)
  assert.equal(q.report.candidates.length, 2)
  assert.deepEqual(q.report.candidates[0], p.candidates[0])
})
test('不凭空加字段、不绑定发布、不接收多句或歧义关系', () => {
  const p = preview(['main'])
  for (const msg of [
    '发布草稿',
    '给客服添加客户字段',
    '把所有系统改为客服',
    '把客服改名为热线并发布',
    '把客服改成测试，再绑定',
    '把客服类型改成自定义模型',
    '把客服改名为',
    '取消客服和工单的关联',
    '取消客服与客服的关联',
    '把南区客服改名为客服',
    '把客服改名为<script>',
    '请不要把客服改名为售后中心',
  ])
    noop(p, '', msg)
  p.candidates.push({ ...p.candidates[0], field: 'another' })
  const q = noop(p, '', '取消客服与质检的关联')
  assert.deepEqual(q.choices, [])
})
test('关系必须尚未确认，跨分区同名关联先澄清', () => {
  const p = preview(),
    cmd = '取消客服和质检的关联'
  const q = noop(p, '', cmd)
  assert.equal(q.choices.length, 2)
  const r = adjustDraft(p, '', cmd, q.choices.find((x) => x.label.includes('北区')).key)
  assert.ok(r.ok)
  assert.deepEqual(r.report.candidates, [p.candidates[1]])
  p.candidates[0].verified = true
  noop(p, 'north', cmd)
})
test('复合请求不写进名称，支持自然的名称及类型纠正', () => {
  const p = preview(['main'])
  for (const msg of [
    '把客服改名为热线并取消与质检的关联',
    '把客服改名为售后中心并删除工单',
    '把客服改名为热线再将质检改成订单',
    '把客服改名为热线并把质检改成订单',
    '把客服改名为北区热线',
  ])
    noop(p, '', msg)
  const r = adjustDraft(p, '', '请帮我把客服的名称改为“售后中心”。')
  assert.ok(r.ok)
  const t = adjustDraft(r.report, '', '把售后中心的类型设为质检')
  assert.equal(t.report.systems[0].manual_type, '智能质检')
  assert.match(t.message, /待确认.*→.*智能质检/)
})
test('取消后不能把重复的同名指令自动套用到另一个分区', () => {
  const p = preview(),
    cmd = '取消客服和质检的关联'
  const r = adjustDraft(p, 'north', cmd)
  assert.ok(r.ok)
  noop(r.report, '', cmd)
  const s = adjustDraft(r.report, 'south', cmd)
  assert.ok(s.ok)
  assert.equal(s.report.candidates.length, 0)
})

test('南区改名后，重复旧称、调整类型或移除关联都须澄清，不能转到北区', () => {
  const p = scan()
  const rename = '把客服改名为售后中心'
  const type = '把客服的类型改为工单管理'
  const chooseSouth = (result) => result.choices.find((x) => x.label.includes('南区')).key
  const first = adjustDraft(p, '', rename, chooseSouth(noop(p, '', rename)), p)
  assert.ok(first.ok)
  const before = structuredClone(first.report)
  for (const cmd of [rename, type, '把智能客服改名为热线', '取消客服和质检的关联']) {
    const result = adjustDraft(first.report, '', cmd, '', p)
    assert.equal(result.ok, false, cmd)
    assert.deepEqual(result.report, before)
    assert.equal(result.choices.length, 2)
    assert.ok(result.choices.some((x) => x.label.includes('南区 · 售后中心')))
    const chosen = adjustDraft(first.report, '', cmd, chooseSouth(result), p)
    assert.equal(chosen.ok, cmd !== rename)
    assert.deepEqual(chosen.report.systems.slice(0, 2), p.systems.slice(0, 2))
    assert.deepEqual(chosen.report.candidates[0], p.candidates[0])
    if (cmd === rename) assert.match(chosen.message, /已使用/)
    if (cmd === type) assert.equal(chosen.report.systems[2].manual_type, '工单管理')
    if (cmd.startsWith('取消')) assert.equal(chosen.report.candidates.length, 1)
  }
  assert.deepEqual(first.report, before)
  assert.deepEqual(p, scan())
})

test('载入后按原始标识识别旧称，明确分区或当前名可继续调整，撤销不保留别名', () => {
  const p = scan()
  const fresh = structuredClone(p)
  fresh.systems.reverse()
  const saved = {
    revision: 1,
    model_version: p.model_version,
    patch: {
      systems: [{ domain: p.systems[2].domain, instance_id: 'south', id: 'service', name: '售后中心' }],
      removed: [],
    },
  }
  const loaded = drafts.savedDraft({ ...p, saved_draft: saved }).report
  for (const [scope, name] of [
    ['', '南区客服'],
    ['south', '客服'],
    ['', '售后中心'],
  ]) {
    const result = adjustDraft(loaded, scope, '把' + name + '的类型改为工单管理', '', fresh)
    assert.ok(result.ok, name)
    assert.equal(result.report.systems[2].manual_type, '工单管理')
    assert.deepEqual(result.report.systems[0], p.systems[0])
  }
  const cmd = '把售后中心的类型改为工单管理'
  assert.equal(adjustDraft(p, '', cmd, '', fresh).ok, false)
  assert.equal(adjustDraft(loaded, 'north', cmd, '', fresh).ok, false)
  assert.equal(adjustDraft(loaded, '', '把客服改名为热线', '', fresh).choices.length, 2)
  for (const stale of [
    { ...fresh, tenant: 'other' },
    { ...fresh, platform: 'suite' },
    { ...fresh, model_version: 'abcd12345679' },
    { ...fresh, systems: fresh.systems.slice(1) },
    { ...fresh, systems: fresh.systems.map((x, i) => (i === 0 ? { ...x, domain: 'old.invalid' } : x)) },
  ]) {
    const refused = adjustDraft(loaded, '', cmd, '', stale)
    assert.equal(refused.ok, false)
    assert.deepEqual(refused.choices, [])
    assert.equal(refused.report, loaded)
  }
})

test('同实例跨域同编号改名后，原有客服简称仍要区分分部，精确名称只定位一个应用', () => {
  const p = preview(['main'])
  p.systems.push(app('service', '分部客服', 'main', 'east.office.invalid'))
  const changed = adjustDraft(p, '', '把分部客服改名为东区热线', '', p)
  assert.ok(changed.ok)
  const current = changed.report
  const q = adjustDraft(current, '', '把客服改名为热线', '', p)
  assert.equal(q.ok, false)
  assert.equal(q.choices.length, 2)
  assert.ok(q.choices.some((x) => x.label.includes('东区热线 · east.office.invalid')))
  const direct = adjustDraft(current, '', '把东区热线的类型改为工单管理', '', p)
  assert.ok(direct.ok)
  assert.deepEqual(direct.report.systems[0], p.systems[0])
  assert.equal(direct.report.systems[2].manual_type, '工单管理')
})

test('分部与总部共用质检时，重复取消不能自动转向剩下的另一条关联', () => {
  const p = preview(['main'])
  p.systems.push(app('service', '分部客服', 'main', 'east.office.invalid'))
  p.candidates.push(link(p.systems[1], p.systems[2]))
  const current = adjustDraft(p, '', '把分部客服改名为东区热线', '', p).report
  const cmd = '取消客服和质检的关联'
  const ask = adjustDraft(current, '', cmd, '', p)
  assert.equal(ask.choices.length, 2)
  const branch = ask.choices.find((x) => x.label.includes('东区热线'))
  const once = adjustDraft(current, '', cmd, branch.key, p)
  assert.ok(once.ok)
  assert.deepEqual(once.report.candidates, [p.candidates[0]])
  const retry = adjustDraft(once.report, '', cmd, '', p)
  assert.equal(retry.ok, false)
  assert.equal(retry.report, once.report)
  assert.equal(retry.choices.length, 1)
  assert.match(retry.choices[0].label, /智能客服/)
  assert.equal(adjustDraft(once.report, '', cmd, branch.key, p).ok, false)
  const explicit = adjustDraft(once.report, '', '取消智能客服和质检的关联', '', p)
  assert.ok(explicit.ok)
  assert.deepEqual(explicit.report.candidates, [])
})

// The user's short instruction and the raw directory never belong in the saved patch.
function scan() {
  const p = preview()
  p.simulated = true
  p.complete = true
  p.model_version = 'abcd12345678'
  p.external_calls = 0
  p.gaps = []
  p.pages = { expected: 1, received: [1] }
  p.manifest = [
    {
      page: 1,
      version: p.model_version,
      entries: p.systems.map(({ domain, id, instance_id }) => ({ domain, id, instance_id })),
    },
  ]
  return p
}
function changes(p) {
  let next = p
  for (const text of ['把客服改名为售后中心', '把售后中心的类型改为工单管理', '取消售后中心和质检的关联']) {
    const edit = adjustDraft(next, 'south', text)
    assert.ok(edit.ok)
    next = edit.report
  }
  return next
}
test('同分区的重名调整不能把客服和质检显示为同一个系统', () => {
  noop(scan(), 'south', '把客服改名为智能质检')
})
test('个人草稿只提交差异，回读后才完成，已移除的关系不复活', async () => {
  const p = scan(),
    edited = changes(p),
    writes = []
  const api = async (path, { body }) => {
    writes.push([path, body])
    if (path.endsWith('/drafts')) {
      assert.deepEqual(Object.keys(body).sort(), [
        'base_revision',
        'model_version',
        'patch',
        'platform',
        'tenant',
      ])
      assert.equal(body.base_revision, 0)
      assert.deepEqual(body.patch.systems, [
        {
          instance_id: 'south',
          id: 'service',
          domain: p.systems[2].domain,
          name: '售后中心',
          manual_type: '工单管理',
        },
      ])
      assert.equal(body.patch.removed.length, 1)
      assert.ok(!JSON.stringify(body).includes('把客服'))
      return { ...p, saved_draft: { revision: 1, model_version: p.model_version, patch: body.patch } }
    }
    return { ...p, saved_draft: { revision: 1, model_version: p.model_version, patch: writes[0][1].patch } }
  }
  const state = await drafts.saveDraft(api, p, edited, 0)
  assert.equal(writes.length, 2)
  assert.deepEqual(state.report.systems, edited.systems)
  assert.deepEqual(state.report.candidates, edited.candidates)
  assert.ok(drafts.sameDraft(p, state.report, edited))
  assert.equal((await drafts.restoreDraft(api, p, 1)).revision, 1)
  assert.equal(writes.length, 3)
  assert.equal(writes.filter((x) => x[0].endsWith('/drafts')).length, 1)
})
test('不能把伪成功、回读丢失或其他版本标为已保存', async () => {
  const p = scan(),
    edited = changes(p)
  for (const fault of [
    'version',
    'scope',
    'ack',
    'missing',
    'revision',
    'value',
    'directory',
    'manifest',
  ]) {
    let saved
    const api = async (path, { body }) => {
      if (path.endsWith('/drafts')) {
        saved = { revision: 1, model_version: p.model_version, patch: body.patch }
        return fault === 'ack' ? { ok: true } : { ...p, saved_draft: saved }
      }
      const fresh = structuredClone({ ...p, saved_draft: saved })
      if (fault === 'scope') fresh.tenant = 'other'
      if (fault === 'version') fresh.model_version = '111111111111'
      if (fault === 'missing') delete fresh.saved_draft
      if (fault === 'revision') fresh.saved_draft.revision = 2
      if (fault === 'value') fresh.saved_draft.patch.systems[0].name = '错配'
      if (fault === 'directory') fresh.systems.pop()
      if (fault === 'manifest') fresh.manifest[0].entries.pop()
      return fresh
    }
    await assert.rejects(() => drafts.saveDraft(api, p, edited, 0), undefined, fault)
  }
})
test('草稿只接受相同版本下的合法修改，冲突和部分目录不能套用', () => {
  const p = scan()
  const saved = {
    revision: 4,
    model_version: p.model_version,
    patch: {
      systems: [{ domain: p.systems[2].domain, instance_id: 'south', id: 'service', name: '售后' }],
      removed: [],
    },
  }
  assert.equal(drafts.savedDraft({ ...p, saved_draft: saved }).report.systems[2].name, '售后')
  assert.equal(drafts.savedDraft({ ...p, complete: false, saved_draft: saved }).report, null)
  assert.ok(
    drafts.savedDraft({ ...p, saved_draft: { revision: 4, model_version: 'aaaa11112222' } }).outdated,
  )
  for (const change of [
    (v) => (v.revision = -1),
    (v) => v.patch.systems.push(v.patch.systems[0]),
    (v) => (v.patch.systems[0].id = 'missing'),
    (v) => (v.patch.systems[0].name = '智能质检'),
    (v) => (v.patch.systems[0].manual_type = '随意'),
    (v) => (v.patch.systems[0].fields = []),
    (v) => v.patch.removed.push({ ...p.candidates[0], to_instance: 'south' }),
  ]) {
    const broken = structuredClone(saved)
    change(broken)
    const state = drafts.savedDraft({ ...p, saved_draft: broken })
    assert.equal(state.report, null)
    assert.ok(state.invalid)
  }
})
test('恢复时重新核验当前授权和期望版本，不能忽略撤权或并发新版本', async () => {
  const p = scan()
  for (const fetch of [
    async () => {
      throw new Error('撤权')
    },
    async () => ({
      ...p,
      saved_draft: {
        revision: 3,
        model_version: p.model_version,
        patch: {
          systems: [{ domain: p.systems[2].domain, instance_id: 'south', id: 'service', name: '售后' }],
          removed: [],
        },
      },
    }),
  ]) {
    await assert.rejects(() => drafts.restoreDraft(fetch, p, 2))
  }
})
test('同版目录重排、换页和候选端点翻转仍可回读，缺页、错端点或来源变化均阻断', async () => {
  const p = scan()
  p.pages = { expected: 2, received: [1, 2] }
  p.manifest.push({ page: 2, version: p.model_version, entries: p.manifest[0].entries.splice(2) })
  const latest = structuredClone(p)
  latest.systems.reverse()
  latest.pages.received.reverse()
  latest.manifest.reverse()
  latest.manifest.forEach((page) => (page.page = 3 - page.page))
  latest.candidates = latest.candidates.map((_, i) => link(p.systems[2 * i + 1], p.systems[2 * i]))
  const api = async (path, { body }) => {
    if (path.endsWith('/drafts'))
      latest.saved_draft = { revision: 1, model_version: p.model_version, patch: body.patch }
    return latest
  }
  const saved = await drafts.saveDraft(api, p, changes(p), 0)
  assert.deepEqual(saved.report.candidates, [p.candidates[0]])
  assert.equal(saved.report.systems[2].name, '售后中心')
  for (const breakScan of [
    (r) => r.manifest.pop(),
    (r) => r.manifest[0].entries.pop(),
    (r) => r.manifest[0].entries.push(r.manifest[0].entries[0]),
    (r) => (r.manifest[1].version = '000000000000'),
    (r) => (r.candidates[0].from_instance = 'south'),
    (r) => (r.candidates[0].basis = '来源已变'),
    (r) => (r.candidates[0].verified = true),
    (r) => (r.systems[2].name = '其他业务'),
  ]) {
    const broken = structuredClone(latest)
    breakScan(broken)
    await assert.rejects(() => drafts.restoreDraft(async () => broken, p, 1))
  }
})

test('调整对照按最终差异逐项还原扫描值，不依赖对话记录或列表顺序', () => {
  const p = scan()
  const edited = changes(p)
  const snapshot = structuredClone(edited)
  assert.deepEqual(drafts.draftDifferences(p, p), [])
  const rows = drafts.draftDifferences(p, edited)
  assert.deepEqual(
    rows.map((x) => x.kind),
    ['name', 'type', 'removed'],
  )
  assert.equal(new Set(rows.map((x) => x.key)).size, 3)
  assert.ok(rows.every((x) => x.instanceId === 'south' && x.instanceName === '南区'))
  assert.equal(rows[0].before, '智能客服')
  assert.equal(rows[0].after, '售后中心')
  assert.match(rows[1].title, /售后中心/)
  assert.match(rows[1].before, /待确认/)
  assert.match(rows[1].after, /人工.*工单管理/)
  assert.match(rows[2].title, /conversation_id/)
  assert.match(rows[2].before, /智能客服.*智能质检/)
  assert.match(rows[2].after, /移除/)
  assert.deepEqual(edited, snapshot)
  edited.systems.reverse()
  assert.deepEqual(drafts.draftDifferences(p, edited), rows)
  const changed = adjustDraft(edited, 'south', '把售后中心改名为智能客服')
  assert.ok(changed.ok)
  const restored = drafts.draftDifferences(p, changed.report)
  assert.deepEqual(
    restored.map((x) => x.kind),
    ['type', 'removed'],
  )
  assert.ok(!JSON.stringify(restored).includes('售后中心'))
})
test('手动载入后区分人工指定与 AI 同值建议，区分跨区同号变动', () => {
  const p = scan()
  p.systems[0].suggestion = { label: '智能客服', signals: ['service'] }
  const patch = {
    systems: [
      { id: 'service', domain: p.systems[0].domain, instance_id: 'north', manual_type: '智能客服' },
      { id: 'service', domain: p.systems[2].domain, instance_id: 'south', name: '南区服务中心' },
    ],
    removed: [],
  }
  const restored = drafts.savedDraft({
    ...p,
    saved_draft: { revision: 1, model_version: p.model_version, patch },
  })
  assert.ok(restored.report)
  const rows = drafts.draftDifferences(p, restored.report)
  assert.deepEqual(
    rows.map((x) => x.instanceId),
    ['north', 'south'],
  )
  assert.notEqual(rows[0].before, rows[0].after)
  assert.ok(rows[0].before.includes('智能客服') && rows[0].after.includes('智能客服'))
  assert.equal(rows[1].after, '南区服务中心')
})

function reviewFixture() {
  const p = scan()
  p.saved_draft = { revision: 4, model_version: '100000000002' }
  const response = {
    tenant: p.tenant,
    platform: p.platform,
    model_version: p.model_version,
    base_revision: 4,
    previous_model_version: p.saved_draft.model_version,
    blocked: 1,
    patch: {
      systems: [{ instance_id: 'south', id: 'service', domain: p.systems[2].domain, name: '新名称' }],
      removed: [],
    },
  }
  const api = async (path, { body }) => {
    if (path.endsWith('/preview')) return structuredClone(p)
    assert.equal(path, '/api/capabilities/discovery/drafts/review')
    assert.deepEqual(body, {
      tenant: p.tenant,
      platform: p.platform,
      model_version: p.model_version,
      base_revision: 4,
    })
    return structuredClone(response)
  }
  return { p, response, api }
}
test('换版旧调整只读核对，采用前复查内容和隔离数量，不写原始目录', async () => {
  const { p, response, api } = reviewFixture(),
    old = structuredClone(p)
  const proposal = await drafts.reviewDraft(api, p, 4)
  assert.equal(proposal.blocked, 1)
  assert.equal(proposal.report.systems[2].name, '新名称')
  assert.deepEqual(await drafts.reviewDraft(api, p, 4, undefined, proposal), proposal)
  response.blocked = 0
  await assert.rejects(drafts.reviewDraft(api, p, 4, undefined, proposal), /重新扫描/)
  response.blocked = 1
  response.patch.systems[0].name = '替换'
  await assert.rejects(drafts.reviewDraft(api, p, 4, undefined, proposal), /重新扫描/)
  assert.deepEqual(p, old)
})
test('换版复核拒绝跨范围、缺页、错版、异常内容及无来源的空候选', async () => {
  for (const mutation of [
    { tenant: 'another' },
    { platform: 'suite' },
    { model_version: '123456789012' },
    { base_revision: 2 },
    { previous_model_version: '000000000002' },
    { blocked: -1 },
    { blocked: '1' },
    { patch: { systems: [], removed: [] }, blocked: 0 },
    { patch: { systems: [], removed: [], unknown: true } },
    {
      patch: {
        systems: [{ id: 'wrong', domain: 'wrong', instance_id: 'north', name: '错误' }],
        removed: [],
      },
    },
  ]) {
    const { p, response, api } = reviewFixture()
    Object.assign(response, mutation)
    await assert.rejects(drafts.reviewDraft(api, p, 4), /重新扫描/)
  }
  const { p, api, response } = reviewFixture()
  response.patch = { systems: [], removed: [] }
  assert.deepEqual(await drafts.reviewDraft(api, p, 4), { report: null, blocked: 1 })
  for (const key of [
    { complete: false },
    { systems: [] },
    { saved_draft: undefined },
    { saved_draft: { ...p.saved_draft, revision: 5 } },
  ]) {
    await assert.rejects(
      drafts.reviewDraft(async () => ({ ...p, ...key }), p, 4),
      /重新扫描/,
    )
  }
})
test('即时预览按最近一次实际变动定位实例，保留当前名称、类型与关系两端', () => {
  const p = scan()
  const renamed = adjustDraft(p, 'south', '把客服改名为售后中心').report
  const typed = adjustDraft(renamed, 'south', '把售后中心的类型改为工单管理').report
  const removed = changes(p)
  const live = (previous, current, scope = '') => drafts.liveDraftChanges(p, previous, current, scope)
  assert.deepEqual(live(p, p), [])
  assert.deepEqual(live(p, renamed, 'north'), [])
  assert.deepEqual(live(p, renamed), [
    { app: renamed.systems[2], peers: [renamed.systems[3]], removed: [] },
  ])
  assert.deepEqual(live(renamed, typed), [
    { app: typed.systems[2], peers: [typed.systems[3]], removed: [] },
  ])
  const rows = live(typed, removed)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].app.name, '售后中心')
  assert.equal(rows[0].app.manual_type, '工单管理')
  assert.deepEqual(rows[0].peers, [])
  assert.deepEqual(rows[0].removed, [removed.systems[3]])
  assert.deepEqual(live(p, removed), rows)
})

function change(scan, edits, scope, command) {
  const current = edits.at(-1)?.report ?? scan
  const result = adjustDraft(current, scope, command, '', scan)
  assert.equal(result.ok, true, result.message)
  return [...edits, { request: command, report: result.report }]
}

test('切到没有操作的分区，记录和预览不借用别区的最后一步，撤销与恢复均不改草稿', () => {
  const scan = preview()
  const edits = change(scan, [], 'south', '把客服改名为售后中心')
  const view = drafts.draftHistory(scan, edits, 'north')
  assert.deepEqual(view.visible, [])
  assert.equal(view.restore(false), edits)
  assert.equal(view.restore(true), edits)
  assert.deepEqual(drafts.draftHistory(scan, edits, '').restore(false), [])
})

test('分区交错改名、改类型、移关联，按当前实例撤销并保留别区原顺序和依据', () => {
  const scan = preview()
  let edits = change(scan, [], 'south', '把客服改名为售后中心')
  edits = change(scan, edits, 'north', '把客服改名为北区坐席')
  edits = change(scan, edits, 'south', '把售后中心的类型改为工单管理')
  edits = change(scan, edits, 'north', '取消北区坐席和质检的关联')
  edits = change(scan, edits, 'south', '取消售后中心和质检的关联')
  const copy = structuredClone(edits)
  const north = drafts.draftHistory(scan, edits, 'north')
  assert.deepEqual(north.visible, [edits[1], edits[3]])
  assert.equal(north.previous, edits[2].report)
  const undone = north.restore(false)
  assert.deepEqual(
    undone.map((x) => x.request),
    [edits[0], edits[1], edits[2], edits[4]].map((x) => x.request),
  )
  assert.deepEqual(undone.at(-1).report.candidates, [scan.candidates[0]])
  const reset = north.restore(true)
  assert.deepEqual(
    reset.map((x) => x.request),
    [edits[0], edits[2], edits[4]].map((x) => x.request),
  )
  assert.deepEqual(reset.at(-1).report.systems.slice(0, 2), scan.systems.slice(0, 2))
  assert.deepEqual(reset.at(-1).report.systems.slice(2), edits.at(-1).report.systems.slice(2))
  assert.deepEqual(
    drafts.draftHistory(scan, reset, '').restore(false).at(-1).report.candidates,
    scan.candidates,
  )
  assert.deepEqual(drafts.draftHistory(scan, reset, '').restore(true), [])
  assert.deepEqual(edits, copy)
})

test('一次载入两个分区后可单独恢复，下一次保存前仍指出将移除的已存调整', () => {
  const scan = preview()
  let edits = change(scan, [], 'north', '把客服改名为北区坐席')
  edits = change(scan, edits, 'south', '把客服改名为售后中心')
  edits = change(scan, edits, 'south', '取消售后中心和质检的关联')
  const saved = edits.at(-1).report
  const loaded = [{ request: '载入个人草稿', report: saved }]
  const partial = drafts.draftHistory(scan, loaded, 'south').restore(false)
  assert.equal(partial.length, 1)
  assert.deepEqual(partial[0].report, edits[0].report)
  assert.deepEqual(drafts.draftHistory(scan, partial, 'north').restore(false), [])
  assert.deepEqual(drafts.draftHistory(scan, loaded, '').restore(false), [])
  const lost = drafts.revertedDraftChanges(scan, saved, partial[0].report)
  assert.deepEqual(
    lost.map((x) => [x.instanceId, x.kind]),
    [
      ['south', 'name'],
      ['south', 'removed'],
    ],
  )
  assert.deepEqual(drafts.revertedDraftChanges(scan, saved, saved), [])
  assert.deepEqual(drafts.revertedDraftChanges(scan, null, saved), [])
})

test('同版不可读草稿只允许当前版本显式重建，回读后继续保存不再重建', async () => {
  const p = scan()
  p.saved_draft = { revision: 1, model_version: p.model_version }
  const state = drafts.savedDraft(p)
  assert.equal(state.invalid, true)
  assert.equal(state.repairable, true)
  assert.equal(state.revision, 1)
  for (const change of [
    { complete: false },
    { saved_draft: { ...p.saved_draft, patch: null } },
    { saved_draft: { ...p.saved_draft, patch: {} } },
    { saved_draft: { ...p.saved_draft, revision: 0 } },
    { saved_draft: { ...p.saved_draft, model_version: '222222222222' } },
  ])
    assert.ok(!drafts.savedDraft({ ...p, ...change }).repairable)
  const replies = []
  let saved
  const api = async (path, { body }) => {
    if (path.endsWith('/drafts')) {
      replies.push(body)
      saved = { revision: body.base_revision + 1, model_version: p.model_version, patch: body.patch }
    }
    return { ...p, saved_draft: saved }
  }
  const first = await drafts.saveDraft(api, p, changes(p), 1)
  assert.equal(replies[0].repair_unverified, true)
  assert.equal(first.revision, 2)
  const next = adjustDraft(first.report, 'south', '把售后中心改名为服务中心')
  assert.ok(next.ok)
  const second = await drafts.saveDraft(api, p, next.report, 2)
  assert.equal(second.revision, 3)
  assert.ok(!Object.hasOwn(replies[1], 'repair_unverified'))
})

test('目录响应返回后核对当前租户、本人、完整接入和会话状态', async () => {
  const { confirmModelReader } = await import('../../web/session-sync.js')
  const user = { id: 'reader', tenant: 'jc', role: 'fde', mode: 'full' }
  const { signal } = new AbortController()
  const reader =
    (changes, view = 'current') =>
    async (path, options) => {
      assert.equal(path, '/api/session')
      assert.equal(options.signal, signal)
      return { view, user: { ...user, ...changes } }
    }
  await confirmModelReader(reader({}), user, signal)
  for (const change of [
    { id: 'different' },
    { role: 'fde_summary' },
    { tenant: 'hl' },
    { mode: 'io' },
    { is_agent: true },
  ]) {
    await assert.rejects(confirmModelReader(reader(change), user, signal), { status: 403 })
  }
  await assert.rejects(confirmModelReader(reader({}, ''), user, signal), { status: 403 })
  for (const status of [401, 403, 409, 503]) {
    await assert.rejects(
      confirmModelReader(
        async () => {
          throw Object.assign(Error(), { status })
        },
        user,
        signal,
      ),
      { status: status === 409 ? 403 : status },
    )
  }
  const control = new AbortController()
  await assert.rejects(
    confirmModelReader(
      async () => {
        control.abort()
        return { view: 'current', user }
      },
      user,
      control.signal,
    ),
    { name: 'AbortError' },
  )
})
