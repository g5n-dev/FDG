import { badge, button, e, enc, head, href, metrics, meter, path, tag, notice } from './delivery-ui.js'
import { displayValue } from './delivery-metrics.js'
import { contractPage, editContract } from './delivery-contracts.js'
import { workPage, proposalPage, datePage } from './delivery-work.js'
import { mappingPage } from './delivery-mappings.js'

const base = '/api/delivery'
export const pageLabels = {
  home: '指标总览',
  contracts: '指标契约',
  tasks: '任务建模',
  work: '复验待办',
  mappings: '业务口径',
}
const selectedPage = {
  contract: 'contracts',
  outcomes: 'contracts',
  legacy: 'contracts',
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

function counters({ totals, today }) {
  return metrics([
    ['生效契约', totals?.active ?? '…', totals ? '另有 ' + totals.drafts + ' 份草案' : '正在核对全部契约…'],
    ['我的下一步', totals?.pending ?? '…', '当前可提交或待我验收的任务'],
    ['逾期任务', totals?.overdue ?? '…', '按上海时间统计 · ' + today],
    [
      '复测已通过',
      totals ? totals.verified + totals.signed : '…',
      totals ? '另有 ' + totals.failed + ' 份指标未达标 · 演练单列' : '正在核对全部指标…',
    ],
  ])
}

function overview(ctx) {
  const { index, user, queue, root, route } = ctx
  const isFde = user.role === 'fde'
  const mode = route === 'home' ? '指标进展' : pageLabels[route]
  const fresh = isFde ? href('new', '＋ 新建指标契约', 'primary') : ''
  const empty = `<div class="dl-empty"><svg width="54" height="54" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="7" y="4" width="29" height="38" rx="4"/><path d="M14 14h14m-14 7h11m-11 7h6"/><circle cx="34" cy="33" r="10" fill="var(--surface,#fff)"/><path d="m29 33 3 3 6-6"/></svg>
    <h2>${isFde ? '先定义一个北极星指标' : '暂无可查看的指标契约'}</h2>
    <p>${isFde ? '写清目标值、分母、证据和护栏，自动生成五项可编辑的评测任务。' : '负责人定义指标后，可在此核对评测结果和任务记录。'}</p>
    ${fresh}</div>`
  const list = index.contracts
  const attention = queue.items.filter((x) => !done.has(x.status)).slice(0, 4)
  ctx.main(`${route === 'home' ? `<div data-dl-counts aria-live="polite">${counters(index)}</div>` : ''}
    <section class="panel dl-stack">
    ${head(mode, route === 'tasks' ? '选择指标契约，核对每项任务的目标、依赖、负责人和评测依据。' : route === 'contracts' ? '按项目管理北极星、护栏、观察期和任务版本。' : '先看北极星是否达到目标，再检查护栏和证据覆盖率。任务进度单独计算。', list.length ? fresh : '')}
    ${
      list.length
        ? `<div class="dl-filters"><input type="search" maxlength="600" placeholder="搜索北极星、标识或项目" aria-label="搜索契约" data-search>
      <select data-filter aria-label="契约状态">${[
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
      <div class="dl-contracts" data-contracts></div>
      <nav class="dl-between" aria-label="契约分页" data-pages hidden>
        <button type="button" class="ghost" data-prev>上一页</button>
        <small role="status" data-range></small>
        <button type="button" class="ghost" data-next>下一页</button>
      </nav>`
        : empty
    }</section>
    ${
      route === 'home' && attention.length
        ? `<section class="panel dl-stack">${head('优先复核', '未结事项按期限排列，来源记录独立保留。', href('work', '查看全部 ' + queue.open + ' 项'))}
    ${attention.map((x) => `<div class="dl-line">${badge(x.status)}<div>${href('work/item/' + enc(x.id), x.reason)}<small>${e(ctx.person(x.owner))} · ${e(x.due)}</small></div>${x.overdue ? tag('已逾期', 'bad') : ''}</div>`).join('')}</section>`
        : ''
    }`)
  if (route === 'home' && !index.totals) {
    const counts = root.querySelector('[data-dl-counts]')
    ctx.actions.recount = async () => {
      counts.innerHTML = counters(index)
      try {
        const result = await ctx.get('?section=overview')
        if (!ctx.signal.aborted) counts.innerHTML = counters(result)
      } catch (error) {
        if (ctx.signal.aborted) return
        counts.innerHTML = notice(error.message, 'warn') + button('recount', '重试汇总')
      }
    }
    void ctx.actions.recount()
  }
  if (!list.length) return
  const cards = root.querySelector('[data-contracts]')
  function paint(rows) {
    cards.innerHTML =
      rows
        .map((c) => {
          const p = c.progress
          const destination =
            route === 'tasks' && isFde && c.state === 'draft'
              ? 'edit/' + enc(c.id) + '/' + c.version
              : path(c)
          return `<article class="dl-contract">
        <div><div class="dl-tools">${badge(stage(c))}${c.demo ? tag('演练', 'warn') : ''}<small>${e(c.number)} · v${c.version}</small></div>
        <h3>${href(destination, c.title)}</h3><small>${c.customer ? e(c.customer) + ' · ' : ''}${e(c.project)}</small></div>
        ${
          c.metric_contract && p
            ? `<div><small>北极星 · ${e(c.metric_label || c.primary?.metric || '来源待核实')}</small><strong>${c.metric_value == null ? '待取证' : e(displayValue(c.metric_value, c.primary?.threshold || 0)) + e(c.metric_unit)}</strong></div>
              <div><small>北极星与护栏</small><div class="dl-tools">${badge(c.verdict)}${c.guard_failures ? tag('护栏越线 ' + c.guard_failures, 'bad') : ''}</div></div>
              <div><div class="dl-between"><span>任务验收</span><b>${p.weight}%</b></div>${meter(p.weight)}<small>${c.mine ? '待我处理 ' + c.mine + ' 项' : '截至 ' + e(c.end)}</small></div>`
            : p
              ? `<div><div class="dl-between"><span>执行</span><b>${p.submitted} / ${p.total}</b></div>${meter(p.execution, 'blue')}</div>
        <div><div class="dl-between"><span>验收</span><b>${p.weight}%</b></div>${meter(p.weight)}</div>
        <div><strong>${c.unavailable ? '部分依据不可用' : c.metrics_passed + ' / ' + c.metrics_total + ' 项达标'}</strong><small>${p.overdue ? tag(p.overdue + ' 项逾期', 'bad') : c.mine ? tag('待我处理 ' + c.mine, 'warn') : '截至 ' + e(c.end)}</small></div>`
              : `<p class="muted dl-span">${e(c.start)} 至 ${e(c.end)} · ${e(ctx.person(c.owner))} 负责</p>`
        }
        <div>${href(destination, route === 'tasks' && isFde && c.state === 'draft' ? '编辑任务' : '查看详情', 'ghost')}</div></article>`
        })
        .join('') || notice('没有匹配的契约，请调整筛选条件。')
  }
  browse(ctx, list, cards, paint)
}

function browse({ root, index, api, signal, actions, route }, list, cards, paint) {
  const search = root.querySelector('[data-search]')
  const filter = root.querySelector('[data-filter]')
  const pager = root.querySelector('[data-pages]')
  const prev = pager.querySelector('[data-prev]')
  const next = pager.querySelector('[data-next]')
  const remote = !!index.next
  const cursors = [{}]
  let page = 0,
    timer,
    pending

  function show(number, rows, following, focus) {
    page = number
    cursors[number + 1] = following
    paint(rows)
    cards.removeAttribute('aria-busy')
    pager.hidden = !page && !following
    prev.disabled = !page
    next.disabled = !following
    pager.querySelector('[data-range]').textContent = `第 ${page + 1} 页 · ${rows.length} 份`
    if (focus) {
      cards.querySelector('a')?.focus({ preventScroll: true })
      search.scrollIntoView({ block: 'start' })
    }
  }

  function cancel() {
    clearTimeout(timer)
    pending?.abort()
  }
  function read(number, focus = false, delay = 0) {
    cancel()
    const q = search.value.trim().toLocaleLowerCase(),
      state = filter.value
    if (!remote) {
      // Small directories are already complete. Keep their filters instant.
      const rows = list.filter(
        (c) =>
          [c.title, c.number, c.customer, c.project, c.primary?.metric]
            .join(' ')
            .toLocaleLowerCase()
            .includes(q) &&
          (!state ||
            c.state === state ||
            (state === 'mine' && c.mine) ||
            (state === 'late' && c.progress?.overdue)),
      )
      const start = number * 24
      show(number, rows.slice(start, start + 24), rows.length > start + 24, focus)
      return
    }
    const controller = new AbortController()
    pending = controller
    cards.setAttribute('aria-busy', 'true')
    cards.innerHTML = notice('正在查询契约…')
    pager.hidden = true
    timer = setTimeout(async () => {
      const params = new URLSearchParams({ ...cursors[number], q, state })
      if (route !== 'contracts') params.set('current', 'true')
      try {
        const result = await api(base + '/contracts?' + params, { signal: controller.signal })
        if (controller.signal.aborted) return
        index.members = result.members
        show(number, result.contracts, result.next, focus)
      } catch (error) {
        if (controller.signal.aborted) return
        cards.removeAttribute('aria-busy')
        actions.retryList = () => read(0)
        cards.innerHTML = notice(error.message, 'warn') + button('retryList', '重新查询')
      }
    }, delay)
  }
  signal.addEventListener('abort', cancel, { once: true })
  prev.onclick = () => read(page - 1, true)
  next.onclick = () => read(page + 1, true)
  filter.onchange = () => read(0)
  search.oninput = (event) => {
    if (!event.isComposing) read(0, false, 200)
  }
  search.oncompositionend = () => read(0, false, 200)
  if (remote) show(0, list, index.next, false)
  else read(0)
}

// A detail page needs only the current contract, its version tabs and the
// authorized navigation counts. Both hosts use this exact request plan.
export async function loadDelivery(api, hash) {
  const [, route, id, version] = hash.split('/')
  if (route === 'contract' || ['evaluate', 'outcomes'].includes(route)) {
    const key = [id, version].map((value) => enc(decodeURIComponent(value))).join('/')
    const { contract, versions, members, today, open } = await api(
      base + '/contracts/' + key + '/workspace',
    )
    return { index: { members, today, contracts: [] }, queue: { open }, contract, versions }
  }
  let directory = '?section=navigation'
  if (!route || ['home', 'tasks'].includes(route)) directory = '/contracts?current=true'
  if (route === 'contracts') directory = '/contracts'
  if (['new', 'legacy', 'edit', 'revise'].includes(route)) {
    directory = '?section=editor'
    if (route === 'new' && id) directory += '&voice_project=' + enc(decodeURIComponent(id))
  }
  const work = route === 'work' && id !== 'item'
  const [index, queue] = await Promise.all([
    api(base + directory),
    api(base + '/work' + (work ? '' : '?summary=true')),
  ])
  return { index, queue }
}

export async function render(ctx) {
  const { api, root, user, signal, hash, go, refresh, toast } = ctx
  const [, tab = 'home', ...parts] = hash.split('/')
  const route = tab || 'home'
  const active = currentPage(route)
  const full = user.role === 'fde' && user.mode === 'full'
  const get = (path) => api(base + path)
  const { index, queue, contract, versions } = ctx.resources || (await loadDelivery(api, hash))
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
    contract,
    versions,
    person,
    get,
    main,
    actions,
    send,
    safe,
    finish,
  }
  if (['home', 'contracts', 'tasks'].includes(route)) return overview(page)
  if (['new', 'legacy', 'edit', 'revise'].includes(route) && user.role === 'fde') return editContract(page)
  if (route === 'contract' || (['evaluate', 'outcomes'].includes(route) && user.role === 'fde'))
    return contractPage(page)
  if (route === 'work') return workPage(page)
  if (route === 'proposal') return proposalPage(page)
  if (route === 'date') return datePage(page)
  if (route === 'mappings' && full) return mappingPage(page)
  main(notice('没有此页面的访问权限，请返回指标总览。'))
}
