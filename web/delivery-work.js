import {
  e,
  enc,
  head,
  tag,
  notice,
  href,
  link,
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
  day,
} from './delivery-ui.js'

const kindNames = {
  approval: '失效审批',
  drift: '实验恢复',
  budget: '预算复核',
  scope: '目标确认',
  review: '调优复核',
  acceptance: '独立验收失败',
  evidence: '补齐证据',
  date: '日期继承',
  date_acceptance: '日期独立验收',
  observation: '实验观测',
  promotion: '改善提案',
  rollback: '回退复查',
  case: '原问题单复验',
  voice_metric: '语音指标',
  voice_failure: '语音评测执行',
  voice_sample: '配对补样',
  debug: '复调退化',
  mapping: '口径复验',
}
const labels = {
  assign: '调整经办人',
  reopen: '复开',
  dismiss: '驳回并留痕',
  observe: '继续观察',
  resolve: '确认解决',
  rerun: '新批次复验',
  watch: '补样后复验一次',
  authorize: '批准并冻结',
  deny: '驳回请求',
  cancel: '撤回申请',
  rebuild: '确认新快照',
}
const closed = (x) => ['linked', 'resolved', 'dismissed'].includes(x.status)
const at = (key, label) => input(key, label, '', 'datetime-local', 'required step="1"')
const iso = (value) => new Date(value).toISOString()

function links(ctx, x) {
  const p = x.payload,
    rid = enc(x.origin),
    fde = ctx.user.role === 'fde',
    items = []
  if (x.source === 'optimization') {
    if (['promotion', 'rollback'].includes(x.kind))
      items.push(href('proposal/' + rid, '处置提案与回执', 'primary'))
    if (['date', 'date_acceptance'].includes(x.kind) && ctx.user.mode === 'full')
      items.push(href('date/' + rid, '日期继承复验', 'primary'))
    if (p.issue) items.push(link('cases/' + enc(p.issue.id), '问题单 v' + p.issue.version))
    if (fde && p.successor) items.push(link('optimization/' + enc(p.successor), '后继任务'))
    if (fde) items.push(link('optimization/' + rid, '原始快照'))
    if (
      ['promotion', 'rollback', 'approval', 'drift', 'observation'].includes(x.kind) &&
      ctx.user.role !== 'auditor'
    )
      items.push(link('experiments/' + rid, '查看实验'))
  }
  if (x.source === 'voice' && ctx.automationEnabled)
    items.push(link('voice/' + enc(p.project) + '/' + p.version + '/assessments', '原项目评测'))
  if (x.source === 'debug')
    items.push(
      link(
        'connections/debug?tenant=' +
          enc(ctx.user.tenant) +
          '&target=' +
          enc(p.target) +
          '&run=' +
          enc(x.current),
        '回读通用调试报告',
      ),
    )
  if (x.source === 'mapping') items.push(href('mappings/' + rid, '复核映射', 'primary'))
  return items.join('')
}

function list(ctx, items) {
  const { main, root, parts, person, user } = ctx
  const active = items.filter((x) => !closed(x))
  ctx.actions.recheck = async () => {
    await ctx.send('/work/recheck', {})
    ctx.finish('已核对当前租户的待审批计划')
  }
  const types = Array.from(new Set(items.map((x) => x.kind)))
  main(`<section class="panel dl-stack">
    ${head(parts.length ? '来源关联待办' : '复验与审批待办', '内部任务按来源和版本关联。只有原问题单的正式评测可以支持结单。', (parts.length ? href('work', '全部待办', 'ghost') : '') + (user.role === 'fde' ? button('recheck', '核对失效审批') : ''))}
    ${metrics([
      ['未结事项', active.length, '含等待授权和外部确认'],
      ['已逾期', active.filter((x) => x.overdue).length, '按任务期限计算'],
      [
        '待复核',
        active.filter((x) => ['verify', 'authorization'].includes(x.status)).length,
        '核对报告及授权范围',
      ],
      ['已处理', items.length - active.length, '保留历史和后继记录'],
    ])}
    <div class="dl-filters">${select('kind', '业务来源', [['', '全部类型'], ...types.map((x) => [x, kindNames[x]])], '', 'data-kind')}
    ${select(
      'view',
      '待办范围',
      [
        ['active', '全部未结'],
        ['mine', '由我经办'],
        ['late', '已逾期'],
        ['done', '已处理'],
        ['all', '全部记录'],
      ],
      active.length ? 'active' : 'all',
      'data-view',
    )}
    ${input('q', '查找依据', '', 'search', 'placeholder="来源编号、原因或经办人" data-query')}</div>
    <div class="dl-rows" data-work-list></div></section>`)
  const filter = () => {
    const kind = root.querySelector('[data-kind]').value,
      view = root.querySelector('[data-view]').value
    const q = root.querySelector('[data-query]').value.trim().toLowerCase()
    const visible = items.filter(
      (x) =>
        (!kind || x.kind === kind) &&
        (view === 'all' ||
          (view === 'done'
            ? closed(x)
            : !closed(x) &&
              (view === 'active' ||
                (view === 'late' && x.overdue) ||
                (view === 'mine' && user.id === x.owner)))) &&
        [x.id, x.origin, x.current, x.reason, person(x.owner)].join(' ').toLowerCase().includes(q),
    )
    root.querySelector('[data-work-list]').innerHTML =
      visible
        .map(
          (x) => `<div class="dl-work-row">
      <div>${tag(kindNames[x.kind] || x.kind)}<small>${badge(x.status)}</small></div>
      <div>${href('work/item/' + enc(x.id), x.reason)}<small>${e(x.current)} · 第 ${x.revision} 版</small></div>
      <div>${e(person(x.owner))}<small>${e(x.due)} ${x.overdue ? tag('已逾期', 'bad') : ''}</small></div>
      ${href('work/item/' + enc(x.id), '查看', 'ghost')}</div>`,
        )
        .join('') || notice('当前筛选范围内没有待办。')
  }
  root.querySelector('.dl-filters').oninput = filter
  filter()
}

function rebuildForm(x) {
  const requests = x.run?.requests || []
  const choices = requests.filter((r) => r.local)
  return `<section class="panel dl-stack">
    ${head('核对后继快照', '重新读取来源、样本、金标和原问题单。增加额度、人工补证或失败重试须独立批准。')}
    <form data-rebuild class="dl-stack">
    ${
      x.kind === 'scope'
        ? select('objective', '调优目标', [
            ['reply.success.condition', '成功话术条件'],
            ['dialogue.date', '日期继承'],
          ])
        : ''
    }
    ${x.kind === 'budget' ? grid(number('max_replays', '回放额度（原 ' + x.run.budget + '）', x.run.budget, 1, 2000), number('max_rounds', '轮数上限', x.run.rounds, 1, 3)) : ''}
    ${requests.length ? `<ul>${requests.map((r) => `<li>${e(r.sample_id)} v${r.revision} · ${e(r.request_id)} · ${e(r.need)}</li>`).join('')}</ul>` : ''}
    ${
      choices.length
        ? `<details class="dl-box"><summary>登记本地样本的补充回执</summary>
      <p class="muted">按当前设备时区填写实际时间。回执必须在原回复时已可见。原始数据保留不变。</p>
      ${choices
        .map(
          (
            r,
            i,
          ) => `<fieldset data-proof="${i}"><legend><label><input type="checkbox" data-use> 补证 ${e(r.sample_id)}</label></legend>
        <div class="dl-stack" hidden>${input('reference', '回执编号')}${grid(at('occurred_at', '发生时间'), at('visible_at', '可见时间'), at('replied_at', '原回复时间'))}
        ${grid(
          select('status', '回执状态', [
            ['', '请选择'],
            ['CONFIRMED', '已确认'],
            ['PENDING', '待确认'],
            ['REJECTED', '已拒绝'],
          ]),
          select('claim', '原话是否宣称成功', [
            ['', '请核对原文'],
            ['no', '否'],
            ['yes', '是'],
          ]),
        )}</div></fieldset>`,
        )
        .join('')}</details>`
        : ''
    }
    ${requests.some((x) => !x.local) ? textarea('sample_ids', '新导入的完整样本 ID（逗号分隔，须保留原请求集合）', '', 'rows="2"') : ''}
    ${note()}<div><button type="submit">预览新快照</button></div>
    </form><div data-preview></div></section>`
}

function prepare(ctx, x, perform) {
  const form = ctx.root.querySelector('[data-rebuild]')
  if (!form) return
  let latest = null
  const place = ctx.root.querySelector('[data-preview]')
  const sync = () => {
    latest = null
    place.replaceChildren()
    form.querySelectorAll('[data-proof]').forEach((group) => {
      const panel = group.querySelector('div')
      panel.hidden = !group.querySelector('[data-use]').checked
      panel.querySelectorAll('input,select').forEach((el) => (el.disabled = panel.hidden))
    })
  }
  form.oninput = sync
  sync()
  form.onsubmit = (event) => {
    event.preventDefault()
    ctx.safe(async () => {
      const fields = Object.fromEntries(new FormData(form))
      const adjustment = {}
      for (const k of ['max_replays', 'max_rounds']) if (fields[k]) adjustment[k] = Number(fields[k])
      if (fields.objective) adjustment.objective = fields.objective
      if (fields.sample_ids) adjustment.sample_ids = fields.sample_ids.split(/[,，\s]+/).filter(Boolean)
      const choices = (x.run?.requests || []).filter((r) => r.local)
      const supplements = []
      form.querySelectorAll('[data-proof]').forEach((group) => {
        if (!group.querySelector('[data-use]').checked) return
        const { sample_id, request_id, revision } = choices[+group.dataset.proof]
        const values = Object.fromEntries([...group.querySelectorAll('[name]')].map((f) => [f.name, f.value]))
        for (const k of ['occurred_at', 'visible_at', 'replied_at']) values[k] = iso(values[k])
        supplements.push({ sample_id, request_id, revision, ...values, claim: values.claim === 'yes' })
      })
      if (supplements.length) adjustment.supplements = supplements
      form.inert = true
      try {
        const v = await ctx.api('/api/delivery/work/' + enc(x.id) + '/preview', {
          method: 'POST',
          body: adjustment,
        })
        latest = { adjustment, confirmation: v.confirmation, note: fields.note }
        place.innerHTML = `<div class="dl-notice"><b>${v.samples} 条样本 · 可判 ${v.known} · 缺证 ${v.missing}</b>
          <p>回放额度 ${v.max_replays} 条 · 最多 ${v.max_rounds} 轮 · ${v.changed ? '来源或版本有变化' : '沿用已核实依据'} ${v.issue ? ' · 问题单 v' + v.issue.version : ''}</p>
          <small>${e(v.scope.flat().join(' / '))} · ${e(v.confirmation.slice(0, 12))}</small>
          ${button('confirmBuild', v.requires_review ? '提交独立核准' : '确认并冻结新任务', 'primary')}</div>`
      } finally {
        form.inert = false
      }
    }, event.submitter)
  }
  ctx.actions.confirmBuild = async () => {
    if (!latest) throw Error('请重新核对。')
    await perform('rebuild', latest)
  }
}

export async function workPage(ctx) {
  const { parts, queue, main, actions, user, index, dialog, get, send, finish, person } = ctx
  if (parts[0] !== 'item')
    return list(
      ctx,
      parts[0]
        ? queue.items.filter((x) =>
            [x.origin, x.current, x.payload.target, x.payload.project].includes(parts[0]),
          )
        : queue.items,
    )
  const x = await get('/work/' + enc(parts[1]))
  if (ctx.signal.aborted) return
  const p = x.payload,
    buttons = [],
    own = x.owner === user.id,
    fde = user.role === 'fde'
  const editable = fde && !['promotion', 'rollback', 'date_acceptance'].includes(x.kind)
  const normal = editable && !closed(x) && !['authorization', 'running'].includes(x.status)
  const add = (id, style) => buttons.push(button(id, labels[id], style))
  if (normal) {
    if (!['debug', 'mapping'].includes(x.source)) add('assign')
    if (own) {
      if (x.status === 'verify') add('resolve', 'primary')
      if (x.source === 'voice') add('rerun')
      if (x.source === 'voice' && ['open', 'observing'].includes(x.status)) add('watch')
      add('observe')
      add('dismiss', 'ghost')
    }
  }
  if (editable && ['resolved', 'dismissed'].includes(x.status)) add('reopen')
  if (editable && own && x.status === 'authorization') add('cancel')
  if (user.role === 'approver' && x.status === 'authorization') {
    add('authorize', 'primary')
    add('deny')
  }
  const rebuild = normal && own && x.source === 'optimization' && !['case'].includes(x.kind)
  main(`<section class="panel dl-stack">
    ${head(kindNames[x.kind] || x.kind, x.id, href('work', '返回待办', 'ghost'))}
    <div class="dl-tools">${badge(x.status)}${x.overdue ? tag('逾期', 'bad') : ''}${p.proposal ? badge(p.proposal) : ''}</div><h2>${e(x.reason)}</h2>
    <div class="dl-meta"><span>经办人 <b>${e(person(x.owner))}</b></span><span>复核期限 <b>${e(x.due)}</b></span><span>最新进展 <b>${when(x.updated_at)}</b></span></div>
    <div class="dl-box"><p>首次依据 · ${e(x.origin)}</p><p>当前依据 · ${e(x.current)}</p>
    ${x.run ? `<p>${e(x.run.name)} · v${x.run.version}</p>` : ''}
    ${p.next ? `<p>后继评测 · ${e(p.next)}</p>` : ''}
    ${p.metric ? `<p>${e(p.metric)} · 配对 ${p.matched} · 变化 ${format(p.delta)} · ${p.gate === 'failed' ? '未达标' : p.gate === 'passed' ? '达标' : '待核实'}</p>` : ''}
    ${p.metric && p.left_total != null && p.right_total != null ? `<small>基线可判 ${e(p.left_known)} / ${e(p.left_total)} · 候选可判 ${e(p.right_known)} / ${e(p.right_total)} · 变化仅统计配对用例</small>` : ''}
    ${x.case_id != null ? `<p>受影响用例 ${e(x.case_id)} · 版本 ${e(p.version)}</p>` : ''}
    ${p.cases ? `<p>受影响用例 · ${p.cases.map(e).join('、')}</p>` : ''}
    ${p.requested ? `<p>申请 ${p.requested.max_replays} 条回放 · ${p.requested.max_rounds} 轮 · ${p.requested.samples} 条样本 · ${p.requested.missing} 项缺证</p>` : ''}
    ${(p.supplements || []).map((s) => `<p>补充回执 ${e(s.reference)} · ${e(s.status)} · 原回复${s.claim ? '宣称' : '未宣称'}成功</p><small>发生 ${when(s.occurred_at)} · 可见 ${when(s.visible_at)} · 回复 ${when(s.replied_at)}</small>`).join('')}
    </div><div class="dl-tools">${links(ctx, x)}</div><div class="dl-tools">${buttons.join('')}</div>
    </section>${rebuild ? rebuildForm(x) : ''}
    ${x.events ? `<section class="panel"><h2>历次处理</h2>${timeline(x.events, (actor) => actor === 'system' ? '系统' : person(actor))}</section>` : ''}`)
  async function perform(action, data) {
    const result = await send('/work/' + enc(x.id), { revision: x.revision, action, ...data })
    finish(result?.successor ? '已生成关联新任务' : '待办已更新', user.role === 'approver' ? 'work' : null)
  }
  for (const [key, label] of Object.entries(labels)) {
    actions[key] = () => {
      const assign = key === 'assign'
      dialog(
        label,
        `${
          assign
            ? select(
                'owner',
                '经办人',
                index.members.filter((m) => m.role === 'fde').map((m) => [m.id, m.name]),
                x.owner,
              )
            : ''
        }
      ${assign || key === 'observe' || key === 'reopen' ? input('due', '复核日期', day(index.today, 3), 'date', 'required') : ''}
      ${key === 'watch' ? notice('补样改变本工作流选数且两侧均可评时，只发起一次新批次。转派后须重新授权。原报告保留。') : ''}
      ${note()}`,
        (values) => perform(key, values),
        label,
      )
    }
  }
  prepare(ctx, x, perform)
}

const proposalActions = {
  adopt: '采纳提案',
  reject: '驳回提案',
  defer: '搁置到期复查',
  withdraw: '撤销提案',
  receipt: '登记外部生效回执',
  verify: '复算观察结果',
  rollback: '登记回退回执',
  confirm_rollback: '核实外部回退',
}
function group(key, title) {
  return `<fieldset><legend>${title}</legend>${grid(
    ...[
      ['total', '请求总量'],
      ['users', '可判独立用户'],
      ['known', '可判请求'],
      ['errors', '误报数'],
      ['lost', '丢失正确确认'],
    ].map(([k, n]) => number(key + '_' + k, n, '', ['total', 'known', 'users'].includes(k) ? 1 : 0)),
  )}</fieldset>`
}
export async function proposalPage(ctx) {
  const { parts, get, main, actions, user, dialog, send, finish, person, index } = ctx
  const rid = parts[0],
    url = '/proposals/' + enc(rid)
  const p = await get(url)
  const trial = p.source === 'generated'
  const msg = trial
    ? '仅含本地模拟数据，采纳后仅记录为演练方案。'
    : '隔离目标已恢复。这里只登记和复核外部授权与回执，未连接生产发布系统。'
  main(`<section class="panel dl-stack">
    ${head('改善提案', rid, href('work', '返回复验待办', 'ghost'))}
    <div class="dl-tools">${badge(p.status)}${tag(trial ? '本地演练' : p.source === 'imported' ? '逐笔导入' : '来源待核实')}${p.overdue ? tag('到期复查', 'warn') : ''}</div>
    ${notice(p.valid ? msg : '实验依据或原问题单已变化，暂停采纳和复算。原回执保留。', p.valid ? '' : 'warn')}
    <div class="dl-meta">${p.approver ? `<span>审批人 <b>${e(person(p.approver))}</b></span>` : ''}
    ${p.due ? `<span>核对日期 <b>${e(p.due)}</b></span>` : ''}
    ${p.version ? `<span>外部版本 <b>${e(p.version)}</b></span><span>授权编号 <b>${e(p.external_approval)}</b></span><span>生效回执 <b>${e(p.reference)}</b></span>` : ''}
    ${p.rollback ? `<span>回退版本 <b>${e(p.restored_version)}</b></span><span>回退回执 <b>${e(p.rollback)}</b></span>` : ''}
    </div>
    ${p.matures ? notice('观察窗 ' + when(p.started) + ' 至 ' + when(p.matures) + (p.mature ? ' · 已到复算时间' : ' · 尚未到期')) : ''}
    <div class="dl-tools">${p.actions.map((a, i) => button(a, proposalActions[a], i === 0 ? 'primary' : '')).join('')}
    ${user.role !== 'auditor' ? link('experiments/' + enc(rid), '查看实验依据') : ''}</div>
    </section><section class="panel"><h2>处置记录</h2>${timeline(p.events, person)}
    ${p.events
      .filter((x) => x.action === 'verify')
      .map((x) => {
        const { control: a, treatment: b } = x.detail
        return notice(
          when(x.at) +
            ' · 对照误报 ' +
            a.errors +
            '/' +
            a.known +
            ' · 候选误报 ' +
            b.errors +
            '/' +
            b.known +
            ' · ' +
            status[x.detail.status],
        )
      })
      .join('')}</section>`)
  for (const action of p.actions) {
    actions[action] = () => {
      const name = proposalActions[action]
      const fields = {
        adopt: trial ? notice(msg) : number('hours', '独立观察窗（小时）', 24, 1, 8760),
        defer: input('due', '到期核对日期', day(index.today, 7), 'date', 'required'),
        receipt:
          input('external_approval', '外部审批编号') +
          input('version', '实际生效版本') +
          input('reference', '生效回执编号') +
          at('at', '外部生效时间'),
        verify:
          input('reference', '独立复算报告编号') +
          at('at', '观察截止时间') +
          group('control', '同期对照') +
          group('treatment', '候选'),
        rollback:
          input('version', '恢复到的版本') + input('reference', '回退回执编号') + at('at', '回退发生时间'),
      }
      dialog(
        name,
        (fields[action] || '') + note(),
        async (values) => {
          const data = { ...values, action, revision: p.revision }
          if (data.hours) data.hours = +data.hours
          if (data.at) data.at = iso(data.at)
          if (action === 'verify') {
            data.version = p.version
            for (const key of ['control', 'treatment']) {
              data[key] = {}
              for (const k of ['total', 'known', 'users', 'errors', 'lost']) {
                data[key][k] = Number(values[key + '_' + k])
                delete data[key + '_' + k]
              }
            }
          }
          await send(url, data)
          finish('处置回执已登记')
        },
        name,
      )
    }
  }
}

export async function datePage(ctx) {
  const { parts, get, main, actions, user, dialog, send, finish, person } = ctx
  const rid = parts[0],
    url = '/dates/' + enc(rid)
  const p = await get(url)
  const fde = user.role === 'fde',
    r = p.report,
    canReview = user.role === 'approver' && p.status === 'pending'
  const canSubmit = fde && p.valid && !['pending', 'accepted'].includes(p.status)
  main(`<section class="panel dl-stack">${head('日期与时刻继承', rid, href('work', '返回复验待办', 'ghost'))}
    <div class="dl-tools">${badge(p.status)}${tag(p.executor)}${p.config ? tag('修订 ' + p.config.version) : ''}</div>
    ${notice(p.valid ? '仅按用户当轮及以前的信息回放。日期修订单独验收，不会修改会话、金标或业务状态。' : '原检查点、规则或依据已变化，请重新建立快照。', p.valid ? '' : 'warn')}
    ${
      r
        ? metrics([
            ['检查点', r.total, '按原轮次和字段比对'],
            ['已修复', r.fixed, '原失败点转为正确'],
            ['退化', r.regressed, '原正确点未保留'],
            ['缺证', r.unknown, '无法确定的时点'],
          ])
        : ''
    }
    ${p.gate ? notice('专用验收 ' + p.gate.revision + ' · ' + p.gate.total + ' 组场景 · ' + (p.gate.passed ? '通过' : '未通过')) : ''}
    ${r?.checks ? `<div class="dl-rows">${r.checks.map((x) => `<div class="dl-line"><div><b>${e(x.sample_id)} · 第 ${x.turn} 轮 · ${e(x.stage)}</b><small>${e(x.field)} · 金标 v${x.gold_version} · 规则 v${x.rule_revision}</small></div><div>${badge(x.result)} → ${badge(x.after)}　${e(x.proposed || '缺参')}</div></div>`).join('')}</div>` : ''}
    <div class="dl-tools">
    ${canSubmit ? button('submit', '提交修订并回放', 'primary') : ''}
    ${fde && p.actor === user.id && p.status !== 'withdrawn' ? button('withdraw', '撤回修订') : ''}
    ${canReview ? (p.valid ? button('accept', '执行日期独立验收', 'primary') : '') + button('reject', '驳回修订') : ''}
    ${fde ? link('optimization/' + enc(rid), '原始断言与诊断') : ''}
    </div>
    </section><section class="panel"><h2>修订记录</h2>${timeline(p.events, person)}</section>`)
  for (const [action, label] of Object.entries({
    submit: '提交日期修订',
    accept: '执行日期验收',
    reject: '退回修订',
    withdraw: '撤回修订',
  })) {
    actions[action] = () => {
      const form =
        action === 'submit'
          ? input('version', '修订版号') +
            select(
              'acceptance',
              '专用验收配置',
              [
                ['', '仅回放，保留交接状态'],
                [p.acceptance, '日期边界验收 · ' + p.acceptance],
              ],
              '',
              '',
            ) +
            input(
              'anchor',
              '相对日期的对话时点（可选，须带时区）',
              '',
              'text',
              'placeholder="2026-12-01T10:00:00+08:00" maxlength="64"',
            ) +
            input('timezone', '业务时区（可选）', '', 'text', 'placeholder="Asia/Shanghai" maxlength="64"') +
            '<small>相对日期缺少时点或时区时保留待核实。每份修订只使用同一会话的时点。</small>'
          : ''
      dialog(
        label,
        form + note(),
        async (values) => {
          for (const k of ['acceptance', 'anchor', 'timezone']) if (!values[k]) delete values[k]
          await send(url, { action, revision: p.revision, ...values })
          finish('日期修订回执已登记')
        },
        label,
      )
    }
  }
}
