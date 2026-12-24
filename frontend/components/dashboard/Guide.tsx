import { ArrowRight, Cable, ClipboardCheck } from 'lucide-react'
import type { Portfolio } from '../Dashboard'
import { PageHeader } from '../ui/PageHeader'
import styles from './Guide.module.css'

type Step = readonly [path: string, title: string, description: string]
const setup: Step[] = [
  ['connections', '绑定目标系统', '接入系统，核对数据来源与授权。'],
  ['ontology', '校验本体与证据', '对齐请求、对话和回复时点的状态。'],
  ['models', '检查模型与额度', '核对判定模型、规则与可用额度。'],
  ['samples', '检查可评样本', '定位原话、状态和回执之间的变化。'],
]
const evaluate: Step[] = [
  ['reviews', '发起专家评测', '根据场景筛选样本，分发独立问卷。'],
  ['insights', '复核金标与评测', '核对冻结金标与未知项，检查评测覆盖率。'],
]
const iterate: Step[] = [
  ['automation', '启动自动迭代', '冻结样本并运行受限搜索，可选独立验收。'],
  ['experiments', '审批、分流与恢复', '核对授权、版本与保护条件，检查恢复回执。'],
]
const supplement: Step[] = [['optimization/new', '生成补证清单', '整理缺失的业务状态和可见时间。']]

function Steps({ items, start }: { items: Step[]; start: number }) {
  return (
    <ol className={styles.steps} start={start}>
      {items.map(([path, title, description], index) => (
        <li key={path}>
          <a href={'#' + path}>
            <span>{String(start + index).padStart(2, '0')}</span>
            <div>
              <b>{title}</b>
              <small>{description}</small>
            </div>
            <ArrowRight size={16} aria-hidden />
          </a>
        </li>
      ))}
    </ol>
  )
}

export function Guide({ t }: { t: Portfolio }) {
  const full = t.mode === 'full'
  const records = [
    ['样本', t.samples],
    ['专家问卷', t.campaigns],
    ['已交指派', t.submitted],
    ['金标样本', t.gold],
    ['评测', t.evaluations],
    ['调优运行', t.runs],
    ['实验中', t.active],
  ] as const
  return (
    <div className="stack">
      <PageHeader
        title="流程指引"
        inGrid
        description={
          full
            ? '独立评测、审批和版本核验通过后，才能启动本地实验。'
            : '仅有对话时，单列无法核验的结果，等待补证。'
        }
      />
      <div className={'grid2 ' + styles.stages}>
        <section className="panel">
          <h2>
            <Cable size={19} aria-hidden /> 接入与准备
          </h2>
          <Steps items={setup} start={1} />
        </section>
        <section className="panel">
          <h2>
            <ClipboardCheck size={19} aria-hidden /> 验证与交付
          </h2>
          <Steps items={[...evaluate, ...(full ? iterate : supplement)]} start={setup.length + 1} />
        </section>
      </div>
      <section className="panel">
        <h2>当前工作区记录</h2>
        <dl className={styles.records}>
          {records.map(([label, count]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{count?.toLocaleString('zh-CN') ?? '—'}</dd>
            </div>
          ))}
        </dl>
      </section>
    </div>
  )
}
