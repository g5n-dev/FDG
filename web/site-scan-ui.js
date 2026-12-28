import {
  SITE_SCAN, assertSites, assertJob, assertSaved, sameSiteReport, isScanning, fieldTypes, pageKinds,
  siteEntries, siteForEntry,
} from './site-scan.js'

const matches = { new: '新建模型', partial: '结构有差异', exact: '结构一致' }
const sources = { template: '通用模板', tenant: '已存个人草稿' }
const stages = {starting:'正在打开原站', login:'等待原站登录', scanning:'正在读取页面', stopped:'已停止扫描', failed:'扫描未完成', ready:'模型草稿'}

// Explore only the validated, local schema. Paths are labels and never actionable links.
function inspectContracts(root, report, esc) {
  const info = report.contracts
  if (!info) {
    root.innerHTML = '<small>未提供接口清单，接口覆盖范围未知。</small>'
    return
  }
  const {operations, objects} = info
  const caption = op => [op.method, op.path, op.operation_id].filter(Boolean).join(' ')
  const gaps = items => items.map(g => `<p class="wb-model-gap">${esc(g)}</p>`).join('')
  const fields = list => list.length ? `<ul>${list.map(f =>
    `<li><code>${esc(f.path)}</code>　<b>${esc(f.type)}</b>
      ${esc(f.format)}${f.ref ? ' · 引用 ' + esc(f.ref) : ''}
      <small>${f.required ? '必填' : '可选'} · ${f.nullable ? '可为 null' : '不可为 null'}</small></li>`
  ).join('')}</ul>` : '<small>未声明字段</small>'
  const shapes = (title, list) => !list.length ? '' : `<div><h4>${title}</h4>
    ${list.map(s => `<b>${esc([s.status, s.media, s.name].filter(Boolean).join(' · '))}</b>
      ${fields(s.fields)}`).join('')}</div>`

  root.innerHTML = `<div class="wb-model-actions"><h4>业务接口与数据结构</h4>
      <b>${info.declared ? '已建模 ' + info.modeled + ' / ' + info.declared + ' 个声明接口' :
        '未读到有效接口声明，接口覆盖范围未知'} · ${objects.length} 个数据对象</b></div>
    <small>按授权的 OpenAPI 清单建模，解析时不发起接口调用。清单外的覆盖范围未知，页面线索待核实。</small>
    ${gaps(info.gaps)}
    ${operations.length ? `<div class="wb-model-grid">
        <input type="search" aria-label="查找接口" autocomplete="off" placeholder="搜索方法、路径或接口标识">
        <select aria-label="已登记接口"></select></div>
      <div class="wb-model-result" role="region" aria-label="接口详情" aria-live="polite"></div>` : ''}
    ${objects.length ? `<details><summary>数据对象 · ${objects.length} 个</summary>
      <label class="field">选择数据对象<select>${objects.map((s, i) =>
        `<option value="${i}">${esc(s.name)}</option>`).join('')}</select></label>
      <div data-object aria-live="polite"></div></details>` : ''}`
  const selector = root.querySelector('details select')
  if (selector) {
    const detail = root.querySelector('[data-object]')
    selector.onchange = () => { detail.innerHTML = fields(objects[selector.selectedIndex].fields) }
    selector.onchange()
  }
  if (!operations.length) return
  const search = root.querySelector('input')
  const picker = root.querySelector('select')
  const detail = root.querySelector('[aria-label="接口详情"]')
  picker.onchange = () => {
    const op = picker.selectedIndex < 0 ? null : operations[picker.value]
    if (!op) {
      detail.innerHTML = '<small>没有匹配的接口</small>'
      return
    }
    const pages = op.pages.map(path => {
      const page = report.pages.find(p => p.path === path)
      return path + '（' + page.name + ' · ' + pageKinds[page.kind] + '）'
    })
    const payloads = [...op.request, ...op.responses]
    const links = new Set(payloads.map(s => s.name))
    for (const f of [...op.parameters, ...payloads.flatMap(s => s.fields)]) links.add(f.ref)
    const linked = objects.map((s, i) => links.has(s.name) ?
      `<button type="button" data-link="${i}">${esc(s.name)}</button>` : '').join('')
    detail.innerHTML = `<div><b>${esc(caption(op))}</b>
      <p>页面线索 · ${esc(pages.join('、') || '暂无')}</p></div>
      ${linked ? `<div class="row">关联对象 ${linked}</div>` : ''}
      ${gaps(op.gaps)}
      <div class="wb-model-grid">
        <div><h4>请求参数</h4>${fields(op.parameters)}</div>
        ${shapes('请求体', op.request)}
        ${shapes('成功响应', op.responses.filter(s => /^2/.test(s.status)))}
        ${shapes('失败响应', op.responses.filter(s => /^[45]/.test(s.status)))}
        ${shapes('其他响应', op.responses.filter(s => !/^[245]/.test(s.status)))}
      </div>`
    for (const button of detail.querySelectorAll('[data-link]')) {
      button.onclick = () => {
        selector.closest('details').open = true
        selector.value = button.dataset.link
        selector.onchange()
        selector.focus()
      }
    }
  }
  search.oninput = () => {
    const words = search.value.trim().toLowerCase().split(/\s+/)
    picker.innerHTML = operations.map((op, i) => words.every(word => caption(op).toLowerCase().includes(word))
      ? `<option value="${i}">${esc(caption(op))}</option>` : '').join('')
    picker.disabled = !picker.options.length
    picker.onchange()
  }
  search.oninput()
}

function reportView(report, esc) {
  const {diff, pages, candidates, gaps} = report
  const changes = [['新增', diff.added], ['本次未见', diff.missing], ['类型变化', diff.changed]]
  const field = f => `<span>${esc(f.label)} · ${fieldTypes[f.type]}${
    f.suggestion ? '（建议' + fieldTypes[f.suggestion] + '）' : ''}</span>`
  return `<div class="wb-model-result" role="region" aria-label="扫描结果">
    <div class="wb-draft-head">
      <h4>${esc(report.product)} · ${esc(report.version)} <span class="badge">${matches[report.match]}</span></h4>
      <span>产品指纹 <code>${report.fingerprint}</code></span>
    </div>
    ${gaps.map(g => `<p class="wb-model-gap">${esc(g)}</p>`).join('')}
    ${report.basis === 'none' ? '' : `<div class="wb-model-app">
      <strong>对照${sources[report.basis]} · 复用 ${diff.reused} 项结构</strong>
      ${changes.filter(([,items]) => items.length).map(([title,items]) =>
        `<details ${items.length <= 3 ? 'open' : ''}><summary>${title} ${items.length} 项</summary>
         ${items.map(esc).join('、')}</details>`).join('')}</div>`}
    <div class="wb-model-grid">${pages.map(p => `<div class="wb-model-app">
      <h4>${esc(p.name)} · ${pageKinds[p.kind]}</h4><code>${esc(p.path)}</code>
      <div class="wb-tags">${p.fields.map(field).join('') || '未识别到字段'}</div>
    </div>`).join('')}</div>
    ${candidates.length ? `<div><h4>候选关系 · ${candidates.length} 条</h4><small>按同名字段推测，真实关系待核实。</small>
      <ul>${candidates.map(c => `<li>${esc(c.source)} ↔ ${esc(c.target)} · ${esc(c.field)}</li>`).join('')}</ul>
    </div>` : '<small>未识别到候选关系</small>'}
    <div class="wb-model-app" role="region" aria-label="业务接口与数据结构" data-contract="${report.model_version}"></div>
    <small>模型版本 <code>${report.model_version}</code></small>
  </div>`
}

export function mountSiteScan({user, api, signal, esc}, box, checkReader) {
  let sites = [], selected, timer, pending
  const tenant = user.tenant
  const find = url => siteForEntry(sites, url)
  const jobPath = id => '/jobs/' + encodeURIComponent(id)

  // Supersede an in-flight poll on stop, authorization changes, or navigation.
  function cancel() {
    clearTimeout(timer)
    pending?.abort()
  }
  signal.addEventListener('abort', cancel, {once:true})

  async function run(task, notice = '') {
    cancel()
    const request = new AbortController()
    pending = request
    const timeout = AbortSignal.timeout(15000)
    const current = AbortSignal.any([request.signal, timeout, signal])
    const call = async (path = '', body) => {
      const data = await api(SITE_SCAN + path, {signal:current, ...(body && {method:'POST', body})})
        .catch(async error => {
          if (error.status === 403 || error.status === 409) await checkReader(current)
          throw error
        })
      current.throwIfAborted()
      if (path || data?.sites?.length) await checkReader(current)
      current.throwIfAborted()
      return data
    }
    try {
      const apply = await task(call)
      current.throwIfAborted()
      if (box.isConnected && !document.hidden) apply()
    } catch (error) {
      if (request.signal.aborted || signal.aborted || !box.isConnected || document.hidden) return
      const reason = timeout.aborted ? '读取超时。' : error.status || error.name === 'Error'
        ? error.message : '暂时无法核对原站扫描状态。'
      box.innerHTML = `<div class="wb-model-actions" role="alert">
        <span>${notice}${esc(reason)}</span><button>重新核对扫描</button></div>`
      box.querySelector('button').onclick = load
    }
  }
  function load() {
    box.innerHTML = '<small role="status">正在核对原站扫描范围…</small>'
    run(async call => {
      const catalog = assertSites(await call(), tenant)
      return () => setup(catalog)
    })
  }
  function setup(catalog) {
    sites = catalog.sites
    if (!sites.length) {
      box.innerHTML = `<details><summary>原站只读扫描 · 尚未登记网址</summary>
        <input type="url" disabled aria-label="目标系统网址" placeholder="登记后可输入系统网址">
        <p>请管理员参照 <code>manual/site-scan.md</code> 配置 <code>FDG_BROWSER_SITES_FILE</code>。</p>
        <button class="ghost">刷新登记</button></details>`
      box.querySelector('button').onclick = load
      return
    }
    box.innerHTML = `<div class="wb-model-result wb-callout">
      <div class="wb-model-actions"><h3>原站只读扫描</h3>
        ${sites.length > 1 ? `<select data-site-picker aria-label="已登记的系统">
          <option value="" disabled>选择已登记的系统</option>
          ${sites.map(s => `<option value="${esc(s.url)}">${esc(s.name)} · ${esc(s.target)}</option>`).join('')}
        </select>` : ''}
      </div>
      <p>输入已登记的系统首页或业务页网址，无需知道登录页地址。按原站提示登录后，FDG 会自动返回你指定的授权业务页，读取页面结构和字段。</p>
      <form class="wb-chat-compose">
        <input type="url" list="wb-site-urls" aria-label="目标系统网址" required maxlength="512"
          placeholder="输入或选择已登记的网址" autocomplete="off" spellcheck="false">
        <datalist id="wb-site-urls">${sites.flatMap(s => siteEntries(s).map(url =>
          `<option value="${esc(url)}">${esc(s.name)}</option>`)).join('')}</datalist>
        <button class="primary">打开原站登录</button>
      </form>
      <div data-site-output class="wb-model-result"></div></div>`
    const input = box.querySelector('input')
    const picker = box.querySelector('[data-site-picker]')
    const site = sites.find(s => isScanning(s.job)) || sites.find(s => s.url === selected) || sites.find(s => s.job) || sites[0]
    input.value = site.url
    input.oninput = () => render(find(input.value)?.site)
    if (picker) picker.onchange = () => {
      input.value = picker.value
      input.oninput()
    }
    box.querySelector('form').onsubmit = event => {
      event.preventDefault()
      const entry = find(input.value)
      if (entry && !isScanning(entry.site.job) && !box.querySelector('button').disabled) {
        input.value = entry.site.url
        update(entry.site, 'start', entry.url)
      }
    }
    input.oninput()
  }
  function render(site) {
    clearTimeout(timer)
    const output = box.querySelector('[data-site-output]')
    const active = isScanning(site?.job)
    const picker = box.querySelector('[data-site-picker]')
    if (picker) {
      picker.disabled = active
      picker.value = site?.url || ''
    }
    box.querySelector('input').disabled = active
    box.querySelector('button').disabled = active || !site
    if (!site) {
      output.innerHTML = '<small role="status">请选择当前租户已登记的网址。</small>'
      return
    }
    selected = site.url
    const {job, saved} = site
    const report = job?.report
    const current = saved && report && saved.revision > job.base_revision && sameSiteReport(saved.report, report)
    let action = ''
    if (report && !current) {
      if (report.gaps.length) action = '<small>本次扫描不完整，仅供预览。补齐后可保存。</small>'
      else if ((saved?.revision ?? 0) !== job.base_revision) action = '<small>草稿基线已变化，请重新打开原站。</small>'
      else action = `<div class="wb-model-actions"><small>${saved ? '将替换个人草稿 v' + saved.revision + '。' : ''}
        ${site.shared ? '仅复用结构摘要与字段类型，不共享业务值。' : '仅保存个人草稿。'}</small>
        <button data-save>确认保存草稿</button></div>`
    }
    output.innerHTML = `<div class="wb-model-actions">
      <div><strong>${esc(site.name)}</strong> · ${esc(site.target)} · 授权 ${site.pages} 页
      ${site.has_contract ? ' · 已登记本地接口清单' : ''}
      <details><summary>本次会读取什么</summary>
        <p>登录后只读取授权页面的菜单、表头和字段，不保存输入值或列表记录。
        ${site.has_contract ? '再从本地 OpenAPI 清单读取接口参数、响应和数据对象。' : '未登记接口清单，本次仅生成页面模型。'}</p>
        <small>已登记的入口与业务页${site.entry_patterns?.length ? ' · 请用实际编号替换 {id}，编号只用于本次打开。' : ''}</small>
        ${[...siteEntries(site), ...(site.entry_patterns ?? [])].map(url => `<div><code>${esc(url)}</code></div>`).join('')}
      </details>
      ${job ? `<p role="${job.status === 'failed' ? 'alert' : 'status'}">${stages[job.status]} · 已读 ${job.count} 页　${esc(job.message)}</p>` : ''}</div>
      ${active ? '<button data-stop>停止扫描</button>' : ''}</div>
      ${report ? reportView(report, esc) : ''}
      ${action}
      ${saved && !active ? current ? `<strong role="status">已保存个人草稿 · v${saved.revision}</strong>` :
        `<details><summary>查看已存个人草稿 · v${saved.revision}</summary>${reportView(saved.report, esc)}</details>` : ''}
      ${saved && !active ? '<a class="btn" href="#delivery/mappings">核对租户业务口径</a>' : ''}`
    for (const node of output.querySelectorAll('[data-contract]')) {
      const owner = node.dataset.contract === report?.model_version ? report : saved.report
      inspectContracts(node, owner, esc)
    }
    if (active) {
      output.querySelector('[data-stop]').onclick = () => update(site, 'stop')
      timer = setTimeout(() => update(site, 'poll'), 1000)
    }
    const save = output.querySelector('[data-save]')
    if (save) save.onclick = () => update(site, 'save')
  }
  function update(site, action, entry) {
    const previous = site.job
    if (action !== 'poll') {
      for (const el of box.querySelectorAll('input,select,button')) el.disabled = true
    }
    const notice = action === 'save' ? '保存结果待核对。' : ''
    run(async call => {
      if (action === 'save') {
        const receipt = assertSaved(await call(jobPath(previous.id) + '/save', {
          base_revision:previous.base_revision, model_version:previous.report.model_version,
        }), site, previous)
        const catalog = assertSites(await call(), tenant)
        const fresh = catalog.sites.find(s => s.target === site.target && s.url === site.url)
        if (fresh?.job?.id !== previous.id || !sameSiteReport(fresh.job.report, previous.report) ||
            assertSaved(fresh.saved, fresh, previous).revision !== receipt.revision)
          throw Error('原站或已存草稿已变化。')
        return () => setup(catalog)
      }
      const next = action === 'start'
        ? await call('/start', {url:entry, operation_id:crypto.randomUUID()})
        : action === 'stop' ? await call(jobPath(previous.id) + '/stop', {}) : await call(jobPath(previous.id))
      assertJob(next, tenant, site, action === 'start' ? undefined : previous.id)
      return () => {
        if (action === 'poll' && next.status === previous.status && next.count === previous.count &&
            next.message === previous.message) {
          timer = setTimeout(() => update(site, 'poll'), 1000)
          return
        }
        site.job = next
        render(site)
      }
    }, notice)
  }
  // The operator may leave the workbench to authenticate in the original window.
  // On return recover the server-side job, never issue a second start or save.
  document.addEventListener('visibilitychange', () => {
    if (!box.isConnected) return
    if (document.hidden) {
      cancel()
      box.replaceChildren()
    } else load()
  }, {signal})
  load()
}
