import { useState } from 'react'
import {
  ArrowRight,
  ArrowUpRight,
  Award,
  ChartNoAxesCombined,
  ChevronRight,
  ClipboardCheck,
  Database,
  FlaskConical,
  Blocks,
  MessageSquareWarning,
  Plus,
  Repeat2,
  Workflow,
  type LucideIcon,
} from 'lucide-react'
import { usagePath } from '../../web/portfolio.js'
import { formatUncertainty } from '../../web/review-score.js'
import type { WorkspaceProps, Tenant } from '../lib/types'
import { Pending, useResource, sampleDrill, type Sample } from './evidence/shared'
import { MetricCard } from './ui/MetricCard'
import { PageHeader } from './ui/PageHeader'
import { ContourLandscape } from './dashboard/ContourLandscape'
import { Guide } from './dashboard/Guide'
import styles from './Dashboard.module.css'
import PortfolioAnalysis from './PortfolioAnalysis'

export type Portfolio = Omit<Tenant, 'role'> & {
  distributions?: { priority: number[]; turns: number[] }
} & Record<
    | 'cases_total'
    | 'feedback'
    | 'samples'
    | 'ready'
    | 'known'
    | 'open'
    | 'evaluations'
    | 'gold'
    | 'submitted'
    | 'pending'
    | 'conflicts'
    | 'campaigns'
    | 'runs'
    | 'active'
    | 'traffic_pending'
    | 'waiting'
    | 'tools'
    | 'models'
    | 'model_disputes'
    | 'model_estimated'
    | 'connections',
    number
  >
interface Data {
  portfolio: Portfolio[]
  review_work: {
    pending: number
    submitted: number
    shortfall: number
    missing_evidence: number
    awaiting_owner: number
    owner_focus: string | null
    conflicts: number
    focus: string | null
  } | null
  samples: Sample[]
  trend: { day: string; total: number }[]
  events: { id: number; action: string; role: string; created_at: string }[]
  cases: { id: string; title: string; sample_id: string }[]
}
const events: Record<string, string> = {
  'session.login': '登录工作台',
  'session.switch': '切换工作区',
  'session.logout': '退出登录',
  'reviews.dispatch': '发起问卷',
  'reviews.claim': '领取专家答卷',
  'reviews.save': '保存答卷草稿',
  'reviews.submit': '封存专家答卷',
  'reviews.revoke': '撤回邀请',
  'reviews.reassign': '改派答卷',
  'reviews.remind': '站内提醒',
  'reviews.decline': '专家回避',
  'evaluation.run': '执行金标评测',
  'case.create': '新建问题单',
  'optimization.create': '冻结开发集',
  'optimization.automate': '提交后台调优',
  'optimization.auto_step': '执行自动回放',
  'optimization.auto_gate': '执行独立验收',
  'optimization.auto_failed': '后台迭代异常',
  'optimization.stop': '停止调优',
  'service.feedback': '登记服务反馈',
  'service.link': '创建反馈链接',
  'comparison.save': '保存对齐版本',
  'rubric.publish': '发布金标规则',
  'voice.contract.publish': '发布客服项目合同',
  'voice.call.import': '导入客服通话',
  'voice.labels.save': '保存通话标注',
  'voice.intent.publish': '启用意图规则',
  'voice.flow.draft': '保存处理流程草稿',
  'voice.flow.publish': '启用意图处理流程',
  'voice.flow.pause': '暂停意图处理流程',
  'voice.work.record': '记录处理结果',
  'voice.cycle.start': '启动意图迭代',
  'voice.cycle.observe': '复核意图进度',
  'voice.cycle.close': '结束意图迭代',
}
function PanelHeader({ title, href, action }: { title: string; href: string; action: string }) {
  return (
    <header className={styles.panelHeader}>
      <h2>{title}</h2>
      <a href={href}>
        {action}
        <ArrowUpRight size={15} aria-hidden />
      </a>
    </header>
  )
}

function ActionLink({
  href,
  icon: Icon,
  title,
  detail,
}: {
  href: string
  icon: LucideIcon
  title: string
  detail: string
}) {
  return (
    <a href={href}>
      <Icon aria-hidden />
      <div>
        <b>{title}</b>
        <small>{detail}</small>
      </div>
      <ChevronRight aria-hidden />
    </a>
  )
}

function Coverage({ t }: { t: Portfolio }) {
  const valid =
    Number.isSafeInteger(t.known) && Number.isSafeInteger(t.samples) && t.known >= 0 && t.known <= t.samples
  const coverage = valid && t.samples ? (100 * t.known) / t.samples : 0
  return (
    <section className={'panel ' + styles.coverage}>
      <PanelHeader title="时点证据覆盖" href="#ontology" action="证据图谱" />
      {!valid ? (
        <p role="alert">时点证据数据不完整</p>
      ) : (
        <>
          <div className={styles.ring}>
            <svg viewBox="0 0 160 160" aria-hidden="true">
              <circle cx="80" cy="80" r="68" fill="none" stroke="#e3eee9" strokeWidth="14" />
              <circle
                cx="80"
                cy="80"
                r="68"
                fill="none"
                stroke="#0b8869"
                strokeWidth="14"
                pathLength="100"
                strokeDasharray={coverage + ' ' + (100 - coverage)}
                transform="rotate(-90 80 80)"
              />
            </svg>
            <div>
              <strong>{t.samples ? Math.round(coverage) + '%' : '—'}</strong>
              <span>可核验比例</span>
            </div>
          </div>
          <div className={styles.legend}>
            <div>
              <i />
              回执可核验<b>{t.known}</b>
            </div>
            <div>
              <i />
              待补证<b>{t.samples - t.known}</b>
            </div>
          </div>
          <p>
            {t.mode === 'io'
              ? '仅有输入输出，内部业务状态保持未知。'
              : '以回复时点为准，缺证样本单独跟进。'}
          </p>
        </>
      )}
    </section>
  )
}

function Samples({ samples, tenant }: { samples: Sample[]; tenant: string }) {
  const [priority, setPriority] = useState(false)
  const rows = priority ? samples.filter((x) => (x.score ?? 0) >= 80) : samples
  return (
    <section className={'panel ' + styles.list}>
      <PanelHeader title="优先复核的样本" href={'#' + sampleDrill(tenant, 'all')} action="全部数据" />
      <div className={styles.listControls}>
        <span>按优先分排序 · 最多展示 6 条</span>
        <label>
          <input type="checkbox" checked={priority} onChange={(e) => setPriority(e.target.checked)} />
          仅看 80 分及以上
        </label>
      </div>
      <div className={styles.rows}>
        <div className={styles.head}>
          <span>样本 / 场景</span>
          <span>轮次</span>
          <span>优先分</span>
          <span>不确定性</span>
          <span>证据</span>
        </div>
        {rows.map((x) => {
          const known =
            x.meta.complete !== false && ['PENDING', 'CONFIRMED', 'REJECTED'].includes(x.meta.status || '')
          return (
            <a className={styles.sample} key={x.id} href={'#samples/' + encodeURIComponent(x.id)}>
              <div>
                <b>{x.title}</b>
                <small>
                  {x.id} · {x.tags.slice(0, 2).join(' / ')}
                </small>
              </div>
              <span className={styles.turns}>{x.turns} 轮</span>
              <div className={styles.score}>
                <span>{x.score ?? '—'}</span>
                <i>
                  <i style={{ width: Math.max(0, Math.min(100, x.score ?? 0)) + '%' }} />
                </i>
              </div>
              <span className={styles.uncertainty}>{formatUncertainty(x.uncertainty)}</span>
              <span className={'badge ' + (known ? 'good' : 'warn')}>{known ? '可核验' : '待补证'}</span>
              <ChevronRight size={14} />
            </a>
          )
        })}
        {!rows.length && (
          <div className="empty">
            {priority ? (
              '暂无达到门槛的样本。'
            ) : (
              <>
                还没有样本。<a href="#connections">接入业务数据</a>
              </>
            )}
          </div>
        )}
      </div>
    </section>
  )
}
function Activity({ data }: { data: Data }) {
  const [today] = useState(() => Date.now())
  const days = Array.from({ length: 7 }, (_, i) => {
    const day = new Date(today - (6 - i) * 86400000).toISOString().slice(0, 10)
    return { day, total: data.trend.find((x) => x.day === day)?.total ?? 0 }
  })
  const max = Math.max(1, ...days.map((x) => x.total))
  return (
    <section className="panel">
      <header className={styles.panelHeader}>
        <h2>近七天操作量</h2>
        <span className="muted">按 UTC 统计</span>
      </header>
      <div className={styles.chart} role="group" aria-label="近七天每日操作次数">
        {days.map(({ day, total }) => (
          <div key={day}>
            <b>{total}</b>
            <i style={{ height: (total / max) * 76 + 'px' }} />
            <time dateTime={day}>{day.slice(5).replace('-', '/')}</time>
          </div>
        ))}
      </div>
    </section>
  )
}
export default function Dashboard({ api, user, session, view, switchTenant, go, refresh }: WorkspaceProps) {
  const state = useResource<Data>(api, '/api/dashboard')
  const d = state.data
  if (!d) return <Pending {...state} />
  const t = d.portfolio.find((x) => x.id === user.tenant)
  if (!t)
    return (
      <p className="err" role="alert">
        当前租户不可用，请重新登录。
      </p>
    )
  if (view === 'guide') return <Guide t={t} />
  const work = d.review_work ?? {
    pending: 0,
    submitted: 0,
    shortfall: 0,
    conflicts: 0,
    missing_evidence: 0,
    awaiting_owner: 0,
    owner_focus: null,
    focus: null,
  }
  const queue = work.focus ? 'reviews/progress/' + encodeURIComponent(work.focus) : 'reviews'
  const nextReview = work.pending
    ? '回收专家判断'
    : work.shortfall
      ? '核对指派缺口'
      : work.conflicts
        ? '查看争议'
        : work.missing_evidence
          ? '核对缺证样本'
          : work.awaiting_owner
            ? '查看复核进度'
            : '选择独立评测样本'
  const nextHint = work.pending
    ? work.pending + ' 份独立判断待回收'
    : work.shortfall
      ? '仍缺 ' + work.shortfall + ' 份独立指派'
      : work.conflicts
        ? work.conflicts + ' 条争议待处理'
        : work.missing_evidence
          ? work.missing_evidence + ' 条样本需补充材料'
          : work.awaiting_owner
            ? work.awaiting_owner + ' 题复核受阻'
            : '根据场景和优先分发起问卷'
  const full = t.mode === 'full'
  return (
    <div className={styles.page}>
      <PageHeader
        title="FDE 大盘"
        inGrid
        className={styles.hero}
        artwork={<ContourLandscape className={styles.landscape} />}
        description={
          <>
            当前租户 · {t.name}
            {t.industry && !t.name.includes(t.industry) && ' · ' + t.industry} ·{' '}
            {full ? '样本、评测与调优进度' : '样本、评测与待补证项'}
          </>
        }
        actions={
          <div className="row">
            <a className="btn" href="#modeling">
              <Blocks size={16} aria-hidden />
              业务建模
            </a>
            <a className="btn" href="#reviews/select/new">
              <Plus size={16} aria-hidden />
              发起问卷评测
            </a>
            <a className="btn primary" href={full ? '#automation' : '#optimization/new'}>
              <Repeat2 size={16} aria-hidden />
              {full ? '自动迭代' : '生成补证清单'}
            </a>
          </div>
        }
      />
      <div className={styles.kpis}>
        <MetricCard
          icon={Database}
          label="业务样本"
          value={t.samples.toLocaleString('zh-CN')}
          href={'#' + sampleDrill(t.id, 'all')}
          detail={`优先分 ≥ 80 的样本 ${t.ready} 条`}
        />
        <MetricCard
          tone="blue"
          icon={Award}
          label="冻结金标"
          value={t.gold.toLocaleString('zh-CN')}
          href="#insights"
          detail={`累计评测 ${t.evaluations} 次`}
        />
        <MetricCard
          tone="violet"
          icon={ClipboardCheck}
          label="待收专家判断"
          value={work.pending.toLocaleString('zh-CN')}
          href={'#' + queue}
          detail={
            <>
              我发起的问卷 · 已交 {work.submitted} 份
              {work.shortfall ? ' · 缺 ' + work.shortfall + ' 份' : ''} · 争议 {work.conflicts} 条
            </>
          }
        />
        <MetricCard
          tone="amber"
          icon={MessageSquareWarning}
          label="跟进中的问题"
          value={t.open.toLocaleString('zh-CN')}
          href="#cases"
          detail={`已发起 ${t.campaigns} 次问卷`}
        />
      </div>
      {work.awaiting_owner > 0 && work.owner_focus && (
        <aside className="rev-owner-note" aria-label="复核受阻">
          <div>
            <b>{work.awaiting_owner} 题复核受阻</b>
            <span>我发起的问卷中，部分题目已收齐初标，原金标负责人当前无法复核。</span>
          </div>
          <a className="rev-owner-link" href={'#reviews/progress/' + encodeURIComponent(work.owner_focus)}>
            查看受阻问卷
          </a>
        </aside>
      )}
      {t.model_disputes > 0 && (
        <section className="usage-notice" aria-label="模型用量待核对">
          <div>
            <strong>当前租户有 {t.model_disputes} 笔用量争议</strong>
            <p>相关方案已暂停新增申请。请管理员核对模型回执，确认用量不会重新调用模型。</p>
          </div>
          <a href={'#' + usagePath(t.id, 'model_disputes')}>查看争议台账</a>
        </section>
      )}
      <PortfolioAnalysis
        portfolio={d.portfolio}
        current={t}
        {...{ api, user, switchTenant, go, refresh }}
      />
      <div className={styles.columns}>
        <Samples samples={d.samples} tenant={t.id} />
        <Coverage t={t} />
        <section className={'panel ' + styles.actions}>
          <PanelHeader title="待办与下一步" href="#guide" action="流程指引" />
          {d.cases.slice(0, 2).map((c) => (
            <ActionLink
              key={c.id}
              href={'#cases/' + c.id}
              icon={MessageSquareWarning}
              title={c.title}
              detail={c.sample_id + ' · 查看问题进展'}
            />
          ))}
          <ActionLink
            href={work.focus ? '#' + queue : '#reviews/select/new'}
            icon={ClipboardCheck}
            title={nextReview}
            detail={nextHint}
          />
          <ActionLink
            href={full ? '#automation' : '#insights'}
            icon={full ? Workflow : ChartNoAxesCombined}
            title={full ? '自动回放与独立验收' : '复核可见回复'}
            detail={
              full
                ? '已有 ' + t.runs + ' 个调优任务，' + t.waiting + ' 项待审批'
                : '内部状态不可核验，单列缺证项目'
            }
          />
          {full && (
            <ActionLink
              href={
                t.traffic_pending > 0
                  ? '#experiments//' + encodeURIComponent(t.id) + '/traffic_pending'
                  : '#experiments'
              }
              icon={FlaskConical}
              title="实验与审批"
              detail={
                Number.isSafeInteger(t.active) && Number.isSafeInteger(t.traffic_pending)
                  ? t.active + ' 项已核实分流 · ' + t.traffic_pending + ' 项回执待核对'
                  : '分流回执数据不完整'
              }
            />
          )}
        </section>
        <Activity data={d} />
        <section className="panel">
          <PanelHeader title="租户概览" href="#workspace" action="目标系统" />
          <div className="table-wrap">
            <table className={styles.portfolio}>
              <thead>
                <tr>
                  <th>租户</th>
                  <th>样本</th>
                  <th>租户待收</th>
                  <th>待跟进</th>
                  <th>工作区</th>
                </tr>
              </thead>
              <tbody>
                {d.portfolio.map((x) => (
                  <tr key={x.id}>
                    <td>
                      {x.name}
                      <small>{x.mode === 'full' ? '全轨迹' : '仅输入输出'}</small>
                    </td>
                    <td data-label="样本">{x.samples}</td>
                    <td data-label="租户待收">{x.pending}</td>
                    <td data-label="待跟进">{x.open}</td>
                    <td>
                      {x.id === t.id ? (
                        <span className="badge good">当前租户</span>
                      ) : (
                        <button className="ghost" onClick={() => switchTenant(x.id)}>
                          进入工作区
                          <ArrowRight size={14} />
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        <section className="panel">
          <PanelHeader title="最近操作" href="#audit" action="操作审计" />
          {!d.events.length && <p className="empty">暂无操作记录</p>}
          {d.events.slice(0, 5).map((ev) => (
            <div key={ev.id} className={styles.event}>
              <b>{events[ev.action] || ev.action}</b>
              <small>
                {session.roles[ev.role as keyof typeof session.roles] || ev.role} ·{' '}
                {new Date(ev.created_at).toLocaleTimeString('zh-CN', {
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </small>
            </div>
          ))}
        </section>
      </div>
    </div>
  )
}
