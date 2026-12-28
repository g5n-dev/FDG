import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowLeftRight,
  ChevronRight,
  CircleCheck,
  ExternalLink,
  Fingerprint,
  Globe,
  LoaderCircle,
  Network,
  RefreshCw,
  Save,
  Square,
} from 'lucide-react'
import {
  SITE_SCAN,
  assertJob,
  assertSaved,
  assertSites,
  fieldTypes,
  isScanning,
  pageKinds,
  sameSiteReport,
  siteEntries,
  siteForEntry,
  type Catalog,
  type Job,
  type Report,
  type Site,
} from '../../web/site-scan.js'
import type { Api } from '../lib/types'
import { errorText, time, useResource } from './evidence/shared'
import SiteInterfaces from './SiteInterfaces'
import s from './SiteScan.module.css'

export type SiteSelection = readonly [string | undefined, (target: string) => void]
type Props = { api: Api; tenant: string; selection: SiteSelection }
const matches = { new: '新建模型', exact: '结构一致', partial: '结构有差异' }
const comparisons = { tenant: '个人上次保存的草稿', template: '通用产品模板', none: '无可用基线' }
const states = { starting: '正在打开原站', login: '等待原站登录', scanning: '正在读取页面' }

// The same business link can appear under multiple targets on one origin.
// Ambiguous links are never a shortcut to selecting either installation.
function uniqueEntries(sites: Site[]) {
  const names = new Map<string, string | null>()
  for (const site of sites) {
    for (const value of siteEntries(site)) names.set(value, names.has(value) ? null : site.name)
  }
  return [...names].flatMap(([value, name]) => (name ? [{ value, name }] : []))
}

function Comparison({ report }: { report: Report }) {
  if (report.basis === 'none') return null
  const { diff, basis } = report
  const rows = [
    ['新增', diff.added],
    ['本次未见', diff.missing],
    ['变化', diff.changed],
  ] as const
  return (
    <div className={s.comparison}>
      <strong>
        <ArrowLeftRight size={15} aria-hidden />
        对照{comparisons[basis]} · 复用 {diff.reused} 项
      </strong>
      {rows.map(([label, items]) =>
        items.length ? (
          <details key={label} open={items.length <= 3}>
            <summary>
              {label} {items.length} 项
            </summary>
            <ul>
              {items.map((item, i) => (
                <li key={i}>{item}</li>
              ))}
            </ul>
          </details>
        ) : null,
      )}
      {diff.missing.length > 0 && <small>账号权限或读取范围可能变化，未见的字段仍需核实。</small>}
    </div>
  )
}

function Structure({ report, saved = false }: { report: Report; saved?: boolean }) {
  const { pages, candidates } = report
  const [path, pick] = useState('')
  const page =
    pages.find((item) => item.path === path) ?? pages.find((item) => item.fields.length) ?? pages[0]
  return (
    <section className={s.structure} aria-label={saved ? '历史扫描结果' : '扫描结果'}>
      <div className={s.row}>
        <h4>
          {matches[report.match]} · {pages.length} 页 · {pages.reduce((n, p) => n + p.fields.length, 0)}{' '}
          个字段
        </h4>
        <span className={s.fingerprint}>
          <Fingerprint size={16} aria-hidden /> 产品指纹 <code>{report.fingerprint}</code>
        </span>
      </div>
      <small>
        {report.product} · {report.version} · 模型版本 <code>{report.model_version}</code>
      </small>
      {report.gaps.length > 0 && (
        <div className={s.warning} role="status">
          <b>扫描结果有缺口，仅供预览</b>
          {report.gaps.map((gap, index) => (
            <div key={index}>{gap}</div>
          ))}
        </div>
      )}
      <Comparison report={report} />
      {page && (
        <div className={s.inspect}>
          <div className={s.pages} role="group" aria-label="已读页面">
            {pages.map((item) => (
              <button
                type="button"
                key={item.path}
                aria-pressed={page.path === item.path}
                onClick={() => pick(item.path)}
              >
                <span>
                  {item.name} · {pageKinds[item.kind]}
                  <code>{item.path}</code>
                </span>
                <ChevronRight size={16} aria-hidden />
              </button>
            ))}
          </div>
          <div className={s.fields} aria-live="polite">
            <h4>
              {page.name} · {pageKinds[page.kind]}
            </h4>
            <small>{page.path}</small>
            {page.fields.length > 0 ? (
              <dl>
                {page.fields.map((field, index) => (
                  <div key={index}>
                    <dt>{field.label}</dt>
                    <dd>
                      {fieldTypes[field.type]}
                      {field.suggestion && (
                        <small>
                          {report.basis === 'tenant' ? '原草稿' : '模板'}建议 ·{' '}
                          {fieldTypes[field.suggestion]}
                        </small>
                      )}
                    </dd>
                  </div>
                ))}
              </dl>
            ) : (
              <small>此页没有可识别的业务字段。</small>
            )}
          </div>
        </div>
      )}
      <div>
        <h4 className={s.inline}>
          <Network size={16} aria-hidden /> 候选关系 · {candidates.length} 条
        </h4>
        {candidates.length > 0 ? (
          <>
            <small>按同名字段推测，是否属于同一笔业务仍待核实。</small>
            <ul className={s.edges}>
              {candidates.map((link, index) => (
                <li key={index}>
                  <b>{link.source}</b>
                  <span>{link.field}</span>
                  <b>{link.target}</b>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <small>本次未识别出可关联的字段。</small>
        )}
      </div>
      <SiteInterfaces report={report} />
    </section>
  )
}

function RegisteredSites({
  api,
  tenant,
  catalog,
  selection: [preferred, remember],
  retry,
}: Props & { catalog: Catalog; retry: () => void }) {
  const [sites, setSites] = useState(catalog.sites)
  const [url, setUrl] = useState(
    () =>
      sites.find((item) => isScanning(item.job))?.url ??
      sites.find((item) => item.target === preferred)?.url ??
      sites.find((item) => item.job)?.url ??
      sites[0].url,
  )
  const [busy, setBusy] = useState<'start' | 'stop' | 'save' | null>(null)
  const [error, setError] = useState('')
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  const entries = uniqueEntries(sites)
  const entry = siteForEntry(sites, url)
  const site = entry?.site
  function choose(value: string) {
    setUrl(value)
    const selected = siteForEntry(sites, value)
    if (selected) remember(selected.site.target)
  }
  const job = site?.job
  const running = isScanning(job ?? null)
  const locked = running || !!busy || !!error
  const saved = site?.saved
  const result = job?.report
  const stored =
    saved && result && saved.revision > job.base_revision && sameSiteReport(saved.report, result)
  const stale = job && !stored && (saved?.revision ?? 0) !== job.base_revision
  const update = useCallback((current: Site, next: Job) => {
    setSites((items) => items.map((item) => (item === current ? { ...current, job: next } : item)))
  }, [])

  // Poll only the active job. An in-flight read must not roll back a stop or a new scan.
  useEffect(() => {
    if (!site || !job || !running || busy || error) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      const { signal } = controller
      try {
        const data = await api<Job>(SITE_SCAN + '/jobs/' + encodeURIComponent(job.id), { signal })
        if (!signal.aborted) update(site, assertJob(data, tenant, site, job.id))
      } catch (issue) {
        if (!signal.aborted) setError(errorText(issue))
      }
    }, 900)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [api, site, job, tenant, running, busy, error, update])

  async function act(action: 'start' | 'stop' | 'save') {
    if (!entry || !site || pending.current || error) return
    remember(site.target)
    const controller = new AbortController()
    pending.current = controller
    const { signal } = controller
    setBusy(action)
    try {
      const path = SITE_SCAN + '/jobs/' + encodeURIComponent(job?.id ?? '')
      if (action === 'save') {
        if (!job || !result || result.gaps.length || stale || stored) return
        const receipt = assertSaved(
          await api(path + '/save', {
            method: 'POST',
            signal,
            body: { base_revision: job.base_revision, model_version: result.model_version },
          }),
          site,
          job,
        )
        signal.throwIfAborted()
        const current = assertSites(await api(SITE_SCAN, { signal }), tenant)
        signal.throwIfAborted()
        const verified = current.sites.find((item) => item.url === site.url && item.target === site.target)
        if (
          verified?.job?.id !== job.id ||
          !verified.job.report ||
          !sameSiteReport(verified.job.report, result) ||
          !verified.saved ||
          verified.saved.revision !== receipt.revision ||
          !sameSiteReport(verified.saved.report, result)
        )
          throw Error('草稿版本或扫描范围已经变化。')
        setSites(current.sites)
      } else {
        const start = action === 'start'
        // The concrete detail URL belongs only to this launch, not the draft or next scan.
        if (start && !siteEntries(site).includes(entry.url)) setUrl(site.url)
        const next = await api<Job>(start ? SITE_SCAN + '/start' : path + '/stop', {
          method: 'POST',
          body: start ? { url: entry.url, operation_id: crypto.randomUUID() } : {},
          signal,
        })
        if (!signal.aborted) update(site, assertJob(next, tenant, site, start ? undefined : job?.id))
      }
    } catch (issue) {
      if (!signal.aborted) setError((action === 'save' ? '保存结果待核对。' : '') + errorText(issue))
    } finally {
      pending.current = null
      if (!signal.aborted) setBusy(null)
    }
  }

  return (
    <>
      <div className={s.row}>
        <h3>
          <Globe size={18} aria-hidden /> 原站只读扫描
        </h3>
        {entries.length > 1 && (
          <select
            aria-label="已登记的系统"
            disabled={locked}
            value={entry?.url ?? ''}
            onChange={(event) => choose(event.target.value)}
          >
            {!entries.some(({ value }) => value === entry?.url) && (
              <option value="">选择已登记的入口</option>
            )}
            {entries.map((item) => (
              <option key={item.value} value={item.value}>
                {item.name} · {item.value}
              </option>
            ))}
          </select>
        )}
      </div>
      <div>
        输入已登记的系统首页或业务页网址，无需知道登录页地址。按原站提示登录后，FDG
        会自动返回你指定的授权业务页，读取页面结构和字段。
      </div>
      <form
        className={s.address}
        onSubmit={(event) => {
          event.preventDefault()
          if (!locked && site) void act('start')
        }}
      >
        <input
          aria-label="目标系统网址"
          value={url}
          type="url"
          autoComplete="off"
          spellCheck={false}
          disabled={locked}
          list="site-scan-addresses"
          placeholder="输入已登记的系统网址"
          onChange={(event) => choose(event.target.value)}
        />
        <datalist id="site-scan-addresses">
          {entries.map((item) => (
            <option key={item.value} value={item.value}>
              {item.name}
            </option>
          ))}
        </datalist>
        {running ? (
          <button type="button" disabled={!!busy || !!error} onClick={() => void act('stop')}>
            <Square size={14} aria-hidden />
            {busy === 'stop' ? '正在停止…' : '停止扫描'}
          </button>
        ) : (
          <button type="submit" className="primary" disabled={!site || locked}>
            <ExternalLink size={16} aria-hidden />
            {busy === 'start' ? '正在打开…' : '打开原站登录'}
          </button>
        )}
      </form>
      {site ? (
        <small>
          {site.name} · {site.target} · {site.product} {site.version} · {site.pages} 个授权页面 ·
          {site.has_contract ? '已登记接口清单' : '未登记接口清单'} · 仅在原站输入凭据
        </small>
      ) : (
        <small>
          网址需匹配当前租户的唯一授权入口。
          <button className="ghost" onClick={() => choose(sites[0].url)}>
            使用已登记网址
          </button>
        </small>
      )}
      {site && (
        <details className={s.entryPatterns}>
          <summary>本次会读取什么</summary>
          <div>
            登录后只读取授权页面的菜单、表头和字段，不保存输入值或列表记录。
            {site.has_contract
              ? '再从本地 OpenAPI 清单读取接口参数、响应和数据对象。'
              : '未登记接口清单，本次仅生成页面模型。'}
          </div>
          <small>
            已登记的入口与业务页
            {site.entry_patterns?.length ? ' · 请用实际编号替换 {id}，编号只用于本次打开。' : ''}
          </small>
          {[...siteEntries(site), ...(site.entry_patterns ?? [])].map((address) => (
            <code key={address}>{address}</code>
          ))}
        </details>
      )}
      {error ? (
        <div className={s.problem} role="alert">
          {error}
          <button onClick={retry}>
            <RefreshCw size={15} aria-hidden />
            重新核对扫描
          </button>
        </div>
      ) : (
        <>
          {job && job.status in states && (
            <div className={s.progress} role="status">
              <strong className={s.inline}>
                <LoaderCircle className="spin" size={16} aria-hidden />{' '}
                {states[job.status as keyof typeof states]}
                {job.status === 'scanning' && ' · 已读 ' + job.count + ' 页'}
              </strong>
              <div>{job.message}</div>
            </div>
          )}
          {job?.status === 'failed' && !busy && (
            <div role="alert" className={s.problem}>
              {job.message || '扫描未完成，请重新打开原站。'}
            </div>
          )}
          {job?.status === 'stopped' && !busy && <div role="status">已停止扫描。{job.message}</div>}
          {site && result && busy !== 'start' && (
            <>
              <Structure key={job.id} report={result} />
              {!result.gaps.length &&
                (stored ? (
                  <strong role="status" className={s.inline}>
                    <CircleCheck size={16} aria-hidden />
                    已保存个人草稿 · v{saved.revision} · {time(saved.created_at)}
                  </strong>
                ) : stale ? (
                  <div className={s.warning}>个人草稿已变化，请重新扫描后再保存。</div>
                ) : (
                  <div className={s.confirm}>
                    <div>
                      <b>{saved ? '将替换个人草稿 v' + saved.revision : '保存到当前租户的个人草稿'}</b>
                      <small>
                        {site.shared
                          ? '仅复用结构摘要与字段类型，不共享业务值。'
                          : '仅本人可见，不写入原站。'}
                      </small>
                    </div>
                    <button className="primary" onClick={() => void act('save')} disabled={!!busy}>
                      <Save size={16} aria-hidden />
                      {busy === 'save' ? '保存并核对中…' : '确认保存草稿'}
                    </button>
                  </div>
                ))}
            </>
          )}
          {saved && !busy && !running && (
            <a className="btn" href="#delivery/mappings">
              核对租户业务口径
            </a>
          )}
          {saved && !stored && !busy && !running && (
            <details key={site.url} className={s.previous}>
              <summary>
                查看已存个人草稿 · v{saved.revision} · {time(saved.created_at)}
              </summary>
              <Structure report={saved.report} saved />
            </details>
          )}
        </>
      )}
    </>
  )
}

export default function SiteScan({ api, tenant, selection }: Props) {
  const lookup = useResource<Catalog>(api, SITE_SCAN)
  let catalog: Catalog | undefined
  let error = lookup.error
  try {
    if (lookup.data) catalog = assertSites(lookup.data, tenant)
  } catch (issue) {
    error = errorText(issue)
  }
  if (error) {
    return (
      <div className={s.problem} role="alert">
        无法核对原站扫描范围。{error}
        <button onClick={lookup.reload}>重新核对扫描</button>
      </div>
    )
  }
  if (!catalog) return <div role="status">正在核对原站扫描范围…</div>
  if (!catalog.sites.length) {
    return (
      <details className={s.empty}>
        <summary>原站只读扫描 · 尚未登记网址</summary>
        <div>
          <input type="url" disabled aria-label="目标系统网址" placeholder="登记后可在这里输入系统网址" />
          <span>
            请管理员为本租户配置 <code>FDG_BROWSER_SITES_FILE</code>
            ，指定目标系统、系统入口网址及允许读取的页面。配置示例见项目手册{' '}
            <code>manual/site-scan.md</code>。
          </span>
          <button type="button" onClick={lookup.reload}>
            <RefreshCw size={15} aria-hidden />
            刷新登记
          </button>
        </div>
      </details>
    )
  }
  return (
    <section className={s.scan} aria-label="原站只读扫描">
      <RegisteredSites
        api={api}
        tenant={tenant}
        catalog={catalog}
        selection={selection}
        retry={lookup.reload}
      />
    </section>
  )
}
