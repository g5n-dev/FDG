import {
  e,
  enc,
  head,
  tag,
  button,
  badge,
  link,
  href,
  metrics,
  grid,
  input,
  number,
  select,
  notice,
  timeline,
} from './delivery-ui.js'

const meanings = [
  ['success', '完成'],
  ['failure', '失败'],
  ['pending', '待定'],
]
const label = Object.fromEntries(meanings)
const pair = (code = '', value = 'success') =>
  `<div class="dl-input-row" data-code>${input('code', '状态代码', code)}${select('value', '本租户含义', meanings, value)}${button('remove', '移除', 'ghost')}</div>`
const example = (
  x,
) => `<div class="dl-input-row" data-example>${input('id', '用例编号', x.id)}${input('code', '结果代码', x.code)}
  ${number('elapsed_hours', '已用小时', x.elapsed_hours, 0, 1e6)}${select('expected', '预期', meanings, x.expected)}${button('remove', '移除', 'ghost')}</div>`
const values = (node) =>
  Object.fromEntries(
    [...node.querySelectorAll('[name]')].map((f) => [f.name, f.type === 'number' ? +f.value : f.value]),
  )
const fields = {
  text: '文本',
  date: '日期',
  number: '数值',
  boolean: '布尔',
  enum: '枚举',
  unknown: '待确认',
  schema: '已声明结构',
}
const siteCard = (site) => {
  const c = site.coverage
  return `<section class="panel dl-stack">${head(site.product, '本租户结构 ' + site.fingerprint + ' · 草稿 v' + site.draft, href('mappings/new/' + enc(site.target), '新增业务口径', 'primary'))}
    ${site.needs_refresh ? notice('已授权的接口清单有变动，请在业务建模中核对并重新保存结构。受影响的口径暂停计入覆盖。', 'warn') : ''}
    ${metrics([
      ['页面', c.pages + ' / ' + c.allowed, '已读取 / 授权清单'],
      [
        '接口',
        c.declared == null ? '范围未知' : c.modeled + ' / ' + c.declared,
        c.declared == null ? '缺少当前有效接口清单' : '已建模 / 已声明',
      ],
      ['业务字段', c.confirmed + ' / ' + c.fields, '已确认 / 已识别'],
      ['验收用例', c.passed + ' / ' + c.examples, '有效通过 / 已登记'],
    ])}
    ${site.mappings.map((x) => `<div class="dl-line"><div>${href('mappings/' + enc(x.id), x.rule.name)} ${badge(x.state)}<small>${e(x.id)} · v${x.version} · 时限 ${x.rule.window_hours} 小时</small></div><div>${x.report.passed} / ${x.report.total} 通过　${href('mappings/' + enc(x.id), '核对', 'ghost')}</div></div>`).join('')}
    </section>`
}
export async function mappingPage(ctx) {
  const { get, main, parts, actions, root, safe, send, finish } = ctx
  const data = await get('/mappings')
  if (ctx.signal.aborted) return
  const [id, target] = parts
  if (!id) {
    main(`<section class="panel dl-stack">${head('业务口径与用例', '在本租户已授权并保存的结构上确认规则。相同结构仍需单独确认状态含义。', link('modeling', '业务建模'))}
      ${!data.sites.length ? notice('尚无可用的站点草稿。请先在业务建模中保存授权结构。未提供接口清单时，接口覆盖范围未知。') : ''}</section>${data.sites.map(siteCard).join('')}`)
    return
  }
  const site = data.sites.find((x) =>
    id === 'new' ? x.target === target : x.mappings.some((m) => m.id === id),
  )
  if (!site) return main(notice('当前授权下没有此结构，请返回业务口径核对。'))
  const saved = site.mappings.find((m) => m.id === id)
  const r = saved?.rule || {
    meanings: {},
    examples: [{ expected: 'success' }, { expected: 'failure' }],
    dependencies: [],
    window_hours: 24,
  }
  const history = saved ? await get('/mappings/' + enc(id)) : null
  if (ctx.signal.aborted) return
  const choices = [
    ['', '请选择本版字段'],
    ...site.features
      .filter((x) => x.kind === 'field' && x.type !== 'unknown')
      .map((x) => [x.key, x.label + ' · ' + fields[x.type]]),
  ]
  main(`<section class="panel dl-stack">
    ${head(saved ? r.name : '确认业务口径', site.product + ' · 结构 ' + site.fingerprint + ' · 草稿 v' + site.draft, href('mappings', '返回口径列表', 'ghost'))}
    ${
      saved
        ? `<div class="dl-tools">${badge(saved.state)} ${tag('映射 v' + saved.version)} <small>${e(saved.id)}</small></div>
      ${saved.state === 'stale' ? notice('依赖的字段或接口已变化。请核对新结构，提交后只复跑本映射关联的用例。', 'warn') : ''}
      ${saved.report.untested.length ? notice('尚未覆盖的状态码 ' + saved.report.untested.join('、'), 'warn') : ''}
      <div class="dl-rows">${saved.report.checks.map((x) => `<div class="dl-line"><b>${e(x.id)}</b><span>预期 ${label[x.expected]} · 实际 ${label[x.actual] || '未知'}</span>${badge(x.passed ? 'pass' : 'fail')}</div>`).join('')}</div>`
        : ''
    }
    </section>
    <form data-mapping class="dl-stack"><section class="panel dl-stack">
    ${grid(input('name', '口径名称', r.name), input('reference', '确认凭据编号', r.reference), number('window_hours', '完成时限（小时）', r.window_hours, 1, 1e6))}
    ${grid(select('primary', '稳定主键', choices, r.primary), select('result', '结果依据', choices, r.result), select('time', '事件时间', choices, r.time))}
    ${select(
      'time_format',
      '事件时间格式',
      [
        ['date', '日期或时间字段'],
        ['iso8601', 'ISO 8601 文本'],
        ['unix_s', 'Unix 秒数'],
        ['unix_ms', 'Unix 毫秒数'],
      ],
      r.time_format || 'date',
    )}
    <details><summary>附加字段、接口或对象依赖</summary>
      <div class="dl-checks">${site.features.map((x) => `<label><input type="checkbox" name="dependencies" value="${e(x.key)}" ${r.dependencies.includes(x.key) ? 'checked' : ''}> ${e(x.label)}</label>`).join('')}</div>
    </details></section>
    <section class="panel dl-stack">${head('本租户的状态字典', '仅登记状态码和含义，避免使用真实客户记录。', button('addCode', '＋ 增加状态'))}
    <div class="dl-stack" data-codes>${
      saved
        ? Object.entries(r.meanings)
            .map(([k, v]) => pair(k, v))
            .join('')
        : pair() + pair('', 'failure')
    }</div></section>
    <section class="panel dl-stack">${head('验收用例', '每个状态至少覆盖一次，包含完成和未完成的用例。超过时限的完成按失败判定。', button('addExample', '＋ 新用例'))}
    <div class="dl-stack" data-examples>${r.examples.map(example).join('')}</div></section>
    <div class="dl-save"><span>确认后记录新版本</span><button class="primary" type="submit">确认口径并复验</button></div></form>
    ${
      history
        ? `<section class="panel dl-stack"><h2>口径版本</h2>${history.versions
            .map(
              (
                v,
              ) => `<details><summary>v${v.version} · ${v.report.passed} / ${v.report.total} 通过 · ${e(v.rule.reference)}</summary>
    <p>${Object.entries(v.rule.meanings)
      .map(([k, x]) => e(k) + ' → ' + label[x])
      .join('　')}</p></details>`,
            )
            .join('')}${timeline(history.events, ctx.person)}</section>`
        : ''
    }`)
  const form = root.querySelector('[data-mapping]')
  actions.addCode = () => form.querySelector('[data-codes]').insertAdjacentHTML('beforeend', pair())
  actions.addExample = () =>
    form.querySelector('[data-examples]').insertAdjacentHTML('beforeend', example({}))
  form.onclick = (event) => {
    const b = event.target.closest('[data-dl=remove]')
    if (b) b.closest('.dl-input-row').remove()
  }
  form.onsubmit = (event) => {
    event.preventDefault()
    safe(async () => {
      const codes = [...form.querySelectorAll('[data-code]')].map(values)
      const meanings = Object.fromEntries(codes.map((x) => [x.code.trim(), x.value]))
      if (Object.keys(meanings).length !== codes.length || !codes.length)
        throw Error('请登记唯一的状态代码。')
      const examples = [...form.querySelectorAll('[data-example]')].map(values)
      if (examples.length < 2) throw Error('请至少提供两条正反用例。')
      const data = new FormData(form)
      const payload = Object.fromEntries(
        ['name', 'primary', 'result', 'time', 'time_format', 'reference'].map((k) => [k, data.get(k)]),
      )
      const result = await send('/mappings', {
        ...payload,
        target: site.target,
        binding: site.binding,
        draft: site.draft,
        previous: saved?.version || 0,
        id: saved?.id,
        window_hours: +data.get('window_hours'),
        dependencies: data.getAll('dependencies'),
        meanings,
        examples,
      })
      if (result) finish('本版口径和复验结果已保存', 'mappings/' + enc(result.id))
    }, event.submitter)
  }
}
