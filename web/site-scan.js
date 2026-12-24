// Both modeling clients validate the authenticated site response before projection.
export const SITE_SCAN = '/api/capabilities/site-scan'
export const pageKinds = { home: '首页', list: '列表', detail: '详情', other: '其他' }
export const fieldTypes = {
  text: '文本', number: '数值', date: '日期', boolean: '布尔值', enum: '枚举', unknown: '类型待核实',
}

const text = value => typeof value === 'string' && value.trim() !== ''
const texts = list => Array.isArray(list) && list.every(text)
const count = value => Number.isSafeInteger(value) && value >= 0
const digest = value => text(value) && /^[a-f0-9]{16}$/.test(value)
const invalid = () => { throw Error('原站扫描结果与当前工作区或目标系统不一致，请重新核对。') }

function address(value) {
  if (!text(value) || value.length > 512 ||
      !/^https?:\/\/[a-z0-9.-]+(?::\d{1,5})?(?:\/[a-z0-9._~/-]*)?(?:#\/[a-z0-9._~/-]*)?$/i.test(value) ||
      value.split(/[\/#]/).some(part => part === '.' || part === '..')) return
  try {
    const url = new URL(value)
    if (url.protocol === 'https:' || ['127.0.0.1', 'localhost'].includes(url.hostname)) return url
  } catch { /* Incomplete addresses are expected while typing. */ }
}

export function siteEntries(site) {
  return [site.url, ...(site.entries ?? [])]
}

function matchesEntry(pattern, url) {
  const [prefix, suffix] = pattern.split('{id}')
  if (!url.startsWith(prefix) || !url.endsWith(suffix)) return false
  const id = url.slice(prefix.length, url.length - suffix.length)
  return /^[a-zA-Z0-9_-]{1,96}$/.test(id) && /\d/.test(id)
}

// Only resolve a unique, registered entry. Never turn a detail URL into the site key.
export function siteForEntry(sites, value) {
  const url = text(value) ? address(value.trim())?.href : undefined
  if (!url) return
  const matches = sites.filter(site => {
    if (site.url === url) return true
    const patterns = site.entry_patterns?.filter(pattern => matchesEntry(pattern, url)) ?? []
    return patterns.length + Number(site.entries?.includes(url) ?? false) === 1
  })
  if (matches.length === 1) return {site:matches[0], url}
}

export function isScanning(job) {
  return ['starting', 'login', 'scanning'].includes(job?.status)
}

const jsonTypes = new Set([
  'string', 'integer', 'number', 'boolean', 'object', 'array', 'null', 'unknown', 'oneOf', 'anyOf', 'allOf',
])
const methods = new Set(['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS','TRACE'])
const validFields = fields => Array.isArray(fields) && fields.every(f =>
  text(f?.path) && text(f.type) && f.type.split('|').every(t => jsonTypes.has(t)) &&
  typeof f.format === 'string' && typeof f.ref === 'string' &&
  typeof f.required === 'boolean' && typeof f.nullable === 'boolean')
const validShapes = shapes => Array.isArray(shapes) && shapes.every(s =>
  typeof s?.name === 'string' && typeof s.status === 'string' && typeof s.media === 'string' &&
  validFields(s.fields))

function assertContracts(report, site, paths) {
  const info = report.contracts
  if (info === undefined && !site.has_contract) return // Previously saved page-only drafts.
  if (!info || !site.has_contract || !Array.isArray(info.operations) || !texts(info.gaps) ||
      info.operations.length !== info.declared || !validShapes(info.objects) ||
      info.objects.some(s => !text(s.name) || s.status || s.media) ||
      new Set(info.objects.map(s => s.name)).size !== info.objects.length) invalid()
  const operations = new Set()
  let modeled = 0
  for (const op of info.operations) {
    if (!methods.has(op?.method) || !text(op.path) || !op.path.startsWith('/') ||
        typeof op.operation_id !== 'string' || !texts(op.gaps) || !texts(op.pages) ||
        !op.pages.every(path => paths.has(path)) || new Set(op.pages).size !== op.pages.length ||
        !validFields(op.parameters) || !validShapes(op.request) || !validShapes(op.responses) ||
        op.request.some(s => s.status) || op.responses.some(s => !/^(?:default|[1-5](?:[0-9]{2}|XX))$/.test(s.status))) invalid()
    const key = op.method + ' ' + op.path
    if (operations.has(key)) invalid()
    operations.add(key)
    if (!op.gaps.length) modeled++
  }
  if (modeled !== info.modeled ||
      ((info.gaps.length || modeled < info.declared) && !report.gaps.length)) invalid()
}

function assertReport(report, site) {
  if (!report || report.product !== site.product || report.version !== site.version ||
      !digest(report.fingerprint) || !digest(report.model_version) ||
      !['new', 'exact', 'partial'].includes(report.match) ||
      !['tenant', 'template', 'none'].includes(report.basis) ||
      !Array.isArray(report.pages) || !report.pages.length || !Array.isArray(report.candidates) || !texts(report.gaps) ||
      report.pages.length > site.pages || (!report.gaps.length && report.pages.length !== site.pages) ||
      !texts(report.diff?.added) || !texts(report.diff.missing) ||
      !texts(report.diff.changed) || !count(report.diff.reused)) invalid()

  const {diff, basis, match} = report
  const changes = diff.added.length + diff.missing.length + diff.changed.length
  if ((basis === 'none' && (match !== 'new' || changes || diff.reused)) ||
      (basis === 'template' && !site.shared) ||
      (match === 'exact' && (changes || report.gaps.length || !diff.reused))) invalid()

  const paths = new Set()
  const fields = new Map()
  for (const page of report.pages) {
    if (!text(page?.name) || !text(page.kind) || !Object.hasOwn(pageKinds, page.kind) || !text(page.path) ||
        !page.path.startsWith('/') || paths.has(page.path) || !Array.isArray(page.fields)) invalid()
    paths.add(page.path)
    const labels = fields.get(page.name) || new Set()
    const local = new Set()
    for (const field of page.fields) {
      if (!text(field?.label) || local.has(field.label) || !text(field.type) || !Object.hasOwn(fieldTypes, field.type) ||
          (field.suggestion !== undefined && (field.type !== 'unknown' || !text(field.suggestion) ||
            !Object.hasOwn(fieldTypes, field.suggestion)))) invalid()
      local.add(field.label)
      labels.add(field.label)
    }
    fields.set(page.name, labels)
  }
  assertContracts(report, site, paths)
  const links = new Set()
  for (const link of report.candidates) {
    if (!text(link?.field) || link.source === link.target ||
        !fields.get(link.source)?.has(link.field) || !fields.get(link.target)?.has(link.field)) invalid()
    const pair = JSON.stringify([[link.source, link.target].sort(), link.field])
    if (links.has(pair)) invalid()
    links.add(pair)
  }
}

export function assertJob(job, tenant, site, id) {
  if (!text(job?.id) || !/^[A-Za-z0-9_-]+$/.test(job.id) || (id !== undefined && id !== job.id) ||
      job.tenant !== tenant || job.target !== site.target || !count(job.base_revision) ||
      !count(job.count) || job.count > site.pages || typeof job.message !== 'string' ||
      (!isScanning(job) && !['ready', 'failed', 'stopped'].includes(job.status))) invalid()
  if (job.status === 'ready') {
    assertReport(job.report, site)
    if (job.count !== job.report.pages.length) invalid()
  } else if (job.report !== null) invalid()
  return job
}

// SQLite and HTTP may return the same object in a different key order.
export function sameSiteReport(a, b) {
  const equal = (x, y) => {
    if (x === y) return true
    if (!x || !y || typeof x !== 'object' || typeof y !== 'object' ||
        Array.isArray(x) !== Array.isArray(y)) return false
    const keys = Object.keys(x)
    return keys.length === Object.keys(y).length && keys.every(k => Object.hasOwn(y, k) && equal(x[k], y[k]))
  }
  return !!a && !!b && equal(a, b)
}

export function assertSaved(saved, site, job) {
  if (!count(saved?.revision) || saved.revision < 1 || !text(saved.created_at)) invalid()
  assertReport(saved.report, site)
  if (saved.report.gaps.length || (job && (saved.revision !== job.base_revision + 1 ||
      !sameSiteReport(job.report, saved.report)))) invalid()
  return saved
}

export function assertSites(data, tenant) {
  if (!text(tenant) || data?.tenant !== tenant || !Array.isArray(data.sites)) invalid()
  const urls = new Set()
  const targets = new Set()
  for (const site of data.sites) {
    const base = address(site?.url)
    if (!base || !text(site.target) || !text(site.name) || !text(site.product) ||
        !text(site.version) || !count(site.pages) || !site.pages ||
        (site.has_contract !== undefined && typeof site.has_contract !== 'boolean') ||
        (site.entries !== undefined && !texts(site.entries)) ||
        (site.entry_patterns !== undefined && !texts(site.entry_patterns)) ||
        targets.has(site.target) || (site.shared !== undefined && typeof site.shared !== 'boolean')) invalid()
    if (urls.has(base.href)) invalid()
    urls.add(base.href)
    const entries = new Set()
    for (const entry of siteEntries(site)) {
      const url = address(entry)
      if (url?.origin !== base.origin || entries.has(url.href)) invalid()
      entries.add(url.href)
    }
    for (const pattern of site.entry_patterns ?? []) {
      if (!/\/\{id\}(?:\/|$)/.test(pattern) ||
          address(pattern.replace('{id}', '1'))?.origin !== base.origin) invalid()
    }
    targets.add(site.target)
    if (site.job !== null) assertJob(site.job, tenant, site)
    if (site.saved !== null) assertSaved(site.saved, site)
  }
  return data
}
