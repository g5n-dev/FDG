import { badge, button, e, enc, head, href, metrics, meter, path, tag, notice } from './delivery-ui.js'
import { contractPage, editContract } from './delivery-contracts.js'
import { workPage, proposalPage, datePage } from './delivery-work.js'
import { mappingPage } from './delivery-mappings.js'

const base = '/api/delivery'
export const pageLabels = {
  home: '进度总览',
  contracts: '合同管理',
  tasks: '任务建模',
  work: '复验待办',
  mappings: '业务口径',
}
const selectedPage = {
  contract: 'contracts',
  edit: 'contracts',
  evaluate: 'contracts',
  new: 'contracts',
  revise: 'contracts',
  proposal: 'work',
  date: 'work',
}
export const currentPage = (route) => (Object.hasOwn(selectedPage, route) ? selectedPage[route] : route)
const done = new Set(['linked', 'resolved', 'dismissed'])
const stage = (c) => (c.state === 'active' ? c.progress.status : c.state)

function overview(ctx) {
  const { index, user, queue, root, route } = ctx
  const { contracts } = index,
    isFde = user.role === 'fde'
  const active = contracts.filter((c) => c.state === 'active')
  const drafts = contracts.filter((c) => c.state === 'draft')
  const signed = active.filter((c) => c.progress.fulfilled).length
  const overdue = active.reduce((n, c) => n + c.progress.overdue, 0)
  const pending = active.reduce((n, c) => n + c.mine, 0)
  const current = contracts.filter((c) => ['active', 'draft'].includes(c.state))
  const mode = route === 'home' ? '交付进度' : pageLabels[route]
  const fresh = isFde ? href('new', '＋ 新建合同', 'primary') : ''
  const empty = `<div class="dl-empty"><svg width="54" height="54" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="7" y="4" width="29" height="38" rx="4"/><path d="M14 14h14m-14 7h11m-11 7h6"/><circle cx="34" cy="33" r="10" fill="var(--surface,#fff)"/><path d="m29 33 3 3 6-6"/></svg>
    <h2>${isFde ? '从第一份交付合同开始' : '暂无可查看的交付合同'}</h2>
    <p>${isFde ? '登记客户、考核期和验收条款，生成六项可编辑的交付任务。' : '合同负责人登记项目后，可在此核对进度和验收记录。'}</p>
    ${fresh}</div>`
  const list = route === 'contracts' ? contracts : current
  const attention = queue.items.filter((x) => !done.has(x.status)).slice(0, 4)
  ctx.main(`${
    route === 'home'
      ? metrics([
          ['生效合同', active.length, '另有 ' + drafts.length + ' 份草案'],
          ['我的下一步', pending, '当前可提交或待我验收的任务'],
          ['逾期任务', overdue, '按上海时间统计 · ' + index.today],
          ['签收已核验', signed, '仅统计正式生效版本'],
        ])
      : ''
  }
    <section class="panel dl-stack">
    ${head(mode, route === 'tasks' ? '从合同草案编辑任务依赖、责任人、交付物和验收权重。' : route === 'contracts' ? '项目可关联多份合同，历史版本保留原交付凭据。' : '按每份合同的当前版本计算，验收权重在启用后冻结。', list.length ? fresh : '')}
    ${
      list.length
        ? `<div class="dl-filters"><input type="search" placeholder="搜索合同编号、客户或项目" aria-label="搜索合同" data-search>
      <select data-filter aria-label="合同状态">${[
        ['', '全部状态'],
        ['active', '已生效'],
        ['draft', '草稿'],
        ['mine', '我的下一步'],
        ['late', '有逾期'],
        ...(route === 'contracts'
          ? [
              ['archived', '已归档'],
              ['discarded', '已废弃'],
            ]
          : []),
      ]
        .map(([v, l]) => `<option value="${v}">${l}</option>`)
        .join('')}</select></div>
      <div class="dl-contracts" data-contracts></div>`
        : empty
    }</section>
    ${
      route === 'home' && attention.length
        ? `<section class="panel dl-stack">${head('优先复核', '未结事项按期限排列，来源记录独立保留。', href('work', '查看全部 ' + queue.open + ' 项'))}
    ${attention.map((x) => `<div class="dl-line">${badge(x.status)}<div>${href('work/item/' + enc(x.id), x.reason)}<small>${e(ctx.person(x.owner))} · ${e(x.due)}</small></div>${x.overdue ? tag('已逾期', 'bad') : ''}</div>`).join('')}</section>`
        : ''
    }`)
  if (!list.length) return
  function filter() {
    const query = root.querySelector('[data-search]').value.trim().toLocaleLowerCase(),
      state = root.querySelector('[data-filter]').value
    const rows = list.filter(
      (c) =>
        [c.title, c.number, c.customer, c.project].join(' ').toLocaleLowerCase().includes(query) &&
        (!state ||
          c.state === state ||
          (state === 'mine' && c.mine) ||
          (state === 'late' && c.progress?.overdue)),
    )
    root.querySelector('[data-contracts]').innerHTML =
      rows
        .map((c) => {
          const p = c.progress
          const destination =
            route === 'tasks' && isFde && c.state === 'draft'
              ? 'edit/' + enc(c.id) + '/' + c.version
              : path(c)
          return `<article class="dl-contract">
        <div><div class="dl-tools">${badge(stage(c))}${c.demo ? tag('演练', 'warn') : ''}<small>${e(c.number)} · v${c.version}</small></div>
        <h3>${href(destination, c.title)}</h3><small>${e(c.customer)} · ${e(c.project)}</small></div>
        ${
          p
            ? `<div><div class="dl-between"><span>执行</span><b>${p.submitted} / ${p.total}</b></div>${meter(p.execution, 'blue')}</div>
        <div><div class="dl-between"><span>验收</span><b>${p.weight}%</b></div>${meter(p.weight)}</div>
        <div><strong>${c.unavailable ? '部分依据不可用' : c.metrics_passed + ' / ' + c.metrics_total + ' 项达标'}</strong><small>${p.overdue ? tag(p.overdue + ' 项逾期', 'bad') : c.mine ? tag('待我处理 ' + c.mine, 'warn') : '截至 ' + e(c.end)}</small></div>`
            : `<p class="muted dl-span">${e(c.start)} 至 ${e(c.end)} · ${e(ctx.person(c.owner))} 负责</p>`
        }
        <div>${href(destination, route === 'tasks' && isFde && c.state === 'draft' ? '编辑任务' : '查看详情', 'ghost')}</div></article>`
        })
        .join('') || notice('没有匹配的合同，请调整筛选条件。')
  }
  root.querySelector('[data-search]').oninput = filter
  root.querySelector('[data-filter]').onchange = filter
  filter()
}

export async function render(ctx) {
  const { api, root, user, signal, hash, go, refresh, toast } = ctx
  const [, tab = 'home', ...parts] = hash.split('/')
  const route = tab || 'home'
  const active = currentPage(route)
  const full = user.role === 'fde' && user.mode === 'full'
  const get = (path) => api(base + path)
  const [index, queue] = ctx.resources || (await Promise.all([get(''), get('/work')]))
  if (signal.aborted) return
  const person = (id) => index.members.find((x) => x.id === id)?.name || id
  const main = (body) => {
    if (signal.aborted) return
    if (ctx.resources) {
      root.innerHTML = `<div class="dl-stack"><div data-dl-error role="alert" class="err"></div>${body}</div>`
      return
    }
    root.innerHTML = `<div class="dl-root dl-stack"><header class="dl-between"><div>
      <h1>项目交付</h1><p class="muted">${e(user.tenant_name)}　/　${e(person(user.id))}</p></div>
      ${button('reload', '刷新进度', 'ghost')}</header>
      <nav class="dl-tabs" aria-label="交付工作台">${Object.entries(pageLabels)
        .filter(([key]) => key !== 'mappings' || full)
        .map(
          ([key, label]) =>
            `<a href="#delivery${key === 'home' ? '' : '/' + key}" ${key === active ? 'aria-current="page"' : ''}>${label}${key === 'work' && queue.open ? `<span>${queue.open}</span>` : ''}</a>`,
        )
        .join('')}</nav>
      <div data-dl-error role="alert" class="err"></div>${body}</div>`
  }
  const requests = new Map()
  async function send(path, body) {
    // Keep only a random operation ID and a digest for HTTP recovery. Never store a form.
    const key = JSON.stringify([user.tenant, user.id, path, body])
    let token = requests.get(key),
      slot
    if (crypto.subtle) {
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(key))
      slot =
        'fdg:delivery:' +
        Array.from(new Uint8Array(digest), (x) => x.toString(16).padStart(2, '0')).join('')
      try {
        token = token || sessionStorage.getItem(slot)
      } catch {}
    }
    token = token || crypto.randomUUID()
    requests.set(key, token)
    try {
      if (slot) sessionStorage.setItem(slot, token)
    } catch {}
    const result = await api(base + path, { method: 'POST', body: { ...body, operation: token } })
    if (signal.aborted) return
    requests.delete(key)
    try {
      if (slot) sessionStorage.removeItem(slot)
    } catch {}
    return result
  }
  const actions = { reload: () => refresh() }
  function finish(message, destination) {
    if (signal.aborted) return
    toast(message)
    if (destination && hash !== 'delivery/' + destination) go('delivery/' + destination)
    else refresh()
  }
  let busy = false
  async function safe(run, trigger) {
    if (busy || signal.aborted) return
    busy = true
    const banner = root.querySelector('[data-dl-error]')
    if (banner) banner.textContent = ''
    if (trigger) trigger.disabled = true
    try {
      await run()
    } catch (err) {
      if (!signal.aborted && banner) {
        banner.textContent = err.message || '未收到回执，请刷新后核对。'
        banner.scrollIntoView({ block: 'nearest' })
      }
    } finally {
      busy = false
      if (trigger) trigger.disabled = false
    }
  }
  root.onclick = (ev) => {
    const button = ev.target.closest('button[data-dl]')
    if (!button) return
    const [key, ...args] = button.dataset.dl.split(':')
    if (Object.hasOwn(actions, key)) safe(() => actions[key](...args), button)
  }
  const page = {
    ...ctx,
    route,
    parts: parts.map(decodeURIComponent),
    index,
    queue,
    person,
    get,
    main,
    actions,
    send,
    safe,
    finish,
  }
  if (['home', 'contracts', 'tasks'].includes(route)) return overview(page)
  if (['new', 'edit', 'revise'].includes(route) && user.role === 'fde') return editContract(page)
  if (route === 'contract' || (route === 'evaluate' && user.role === 'fde')) return contractPage(page)
  if (route === 'work') return workPage(page)
  if (route === 'proposal') return proposalPage(page)
  if (route === 'date') return datePage(page)
  if (route === 'mappings' && full) return mappingPage(page)
  main(notice('没有此页面的访问权限，请返回进度总览。'))
}
