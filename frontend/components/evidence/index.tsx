'use client'

import { PageHeader } from '../ui/PageHeader'
import {
  ClipboardList,
  ArrowLeft,
  ArrowRight,
  ChevronRight,
  Database,
  Search,
  SlidersHorizontal,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { formatUncertainty } from '../../../web/review-score.js'
import { escapeText, scopedApi } from '../../lib/compatibility'
import { describe } from '../../lib/api'
import type { PageProps } from '../../lib/types'
import {
  Empty,
  EvidenceStatus,
  Pager,
  Pending,
  samplePath,
  bucketLabel,
  isSystemAxis,
  sampleGroups,
  sampleScopes,
  type SampleScope,
  type SampleDimension,
  type Detail,
  type Sample,
  useResource,
} from './shared'
import { SampleOverview } from './overview'
import { Comparison } from './comparison'
import { Evaluation, Insights } from './evaluation'
import { Rubrics } from './rubrics'
import s from './evidence.module.css'

const filters = [
  ['all', '全部样本'],
  ['priority', '优先分 ≥ 80'],
  ['missing', '待补证'],
  ['long', '长对话 ≥ 50 轮'],
] as const
const pageSize = 25

// Session identity changes on sign-out or tenant switch. Never persist sample queries.
const catalogByUser = new WeakMap<PageProps['user'], { search: string; filter: string; offset: number }>()

type Drill = { scope: SampleScope; axis?: SampleDimension; bucket?: string }

function MetricCatalog(props: PageProps) {
  const parts = props.hash.split('/')
  const [, , tenant, scope, axis, bucket] = parts
  if (tenant !== encodeURIComponent(props.user.tenant))
    return (
      <Empty title="样本范围与当前租户不符">
        <a href="#dashboard">返回 FDE 大盘</a>
      </Empty>
    )
  if (Object.hasOwn(sampleScopes, scope)) {
    const filter = scope as SampleScope
    if (parts.length === 4) return <Catalog {...props} drill={{ scope: filter }} />
    if (
      parts.length === 6 &&
      Object.hasOwn(sampleGroups, axis) &&
      bucketLabel(axis as SampleDimension, bucket)
    )
      return <Catalog {...props} drill={{ scope: filter, axis: axis as SampleDimension, bucket }} />
  }
  return (
    <Empty title="样本分组链接无效">
      <a href="#dashboard">返回 FDE 大盘</a>
    </Empty>
  )
}

function TargetScope({
  api,
  bucket,
  axis,
}: Pick<PageProps, 'api'> & { bucket: string; axis: 'target' | 'environment' }) {
  // Resolve the current name from the authorized grouping, including after a hard reload.
  const state = useResource<{ bucket: string; target_name?: string; environment?: string | null }[]>(
    api,
    '/api/dashboard/sample-groups?dimension=' + axis,
  )
  if (state.error) return <button onClick={state.reload}>系统名称读取失败，重试</button>
  if (!state.data) return <>正在核对系统归属…</>
  const row = state.data.find((item) => item.bucket === bucket)
  if (
    axis === 'environment' &&
    row?.environment !== null &&
    (typeof row?.environment !== 'string' || !row.environment.trim())
  )
    return <>当前无可核验的环境归属</>
  if (!row?.target_name) return <>当前无可核验的系统归属</>
  return <>{bucketLabel(axis, bucket, row.target_name, row.environment)}</>
}

function Catalog({ api, user, drill }: PageProps & { drill?: Drill }) {
  const previous = drill ? undefined : catalogByUser.get(user)
  const [query, setQuery] = useState(previous?.search ?? '')
  const [search, setSearch] = useState(previous?.search ?? '')
  const [filter, setFilter] = useState(drill?.scope ?? previous?.filter ?? 'all')
  const [offset, setOffset] = useState(previous?.offset ?? 0)
  useEffect(() => {
    if (!drill) catalogByUser.set(user, { search, filter, offset })
  }, [user, search, filter, offset, drill])
  const params = new URLSearchParams({
    q: search,
    filter,
    limit: String(pageSize + 1),
    offset: String(offset),
  })
  if (drill?.axis && drill.bucket) {
    params.set('dimension', drill.axis)
    params.set('bucket', drill.bucket)
  }
  const state = useResource<Sample[]>(api, '/api/samples?' + params)
  const rows = state.data?.slice(0, pageSize)
  const reset = () => {
    setQuery('')
    setSearch('')
    setFilter(drill?.scope ?? 'all')
    setOffset(0)
  }
  return (
    <>
      <PageHeader
        inGrid
        title="数据与变异点"
        description="按优先分降序排列，核对对话、回执与冻结金标。"
        actions={
          <div className="row console-actions">
            <a className="btn" href="#connections">
              <Database size={16} />
              数据接入
            </a>
            <a className="btn primary" href="#reviews">
              <ClipboardList size={16} />
              发起问卷评测
            </a>
          </div>
        }
      />
      <section className={s.panel}>
        <div className={s.spread}>
          {drill ? (
            <div className={s.scopeSummary}>
              <strong>大盘明细 · {user.tenant_name}</strong>
              <span>
                {drill.axis && drill.bucket && (
                  <>
                    {sampleGroups[drill.axis]} ·{' '}
                    {isSystemAxis(drill.axis) && drill.bucket !== 'unknown' ? (
                      <TargetScope api={api} axis={drill.axis} bucket={drill.bucket} />
                    ) : (
                      bucketLabel(drill.axis, drill.bucket)
                    )}
                    {' · '}
                  </>
                )}
                {sampleScopes[drill.scope]}
              </span>
              <a
                className="btn"
                href={
                  drill.axis
                    ? '#dashboard/' + drill.axis + '/' + encodeURIComponent(user.tenant)
                    : '#dashboard'
                }
              >
                返回大盘
              </a>
              <a className="btn" href="#samples">
                退出明细
              </a>
            </div>
          ) : (
            <div role="group" aria-label="筛选样本" className={s.segments}>
              {filters.map(([key, title]) => (
                <button
                  key={key}
                  aria-pressed={filter === key}
                  onClick={() => {
                    setFilter(key)
                    setOffset(0)
                  }}
                >
                  {title}
                </button>
              ))}
            </div>
          )}
          <form
            role="search"
            className={s.search}
            onSubmit={(event) => {
              event.preventDefault()
              setSearch(query.trim())
              setOffset(0)
            }}
          >
            <Search aria-hidden="true" size={16} />
            <input
              aria-label="检索样本"
              type="search"
              placeholder="编号、标题或标签"
              maxLength={100}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <button type="submit">搜索</button>
          </form>
        </div>
        {(search || (!drill && filter !== 'all') || offset > 0) && (
          <div className={s.row}>
            {search && <span className={s.muted}>搜索 “{search}” 的结果</span>}
            <button onClick={reset} className="ghost">
              清除筛选
            </button>
          </div>
        )}
        {!rows ? (
          <Pending {...state} />
        ) : rows.length ? (
          <div className={s.table}>
            <table className={s.catalog}>
              <thead>
                <tr>
                  <th>样本与场景</th>
                  <th>轮次</th>
                  <th>优先分</th>
                  <th>不确定性</th>
                  <th>时点证据</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <a href={samplePath(item.id)} className={s.title}>
                        {item.title || item.id}
                      </a>
                      <small>
                        {item.id}
                        {item.tags.length > 0 && '　·　' + item.tags.join(' / ')}
                      </small>
                    </td>
                    <td data-name="轮次">{item.turns} 轮</td>
                    <td data-name="优先分">
                      <span className={s.score}>{item.score ?? '—'}</span>
                    </td>
                    <td data-name="不确定性">{formatUncertainty(item.uncertainty)}</td>
                    <td data-name="时点证据">
                      <EvidenceStatus item={item} />
                    </td>
                    <td>
                      <div className={s.row}>
                        <a aria-label={item.id + ' 轨迹对照'} href={samplePath(item.id) + '/compare'}>
                          对照
                        </a>
                        <a aria-label={item.id + ' 详情'} href={samplePath(item.id)}>
                          详情 <ChevronRight size={13} />
                        </a>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : drill && !search && !offset ? (
          <Empty title="该范围当前没有可见样本">
            <a href="#dashboard">返回 FDE 大盘</a>
          </Empty>
        ) : search || filter !== 'all' || offset ? (
          <Empty title="没有符合条件的样本">
            <button onClick={reset}>{drill ? '重置明细搜索' : '查看全部样本'}</button>
          </Empty>
        ) : (
          <Empty title="还没有业务样本">
            <a href="#connections">
              接入业务数据 <ArrowRight size={15} />
            </a>
          </Empty>
        )}
        {rows && (
          <div className={s.spread}>
            <small className={s.row}>
              <SlidersHorizontal size={14} />
              本页 {rows.length} 条 · 已排除独立留出样本及同族样本
            </small>
            <Pager
              offset={offset}
              size={pageSize}
              more={(state.data?.length ?? 0) > pageSize}
              change={setOffset}
            />
          </div>
        )}
      </section>
    </>
  )
}

// The synthetic comparison remains isolated from evidence on the current sample.
function Examples({ api, user, toast, id }: PageProps & { id: string }) {
  const host = useRef<HTMLDivElement>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const node = host.current!
    const { signal } = controller
    import('../../../web/trajectory-examples.js')
      .then(({ mountExamples }) => {
        if (!signal.aborted)
          mountExamples({ api: scopedApi(api, signal), user, toast, esc: escapeText }, node, id)
      })
      .catch((error) => {
        if (!signal.aborted) setError(describe(error))
      })
    return () => {
      controller.abort()
      node.replaceChildren()
    }
  }, [api, user, toast, id])
  return error ? <p role="alert">{error}</p> : <div ref={host} />
}

function SamplePage(props: PageProps & { id: string; tab: string }) {
  const { api, id, tab } = props
  const [alignmentRevision, setAlignmentRevision] = useState<number>()
  const state = useResource<Detail>(api, '/api/samples/' + encodeURIComponent(id))
  const detail = state.data
  const back = (
    <a className={s.back} href="#samples">
      <ArrowLeft size={15} />
      全部样本
    </a>
  )
  if (!detail)
    return (
      <>
        {back}
        <section className={s.panel}>
          <Pending {...state} />
        </section>
      </>
    )
  const { sample } = detail
  const { voice_binding_missing, voice_call_id, voice_project_id, voice_contract_version } = sample.meta
  const voice = voice_binding_missing || voice_call_id || voice_project_id || voice_contract_version != null
  const validVoice =
    !voice_binding_missing &&
    voice_call_id &&
    voice_project_id &&
    Number.isSafeInteger(voice_contract_version) &&
    bucketLabel('contract', voice_project_id + ':' + voice_contract_version)
  const tabs = [
    ['', '对话与证据'],
    ['compare', '轨迹对照'],
    ['evaluate', '金标评测'],
  ]
  return (
    <>
      {back}
      <PageHeader
        inGrid
        title={sample.title || sample.id}
        description={
          <>
            {sample.id}　·　样本 v{alignmentRevision ?? sample.revision}　·　{sample.turns} 轮　·　优先分{' '}
            {sample.score ?? '—'}
          </>
        }
        actions={
          <div className="row console-actions">
            <a className="btn" href={'#cases/new/' + encodeURIComponent(id)}>
              新建问题单
            </a>
            {validVoice && voice_call_id && (
              <a
                className="btn"
                href={[
                  '#voice',
                  voice_project_id,
                  voice_contract_version,
                  'call',
                  encodeURIComponent(voice_call_id),
                ].join('/')}
              >
                通话与合同目标
              </a>
            )}
            {voice && !validVoice && <span role="status">语音合同关联待核对，无法定位原通话。</span>}
            {props.user.mode === 'full' && !voice && (
              <a className="btn" href={'#optimization/new/' + encodeURIComponent(id)}>
                沙盒回放
              </a>
            )}
            <a className="btn primary" href={'#reviews/' + encodeURIComponent(id)}>
              <ClipboardList size={16} />
              发起问卷评测
            </a>
          </div>
        }
      />
      <nav className={s.tabs} aria-label="样本详情">
        {tabs.map(([key, name]) => (
          <a
            key={key}
            href={samplePath(id) + (key ? '/' + key : '')}
            aria-current={key === tab ? 'page' : undefined}
          >
            {name}
          </a>
        ))}
      </nav>
      {tab === 'compare' ? (
        <>
          <Comparison {...props} detail={detail} onRevision={setAlignmentRevision} />
          <Examples {...props} id={id} />
        </>
      ) : tab === 'evaluate' ? (
        <Evaluation {...props} detail={detail} />
      ) : (
        <SampleOverview {...props} detail={detail} />
      )}
    </>
  )
}

function Route(props: PageProps) {
  const { view, hash, user } = props
  if (view === 'rubrics' && ['owner', 'fde'].includes(user.role)) return <Rubrics {...props} />
  if (user.role !== 'fde') return <Empty title="当前身份没有此页面的授权" />
  if (view === 'insights') return <Insights {...props} />
  const [, encoded, tab] = hash.split('/')
  if (hash.startsWith('samples//')) return <MetricCatalog {...props} />
  if (!encoded) return <Catalog {...props} />
  let id = ''
  try {
    id = decodeURIComponent(encoded)
  } catch {
    /* Reject malformed links locally. */
  }
  if (!id || id === '.' || id === '..' || id.includes('/')) {
    return (
      <Empty title="样本链接无效">
        <a href="#samples">返回样本库</a>
      </Empty>
    )
  }
  return (
    <SamplePage
      key={id}
      {...props}
      id={id}
      tab={tab === 'eval' ? 'evaluate' : ['compare', 'evaluate'].includes(tab) ? tab : ''}
    />
  )
}

export default function Evidence(props: PageProps) {
  return (
    <div className={props.view === 'samples' ? `${s.root} ${s.samples}` : s.root}>
      <Route key={[props.user.id, props.user.tenant, props.user.role, props.hash].join(':')} {...props} />
    </div>
  )
}
