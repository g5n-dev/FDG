import { PageHeader } from './ui/PageHeader'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  Check,
  MessagesSquare,
  FolderOpen,
  Save,
  Undo2,
  ArrowLeft,
  ArrowUpRight,
  AudioLines,
  BookOpenCheck,
  Building2,
  ChevronRight,
  Database,
  FilePlus2,
  GitBranch,
  Headset,
  ListChecks,
  Network,
  ScanSearch,
  ShieldAlert,
  RefreshCw,
  Sparkles,
  Workflow,
  type LucideIcon,
} from 'lucide-react'
import { ApiError } from '../lib/api'
import { confirmModelReader } from '../../web/session-sync.js'
import { SITE_SCAN } from '../../web/site-scan.js'
import SiteScan, { type SiteSelection } from './SiteScan'
import {
  adjustDraft,
  draftDifferences,
  draftHistory,
  revertedDraftChanges,
  liveDraftChanges,
  reviewDraft,
  restoreDraft,
  sameDraft,
  saveDraft,
  savedDraft,
} from '../../web/model-draft.js'
import type { Api, PageProps } from '../lib/types'
import { methods, Pending, type Rule, type Sample, useResource } from './evidence/shared'
import { base, route, type Projects } from './voice/model'
import s from './Modeling.module.css'

type Target = { id: string; name: string; kind: 'service' | 'business' | 'result'; mode: 'io' | 'full' }
type Evidence = {
  portfolio: { id: string; known: number; samples: number; gold: number }[]
  samples: Sample[]
}
type Plans = {
  saved: { id: string; name: string; revision: number; family: string }[]
  disabled_workflow_ids: string[]
}

function Section({
  icon: Icon,
  title,
  tone,
  children,
  footer,
}: {
  icon: LucideIcon
  title: string
  tone: string
  children: ReactNode
  footer: ReactNode
}) {
  return (
    <section className={s.card} data-tone={tone} aria-label={title}>
      <h2>
        <span className={s.icon}>
          <Icon size={19} />
        </span>
        {title}
      </h2>
      <div className={s.details}>{children}</div>
      <footer>{footer}</footer>
    </section>
  )
}

function Jump({ to, children }: { to: string; children: ReactNode }) {
  return (
    <a className={s.jump} href={'#' + to}>
      {children}
      <ArrowUpRight size={16} />
    </a>
  )
}

type Field = { key: string; label: string }
type Coverage = Field & { count: number }
type Draft = Target & {
  samples: number
  evidence: number
  fields: Coverage[]
  steps: Coverage[]
  gaps: string[]
}
type Discovery = { tenant: string; systems: Draft[]; unassigned: number }
type Platform = 'suite' | 'partial' | 'branches' | 'shared'
type DirectoryKey = { domain: string; id: string; instance_id: string }
type Preview = {
  tenant: string
  platform: Platform
  simulated: boolean
  complete: boolean
  external_calls: number
  pages: { expected: number; received: number[] }
  model_version: string
  manifest: { page: number; version: string; entries: DirectoryKey[] }[]
  systems: {
    instance_id: string
    instance_name: string
    manual_type?: string
    suggestion: { label: string; signals: string[] }
    id: string
    name: string
    domain: string
    paths: string[]
    fields: Field[]
    basis: string[]
  }[]
  candidates: {
    from_instance: string
    to_instance: string
    from_domain: string
    to_domain: string
    from: string
    to: string
    label: string
    field: string
    basis: string
    verified: boolean
  }[]
  gaps: string[]
}

const instance = (domain: string, id: string, scope: string) => JSON.stringify([domain, id, scope])
const keyOf = (item: DirectoryKey) => instance(item.domain, item.id, item.instance_id)
const relation = (a: string, b: string, field: string) => JSON.stringify([[a, b].sort(), field])
const text = (v: unknown) => typeof v === 'string' && !!v.trim()
const texts = (v: unknown) => Array.isArray(v) && v.every(text)
const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const fieldsValid = (rows: Field[]) =>
  Array.isArray(rows) &&
  rows.every((row) => text(row?.key) && text(row?.label)) &&
  new Set(rows.map((row) => row.key)).size === rows.length

function validDirectory(report: Preview, tenant: string, platform: Platform) {
  if (
    !report ||
    report.tenant !== tenant ||
    report.platform !== platform ||
    report.simulated !== true ||
    report.external_calls !== 0 ||
    !text(report.model_version) ||
    !/^[a-f0-9]{12}$/.test(report.model_version) ||
    !Array.isArray(report.manifest) ||
    !texts(report.gaps) ||
    !Array.isArray(report.systems) ||
    !Array.isArray(report.candidates)
  )
    return false
  const pages = report.pages
  if (
    !pages ||
    !count(pages.expected) ||
    !pages.expected ||
    !Array.isArray(pages.received) ||
    pages.received.some((n) => !count(n) || n < 1 || n > pages.expected) ||
    new Set(pages.received).size !== pages.received.length ||
    report.complete !== (report.gaps.length === 0) ||
    (report.complete && (platform === 'partial' || pages.received.length !== pages.expected)) ||
    !pages.received.length ||
    report.manifest.length !== pages.received.length
  )
    return false
  // A full list of page numbers alone cannot prove every application reached the view.
  const pending = new Set(pages.received)
  const listed = new Set<string>()
  for (const page of report.manifest) {
    if (
      !page ||
      !pending.delete(page.page) ||
      page.version !== report.model_version ||
      !Array.isArray(page.entries)
    )
      return false
    const seen = new Set<string>()
    for (const item of page.entries) {
      if (!item || !text(item.id) || !text(item.domain) || !text(item.instance_id)) return false
      const key = keyOf(item)
      if (seen.has(key)) return false
      seen.add(key)
      listed.add(key)
    }
  }
  const instances = new Map<string, string>()
  const systems = new Map<string, Field[]>()
  for (const item of report.systems) {
    if (
      !item ||
      !text(item.id) ||
      !text(item.domain) ||
      !text(item.instance_id) ||
      !text(item.instance_name) ||
      item.manual_type !== undefined ||
      (instances.has(item.instance_id) && instances.get(item.instance_id) !== item.instance_name) ||
      !text(item.name) ||
      !texts(item.paths) ||
      !item.paths.length ||
      !texts(item.basis) ||
      !item.basis.length ||
      !fieldsValid(item.fields) ||
      !text(item.suggestion?.label) ||
      !texts(item.suggestion?.signals) ||
      (item.suggestion.label !== '待确认' && !item.suggestion.signals.length)
    )
      return false
    const key = keyOf(item)
    if (!listed.delete(key)) return false
    instances.set(item.instance_id, item.instance_name)
    systems.set(key, item.fields)
  }
  if (listed.size) return false
  // Both endpoints must declare the same key and belong to the same installation.
  const expected = new Set<string>()
  report.systems.forEach((left, index) => {
    for (const right of report.systems.slice(index + 1)) {
      if (left.instance_id !== right.instance_id) continue
      for (const field of left.fields) {
        if (right.fields.some((f) => f.key === field.key && f.label === field.label))
          expected.add(relation(keyOf(left), keyOf(right), field.key))
      }
    }
  })
  for (const link of report.candidates) {
    if (!link || link.verified !== false || !text(link.basis)) return false
    const a = instance(link.from_domain, link.from, link.from_instance)
    const b = instance(link.to_domain, link.to, link.to_instance)
    if (
      !expected.delete(relation(a, b, link.field)) ||
      ![a, b].every((k) => systems.get(k)?.some((f) => f.key === link.field && f.label === link.label))
    )
      return false
  }
  return expected.size === 0
}

function validDraft(data: Discovery, tenant: string, targets: Target[]) {
  if (data?.tenant !== tenant || !count(data.unassigned) || !Array.isArray(data.systems)) return false
  const catalog = new Map(targets.map((t) => [t.id, t]))
  for (const item of data.systems) {
    const target = catalog.get(item?.id)
    if (
      !target ||
      item.kind !== target.kind ||
      item.mode !== target.mode ||
      !text(item.name) ||
      !count(item.samples) ||
      !count(item.evidence) ||
      item.evidence > item.samples ||
      !texts(item.gaps) ||
      ![item.fields, item.steps].every(
        (rows) => fieldsValid(rows) && rows.every((r) => count(r.count) && r.count <= item.samples),
      )
    )
      return false
    catalog.delete(item.id)
  }
  // Result-only systems may require a separate grant and be absent.
  return [...catalog.values()].every((t) => t.kind === 'result')
}

function Gaps({ items }: { items: string[] }) {
  return items.length ? (
    <div className={s.gaps}>
      {items.map((gap) => (
        <div key={gap}>{gap}</div>
      ))}
    </div>
  ) : null
}

type DraftEdit = { request: string; response: string; report: Preview }
type Suggestion = { key: string; label: string }

function DraftConversation({
  changeCount,
  status,
  locate,
  original,
  report,
  scope,
  edits,
  update,
  onTyping,
}: {
  changeCount: number
  status: string
  locate: (key: string) => void
  original: Preview
  onTyping: (active: boolean, pendingInput: boolean) => void
  report: Preview
  scope: string
  edits: DraftEdit[]
  update: (edits: DraftEdit[]) => void
}) {
  const input = useRef<HTMLInputElement>(null)
  const [text, setText] = useState('')
  const [notice, setNotice] = useState('')
  const [choices, setChoices] = useState<Suggestion[]>([])
  const target = report.systems.find((item) => !scope || item.instance_id === scope)
  const timeline = useMemo(() => draftHistory(original, edits, scope), [original, edits, scope])
  const { visible } = timeline
  const last = visible.at(-1)
  const live = last ? liveDraftChanges(original, timeline.previous, report, scope) : []
  const result = useRef<HTMLDivElement>(null)
  const reveal = useRef(false)
  useEffect(() => {
    if (reveal.current) {
      result.current?.scrollIntoView({ block: 'nearest' })
      reveal.current = false
    }
  }, [edits])
  const examples = target
    ? [
        ['改名', '把' + target.name + '改名为' + (target.name === '售后中心' ? '客户支持' : '售后中心')],
        [
          '改类型',
          '把' +
            target.name +
            '的类型改为' +
            ((target.manual_type ?? target.suggestion.label) === '工单管理' ? '智能客服' : '工单管理'),
        ],
      ]
    : []
  const pair = report.candidates.find((item) => !scope || item.from_instance === scope)
  if (pair) {
    const names = new Map(report.systems.map((item) => [keyOf(item), item.name]))
    const from = names.get(instance(pair.from_domain, pair.from, pair.from_instance))
    const to = names.get(instance(pair.to_domain, pair.to, pair.to_instance))
    if (from && to) examples.push(['取消关联', '取消' + from + '和' + to + '的关联'])
  }
  const unsent = Boolean(text.trim() && !notice)
  function compose(value: string) {
    onTyping(Boolean(value.trim()), Boolean(value.trim()))
    setText(value)
    setNotice('')
    setChoices([])
  }
  function apply(choice = '') {
    const answer = adjustDraft(report, scope, text, choice, original)
    if (!answer.ok) {
      onTyping(true, false)
      setNotice(answer.message)
      setChoices(answer.choices)
      return
    }
    reveal.current = true
    update([...edits, { request: text.trim(), response: answer.message, report: answer.report }])
    compose('')
    input.current?.focus({ preventScroll: true })
  }
  function restore(reset: boolean) {
    reveal.current = true
    update(timeline.restore(reset))
    compose('')
    input.current?.focus({ preventScroll: true })
  }
  return (
    <section className={s.conversation} aria-label="对话调整">
      <div className={s.chatTitle}>
        <h4>
          <MessagesSquare size={18} aria-hidden />
          对话调整
        </h4>
        <span>
          {scope ? target?.instance_name : '全部实例'} · {changeCount} 项调整
        </span>
      </div>
      <div className={s.transcript} role="log" aria-label="草稿调整记录" aria-live="polite">
        {last && (
          <>
            {visible.length > 1 && (
              <details>
                <summary>之前的 {visible.length - 1} 条记录</summary>
                {visible.slice(0, -1).map((entry, i) => (
                  <div key={i}>
                    <span>{entry.request}</span>
                    <b>{entry.response}</b>
                  </div>
                ))}
              </details>
            )}
            <div key={visible.length}>
              <span>{last.request}</span>
              <b>
                <Check size={16} aria-hidden />
                {last.response}
              </b>
            </div>
          </>
        )}
      </div>
      <div ref={result} className={s.result}>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            if (text.trim()) apply()
          }}
        >
          <input
            ref={input}
            type="text"
            autoComplete="off"
            aria-label="对话调整草稿"
            maxLength={160}
            value={text}
            onChange={(e) => compose(e.target.value)}
            placeholder="例如，把客服改名为售后中心"
          />
          <button className="primary" type="submit" disabled={!text.trim()}>
            <ArrowUpRight size={17} aria-hidden />
            应用调整
          </button>
        </form>
        {live.length > 0 && (
          <section className={s.live} aria-label="即时预览" aria-live="polite">
            <header>
              <b>
                <Network size={16} aria-hidden />
                即时预览
              </b>
              <small>{status}</small>
            </header>
            {live.map(({ app, peers, removed }) => (
              <div key={keyOf(app)} className={s.liveRow}>
                <div>
                  <strong>
                    {app.instance_name} · {app.name}
                  </strong>
                  <span>
                    {app.manual_type && <>人工类型 · {app.manual_type}　</>}AI 建议 · {app.suggestion.label}
                  </span>
                  {peers.map((peer) => (
                    <span key={keyOf(peer)}>候选关联 ↔ {peer.name}</span>
                  ))}
                  {removed.map((peer) => (
                    <span key={keyOf(peer)} className={s.unlinked}>
                      已移除与{peer.name}的候选关联
                    </span>
                  ))}
                  {!peers.length && !removed.length && <span>暂无候选关联</span>}
                </div>
                <button type="button" onClick={() => locate(keyOf(app))}>
                  查看系统卡片
                  <ChevronRight size={15} aria-hidden />
                </button>
              </div>
            ))}
          </section>
        )}
      </div>
      {notice && (
        <div role={choices.length ? 'status' : 'alert'} className={s.chatNotice}>
          {notice}
        </div>
      )}
      {choices.length > 0 ? (
        <div role="group" aria-label="选择要调整的对象" className={s.choices}>
          {choices.map((choice) => (
            <button key={choice.key} type="button" onClick={() => apply(choice.key)}>
              {choice.label}
            </button>
          ))}
        </div>
      ) : (
        <div className={s.chatTools}>
          <div role="group" aria-label="填入示例">
            {examples.map(([label, value]) => (
              <button
                key={label}
                disabled={unsent}
                title={value}
                type="button"
                onClick={() => {
                  compose(value)
                  input.current?.focus()
                  input.current?.select()
                }}
              >
                {label}
              </button>
            ))}
          </div>
          <div>
            <button type="button" disabled={unsent || !last} onClick={() => restore(false)}>
              <Undo2 size={15} aria-hidden />
              撤销上一步
            </button>
            <button type="button" disabled={unsent || !last} onClick={() => restore(true)}>
              恢复扫描结果
            </button>
          </div>
        </div>
      )}
      <small>
        {unsent
          ? '切换、撤销或重扫前，请先应用或清空输入。'
          : scope
            ? '撤销和恢复只影响' + target?.instance_name + '。要操作整个草稿，请切换到全部实例。'
            : '本地解析，调整立即显示。撤销和恢复作用于全部实例。刷新或重扫会清空未保存的调整。'}
      </small>
    </section>
  )
}

const differenceLabels = { name: '改名', type: '类型', removed: '移除关联' }

function DraftComparison({
  rows,
  reverted = [],
  outside,
  disabled,
  showAll,
  complete,
  proposal,
}: {
  rows: ReturnType<typeof draftDifferences>
  reverted?: ReturnType<typeof draftDifferences>
  outside: number
  disabled: boolean
  showAll?: () => void
  proposal?: { blocked: number; adopt: () => void }
  complete: boolean
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  const title = proposal ? '旧版调整核对' : '调整对照'
  const reviewing = Boolean(proposal)
  useEffect(() => {
    if (reviewing) heading.current?.focus()
  }, [reviewing])
  return (
    <section className={s.comparison} aria-label={title} data-review={reviewing}>
      <h4 ref={heading} tabIndex={-1}>
        {title}{' '}
        <span>
          {reviewing ? '可复核' : '共'} {rows.length} 项
        </span>
      </h4>
      {proposal && (
        <p className={s.reviewNote}>
          隔离 {proposal.blocked}{' '}
          条旧记录。系统或关联依据有变化、范围不一致或缺少旧依据时，不会带回对应内容。
          {rows.length
            ? '以下是拟采用的调整，尚未改动当前草稿。'
            : '没有可带回的调整，可在本次扫描结果上重新修改。'}
        </p>
      )}
      <ul>
        {rows.map((row) => (
          <li
            key={row.key}
            data-difference={proposal ? undefined : row.kind}
            data-proposal={proposal ? row.kind : undefined}
          >
            <div className={s.compareMeta}>
              <b>{row.instanceName}</b>
              <span>{differenceLabels[row.kind]}</span>
              <small>{row.title}</small>
            </div>
            <div className={s.compareValue}>
              <span>{row.before}</span>
              <span aria-label="调整为" role="img">
                →
              </span>
              <strong>{proposal && row.kind === 'removed' ? '拟移除候选关联' : row.after}</strong>
            </div>
          </li>
        ))}
      </ul>
      {reverted.length > 0 && (
        <p className={s.reviewNote}>
          保存后将移除 {reverted.length} 项已存调整 ·{' '}
          {reverted.map((row) => row.instanceName + ' · ' + row.title).join('、')}
        </p>
      )}
      {proposal && rows.length > 0 && (
        <div className={s.reviewFooter}>
          <small>采用后可撤销。确认保存才会覆盖旧版。</small>
          <button type="button" className="primary" disabled={disabled} onClick={proposal.adopt}>
            采用可复核调整
          </button>
        </div>
      )}
      {outside > 0 && showAll && (
        <div className={s.outside}>
          <span role="status">
            范围外 {outside} 项。{complete ? '保存将包含全部实例的调整。' : '部分目录只能在本页调整。'}
          </span>
          <button
            type="button"
            disabled={disabled}
            onClick={() => {
              showAll()
              heading.current?.focus()
            }}
          >
            查看全部调整
          </button>
        </div>
      )}
    </section>
  )
}

function PlatformDraft({
  report: original,
  api,
  revoke,
  unsent,
  setUnsent,
  setWriting,
}: {
  unsent: boolean
  setUnsent: (active: boolean) => void
  setWriting: (active: boolean) => void
  report: Preview
  api: Api
  revoke: (message: string) => void
}) {
  const [edits, setEdits] = useState<DraftEdit[]>([])
  const report = edits.at(-1)?.report ?? original
  const [saved, setSaved] = useState(() => savedDraft(original))
  const [loaded, setLoaded] = useState(false)
  const cards = useRef(new Map<string, HTMLElement>())
  const [proposal, setProposal] = useState<{ report: Preview | null; blocked: number } | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [typing, setTyping] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const rebuildButton = useRef<HTMLButtonElement>(null)
  const cancelButton = useRef<HTMLButtonElement>(null)
  const outcome = useRef<HTMLDivElement>(null)
  const focusOutcome = useRef(false)
  const [unverifiedSave, setUnverifiedSave] = useState(false)
  useEffect(() => {
    if (confirm) cancelButton.current?.focus()
    if (!busy && focusOutcome.current) {
      focusOutcome.current = false
      outcome.current?.focus({ preventScroll: true })
      outcome.current?.scrollIntoView({ block: 'center' })
    }
  }, [confirm, busy])
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  const [scope, select] = useState('')
  const differences = draftDifferences(original, report)
  const changed = differences.length > 0
  const reverted = loaded && changed ? revertedDraftChanges(original, saved.report, report) : []
  const outside = scope
    ? [...differences, ...reverted].filter((item) => item.instanceId !== scope).length
    : 0
  const matches = loaded && sameDraft(original, saved.report, report)
  const blocked = Boolean(busy || typing || !original.complete || saved.invalid)
  const canSave = !blocked && !outside && changed && !matches && (!saved.report || loaded)
  const canRebuild = Boolean(saved.repairable && original.complete && !scope && !busy && !typing && changed)
  const canReview = saved.outdated && !blocked && !scope && !changed
  const version = 'v' + saved.revision
  const status =
    busy ||
    (unverifiedSave
      ? '保存结果待核对'
      : matches
        ? '已保存 · ' + version
        : changed
          ? '调整未保存'
          : saved.report
            ? '已有个人草稿 · ' + version
            : saved.repairable
              ? '草稿待核对 · ' + version
              : '未保存')
  const help = !original.complete
    ? '部分目录仅支持当页调整。'
    : typing
      ? '请先应用调整或清空输入。'
      : saved.repairable
        ? '已暂停载入和普通保存。可从当前扫描结果重新调整。'
        : saved.report && !loaded && changed
          ? '请先撤销本页调整或恢复扫描结果，再载入已有版本。'
          : matches
            ? '仅本人可见。重新扫描后可手动载入。'
            : saved.report && !changed
              ? '载入后可继续修改。扫描结果不会自动套用草稿。'
              : '仅保存本人在当前租户和平台的调整，不绑定系统。'
  function update(next: DraftEdit[]) {
    if (pending.current) return
    setError('')
    setConfirm(false)
    setUnverifiedSave(false)
    if (!next.length) setLoaded(false)
    setProposal(null)
    setEdits(next)
  }
  async function review(adopting: boolean) {
    if (pending.current || !canReview || (adopting && !proposal?.report)) return
    const controller = new AbortController()
    pending.current = controller
    setBusy(adopting ? '正在复核旧版调整…' : '正在核对旧版调整…')
    setError('')
    setConfirm(false)
    try {
      const result = await reviewDraft(
        api,
        original,
        saved.revision,
        controller.signal,
        adopting && proposal ? proposal : undefined,
      )
      if (controller.signal.aborted) return
      if (!adopting) {
        setProposal(result)
      } else if (result.report) {
        setProposal(null)
        setEdits([
          {
            request: '采用旧版调整 · ' + version,
            response: '已更新当前预览，隔离 ' + result.blocked + ' 条旧记录，尚未保存。',
            report: result.report,
          },
        ])
      }
    } catch (cause) {
      if (controller.signal.aborted) return
      setProposal(null)
      if (cause instanceof ApiError && [401, 403].includes(cause.status)) {
        revoke(cause.message)
        return
      }
      const reason =
        cause instanceof Error && !(cause instanceof TypeError) ? cause.message : '网络连接失败，请重试。'
      setError('旧版调整未采用。' + reason)
    } finally {
      pending.current = null
      if (!controller.signal.aborted) setBusy('')
    }
  }
  async function persist(saving: boolean, rebuilding = false) {
    if (pending.current) return
    if (rebuilding) {
      if (!confirm || !canRebuild) return
      focusOutcome.current = true
    } else if (saving ? !canSave : blocked || !saved.report || changed) return
    const controller = new AbortController()
    pending.current = controller
    setUnverifiedSave(false)
    if (saving) setWriting(true)
    setBusy(rebuilding ? '正在重建并核对…' : saving ? '正在保存并核对…' : '正在核对个人草稿…')
    setConfirm(false)
    setError('')
    try {
      const result = saving
        ? await saveDraft(api, original, report, saved.revision, controller.signal)
        : await restoreDraft(api, original, saved.revision, controller.signal)
      if (controller.signal.aborted || !result.report) return
      if (!saving) {
        select('')
        setEdits([
          ...edits,
          {
            request: '载入个人草稿 · ' + version,
            response: '已恢复本版调整。系统卡片和候选关系已更新。',
            report: result.report,
          },
        ])
      }
      setSaved(result)
      setLoaded(true)
    } catch (cause) {
      if (controller.signal.aborted) return
      if (cause instanceof ApiError && [401, 403].includes(cause.status)) {
        revoke(cause.message)
        return
      }
      const reason =
        cause instanceof Error && !(cause instanceof TypeError) ? cause.message : '网络连接失败，请重试。'
      setUnverifiedSave(saving)
      setError((saving ? '保存结果未核对。' : '草稿未载入。') + reason)
    } finally {
      pending.current = null
      if (!controller.signal.aborted) {
        if (saving) setWriting(false)
        setBusy('')
      }
    }
  }
  const sourceNames = new Map(original.systems.map((item) => [keyOf(item), item.name]))

  const names = new Map(report.systems.map((item) => [keyOf(item), item.name]))
  const instances = new Map(report.systems.map((item) => [item.instance_id, item.instance_name]))
  const systems = report.systems.filter((x) => !scope || x.instance_id === scope)
  const links = report.candidates.filter((x) => !scope || x.from_instance === scope)
  const multiple = instances.size > 1
  return (
    <section className={s.preview} aria-label="模拟平台模型草稿">
      <header className={s.directoryTitle}>
        <div>
          <h3>
            模拟平台模型草稿{' '}
            <em data-incomplete={!report.complete}>{report.complete ? '完整目录' : '部分目录'}</em>
          </h3>
          <p>
            共 {report.systems.length} 套系统 · {new Set(report.systems.map((item) => item.domain)).size}{' '}
            个域名 · 已读取 {report.pages.received.length} / {report.pages.expected} 页
          </p>
        </div>
        <small>
          扫描版本 <code>{report.model_version}</code>
        </small>
      </header>
      <Gaps items={report.gaps} />
      {multiple && (
        <div className={s.instanceBar}>
          <div className={s.instanceTabs} role="group" aria-label="按业务实例筛选">
            {[['', '全部实例'], ...instances].map(([id, name]) => (
              <button
                key={id}
                type="button"
                aria-pressed={scope === id}
                disabled={Boolean(busy) || unsent}
                onClick={() => {
                  if (scope !== id) {
                    setProposal(null)
                    select(id)
                    setTyping(false)
                    setConfirm(false)
                  }
                }}
              >
                {name}
              </button>
            ))}
          </div>
          <span role="status">
            当前显示 {systems.length} 套系统 · {links.length} 条候选关系
          </span>
        </div>
      )}
      {!!systems.length && (
        <>
          <div inert={Boolean(busy)}>
            <DraftConversation
              key={scope}
              original={original}
              report={report}
              edits={edits}
              update={update}
              scope={scope}
              changeCount={
                scope ? differences.filter((row) => row.instanceId === scope).length : differences.length
              }
              status={status}
              locate={(key) => {
                const card = cards.current.get(key)
                card?.focus({ preventScroll: true })
                card?.scrollIntoView({ block: 'center' })
              }}
              onTyping={(active, pendingInput) => {
                setProposal(null)
                setUnsent(pendingInput)
                setTyping(active)
                setConfirm(false)
              }}
            />
          </div>
          <section className={s.personal} aria-label="个人草稿" aria-busy={Boolean(busy)}>
            {changed && (
              <DraftComparison
                rows={differences}
                reverted={reverted}
                outside={outside}
                complete={original.complete}
                disabled={Boolean(busy) || typing}
                showAll={() => {
                  setConfirm(false)
                  select('')
                }}
              />
            )}
            {proposal && (
              <DraftComparison
                rows={proposal.report ? draftDifferences(original, proposal.report) : []}
                disabled={!canReview}
                complete={original.complete}
                outside={0}
                proposal={{ blocked: proposal.blocked, adopt: () => review(true) }}
              />
            )}
            <div className={s.personalInfo} ref={outcome} tabIndex={-1}>
              <strong role="status" data-saved={matches}>
                {status}
              </strong>
              <small>{help}</small>
              {error && (
                <div role="alert" className={s.chatNotice}>
                  {error}
                </div>
              )}
            </div>
            <div className={s.personalTools}>
              {saved.outdated && (
                <button type="button" disabled={!canReview} onClick={() => review(false)}>
                  <ScanSearch size={16} aria-hidden />
                  查看旧版调整
                </button>
              )}
              <button
                type="button"
                disabled={blocked || !saved.report || changed}
                onClick={() => persist(false)}
              >
                <FolderOpen size={16} aria-hidden />
                载入已存草稿
              </button>
              <button
                type="button"
                className="primary"
                disabled={!canSave || confirm}
                onClick={() => (saved.outdated ? setConfirm(true) : persist(true))}
              >
                <Save size={16} aria-hidden />
                保存个人草稿
              </button>
            </div>
            {saved.repairable ? (
              <div className={s.recovery}>
                <div>
                  <strong role="alert">{saved.message}</strong>
                  <p>
                    {scope
                      ? '请切回全部实例，核对所有分区的调整。'
                      : changed
                        ? '请核对全部实例的调整。重建只保留上方列出的改动。'
                        : '请先通过对话调整，再回到全部实例核对并重建。'}
                  </p>
                </div>
                <button
                  ref={rebuildButton}
                  type="button"
                  disabled={!canRebuild || confirm}
                  onClick={() => setConfirm(true)}
                >
                  <Undo2 size={16} aria-hidden />
                  用当前调整重建
                </button>
              </div>
            ) : (
              !error &&
              saved.message && (
                <div role="alert" className={s.chatNotice}>
                  {saved.message}
                  {saved.outdated && scope && ' 请切回全部实例核对旧版调整。'}
                </div>
              )
            )}
            {confirm && (
              <div className={s.replace}>
                <span>
                  {saved.repairable
                    ? '将用全部实例的当前调整替换个人草稿 ' + version + '。旧版无法恢复，不会绑定或发布。'
                    : '保存后将覆盖旧目录的个人草稿 ' + version + '，旧版无法恢复。'}
                </span>
                <div className={s.personalTools}>
                  <button
                    ref={cancelButton}
                    type="button"
                    onClick={() => {
                      setConfirm(false)
                      if (saved.repairable) requestAnimationFrame(() => rebuildButton.current?.focus())
                    }}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={saved.repairable ? !canRebuild : !canSave}
                    onClick={() => persist(true, !!saved.repairable)}
                  >
                    {saved.repairable ? '确认重建草稿' : '确认覆盖旧版'}
                  </button>
                </div>
              </div>
            )}
          </section>
        </>
      )}
      {!systems.length && <p>当前授权范围未返回应用。</p>}
      <div className={s.systems}>
        {systems.map((item) => (
          <section
            data-application=""
            tabIndex={-1}
            ref={(element) => {
              if (element) cards.current.set(keyOf(item), element)
              else cards.current.delete(keyOf(item))
            }}
            data-edited={Boolean(item.manual_type || item.name !== sourceNames.get(keyOf(item)))}
            key={keyOf(item)}
            className={s.application}
            aria-label={multiple ? item.instance_name + ' · ' + item.name : item.name}
          >
            {multiple && (
              <span className={s.instanceLabel}>
                {item.instance_name} · {item.instance_id}
              </span>
            )}
            <h4>
              {item.name} <small>{item.id}</small>
            </h4>
            {sourceNames.get(keyOf(item)) !== item.name && (
              <small>扫描名称 · {sourceNames.get(keyOf(item))}</small>
            )}
            {item.manual_type && <div className={s.manualType}>人工类型 · {item.manual_type}</div>}
            <b>{item.domain}</b>
            <div className={s.tags}>
              {item.paths.map((path) => (
                <code key={path}>{path}</code>
              ))}
            </div>
            <div className={s.inference}>
              <strong>AI 类型建议 · {item.suggestion.label}</strong>
              <small>
                {item.suggestion.signals.length
                  ? '依据 · ' + item.suggestion.signals.join(' · ')
                  : '可用信息不足，请核对业务用途。'}
              </small>
            </div>
            <h5>候选字段</h5>
            <div className={s.tags}>
              {item.fields.map((field) => (
                <span key={field.key}>
                  {field.label} <code>{field.key}</code>
                </span>
              ))}
            </div>
            {item.basis.map((reason) => (
              <small key={reason}>{reason}</small>
            ))}
          </section>
        ))}
      </div>
      <p>类型建议来自本地分类模型，仅按同一业务实例内的共用字段推测关系。不会绑定系统。</p>
      <h4>候选关系 · 待核对</h4>
      {links.length ? (
        links.map((link) => (
          <div
            data-relation=""
            className={s.connection}
            key={JSON.stringify([
              link.from_instance,
              link.from_domain,
              link.from,
              link.to_domain,
              link.to,
              link.field,
            ])}
          >
            <b>
              {multiple && <span className={s.instanceLabel}>{instances.get(link.from_instance)}</span>}
              {names.get(instance(link.from_domain, link.from, link.from_instance))} 与{' '}
              {names.get(instance(link.to_domain, link.to, link.to_instance))}
            </b>{' '}
            · {link.label} <code>{link.field}</code>
            <small>
              {link.from_domain} · {link.to_domain}
            </small>
            <small>{link.basis}</small>
          </div>
        ))
      ) : (
        <p>
          {original.candidates.some((link) => !scope || link.from_instance === scope)
            ? '当前范围的候选关系已从草稿移除，可撤销调整。'
            : '授权范围内暂无可比对的字段。'}
        </p>
      )}
    </section>
  )
}

function Simulation({ api, tenant }: { api: Api; tenant: string }) {
  const [platform, setPlatform] = useState<Platform>('suite')
  const [requested, start] = useState(false)
  const [revoked, setRevoked] = useState('')
  const [unsent, setUnsent] = useState(false)
  const [writing, setWriting] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRef(false)
  function rescan() {
    setRevoked('')
    if (requested) reload()
    else start(true)
  }
  const previewApi = useCallback<Api>(
    (path, options) => api(path, { ...options, method: 'POST', body: { tenant, platform } }),
    [api, tenant, platform],
  )
  const { data, error, reload } = useResource<Preview>(
    previewApi,
    requested ? '/api/capabilities/discovery/preview' : null,
  )
  useEffect(() => {
    if (requested && !data && !error) return
    if (requested && restoreFocus.current && document.activeElement === document.body) {
      trigger.current?.focus({ preventScroll: true })
    }
    restoreFocus.current = false
  }, [requested, data, error])
  const valid = data && validDirectory(data, tenant, platform)
  return (
    <>
      <div className={s.simulation}>
        <div>
          <h3>平台目录发现</h3>
          <p>无需导入。只读模拟目录，不连接外部平台，也不绑定系统。</p>
          {writing && (
            <p role="status" className={s.writeNotice}>
              正在核对个人草稿。核对结束后可重新扫描或切换授权范围。
            </p>
          )}
        </div>
        <div className={s.actions}>
          <select
            aria-label="模拟授权范围"
            disabled={unsent || writing}
            value={platform}
            onChange={(e) => {
              setRevoked('')
              start(false)
              reload()
              setPlatform(e.target.value as Platform)
            }}
          >
            <option value="suite">完整目录</option>
            <option value="partial">部分目录</option>
            <option value="branches">多实例目录</option>
            <option value="shared">同域多实例</option>
          </select>
          <button
            ref={trigger}
            className="primary"
            disabled={unsent || writing || (requested && !data && !error)}
            onClick={(event) => {
              restoreFocus.current = event.detail === 0 && document.activeElement === event.currentTarget
              rescan()
            }}
          >
            <ScanSearch size={17} />
            模拟授权并发现系统
          </button>
        </div>
      </div>
      <div aria-live="polite">
        {requested &&
          (revoked ? (
            <Pending error={revoked} reload={rescan} />
          ) : valid ? (
            <PlatformDraft
              key={data.model_version}
              report={data}
              api={api}
              revoke={setRevoked}
              unsent={unsent}
              setUnsent={setUnsent}
              setWriting={setWriting}
            />
          ) : (
            <Pending error={data ? '目录与当前模拟授权不一致，请重试。' : error} reload={reload} />
          ))}
      </div>
    </>
  )
}

function DebugEntry({ target, user }: { target: Target; user: PageProps['user'] }) {
  if (target.kind === 'result' || (target.mode !== 'io' && user.mode !== 'full')) return null
  return (
    <a
      className="debug-entry"
      href={`#connections/debug?tenant=${encodeURIComponent(user.tenant)}&target=${encodeURIComponent(target.id)}`}
    >
      调试此系统
    </a>
  )
}

function SampleDraft({ item, user }: { item: Draft; user: PageProps['user'] }) {
  return (
    <section className={s.draft} aria-label="只读模型草稿">
      <div className={s.enterprise}>
        <h3>
          {item.name} <em>只读模型草稿</em>
        </h3>
        <DebugEntry target={item} user={user} />
      </div>
      {item.samples > 0 && (
        <>
          <p>
            回复时点可核对的回执{' '}
            <b>
              {item.evidence} / {item.samples}
            </b>
          </p>
          <div className={s.coverage}>
            {(
              [
                ['候选字段', item.fields],
                ['候选步骤', item.steps],
              ] as const
            ).map(([title, items]) => (
              <div key={title}>
                <h4>{title}</h4>
                {items.length ? (
                  <ul>
                    {items.map((row) => (
                      <li key={row.key}>
                        <span>{row.label}</span>
                        <b>
                          {row.count} / {item.samples}
                        </b>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>暂无可核对的记录</p>
                )}
              </div>
            ))}
          </div>
          <p>各项按本系统的样本数统计。候选步骤不代表实际顺序或办理结果。</p>
        </>
      )}
      <Gaps items={item.gaps} />
    </section>
  )
}

function Enterprise({
  api: request,
  user,
  selection,
}: Pick<PageProps, 'api' | 'user'> & { selection: SiteSelection }) {
  const api = useCallback<Api>(
    async <T,>(path: string, options?: Parameters<Api>[1]) => {
      const deadline = new AbortController()
      const timer = window.setTimeout(() => deadline.abort(), 15000)
      const signal = options?.signal ? AbortSignal.any([options.signal, deadline.signal]) : deadline.signal
      try {
        return await request<T>(path, { ...options, signal })
      } catch (error) {
        if (deadline.signal.aborted) throw Error('读取超时，请重试。')
        throw error
      } finally {
        window.clearTimeout(timer)
      }
    },
    [request],
  )
  const canRead = user.role === 'fde' && user.mode === 'full' && !user.is_agent
  const catalog = useResource<{
    targets: Target[]
    result_access: { sources: { id: string; active: boolean }[] }
  }>(api, '/api/capabilities/catalog')
  const scopeLabel = (target: Target) => {
    if (target.kind !== 'result')
      return target.mode === 'full' && user.mode === 'full' ? '全轨迹' : '输入输出'
    const granted = catalog.data?.result_access?.sources?.some(
      (source) => source.id === target.id && source.active === true,
    )
    return granted ? '结果只读' : '结果未授权'
  }
  const [requested, start] = useState(false)
  const [picked, pick] = useState<string>()
  const {
    data: received,
    error,
    reload,
  } = useResource<Discovery>(api, requested && canRead ? '/api/capabilities/discovery' : null)
  const targets = catalog.data?.targets
  const invalid = received !== undefined && targets && !validDraft(received, user.tenant, targets)
  const data = targets && !invalid ? received : undefined
  const retry = () => {
    if (invalid) catalog.reload()
    reload()
  }
  const current =
    data?.systems.find((item) => item.id === picked) ??
    data?.systems.find((item) => item.samples > 0) ??
    data?.systems[0]
  return (
    <section className={s.card} data-tone="blue" aria-label="企业与业务系统">
      <div className={s.enterprise}>
        <h2>
          <span className={s.icon}>
            <Building2 size={19} />
          </span>
          企业租户 · {user.tenant_name}
        </h2>
        <Jump to="workspace">查看系统配置</Jump>
      </div>
      <div className={s.details}>
        {canRead && <SiteScan api={api} tenant={user.tenant} selection={selection} />}
        {canRead && <Simulation api={api} tenant={user.tenant} />}
        <div className={s.enterprise}>
          <h2>
            <Database size={17} />
            目标系统
          </h2>
          {targets && <b>{targets.length} 套业务系统</b>}
          {!!targets?.length && canRead && (
            <button
              disabled={requested && !received && !error}
              onClick={() => (requested ? retry() : start(true))}
            >
              <Sparkles size={16} />
              {requested ? '重新生成' : '生成模型草稿'}
            </button>
          )}
        </div>
        <p>
          {canRead
            ? '按已绑定系统核对本租户的授权样本，草稿不会保存或发布。'
            : '当前仅可核对系统与接入范围。'}
        </p>
        {!targets ? (
          <Pending {...catalog} />
        ) : !targets.length ? (
          <p>尚未绑定目标系统</p>
        ) : !requested ? (
          <div
            className={`${s.systems} bound-systems`}
            role="region"
            tabIndex={0}
            aria-label="已绑定业务系统"
          >
            {targets.map((t) => (
              <div key={t.id} className={s.target}>
                <span>
                  <b>{t.name}</b>
                  <small>{t.id}</small>
                  <DebugEntry target={t} user={user} />
                </span>
                <em>{scopeLabel(t)}</em>
              </div>
            ))}
          </div>
        ) : !data ? (
          <Pending
            error={invalid ? '草稿与当前租户、系统或统计口径不一致，请重试。' : error}
            reload={retry}
          />
        ) : (
          <>
            {data.unassigned > 0 && (
              <Gaps items={[`${data.unassigned} 条样本未归属，未计入各系统的草稿。`]} />
            )}
            {!current ? (
              <p>暂无可用于建模的授权系统。</p>
            ) : (
              <div className={s.inspect}>
                <div
                  className={`${s.switcher} bound-systems`}
                  role="group"
                  tabIndex={0}
                  aria-label="选择业务系统"
                >
                  {data.systems.map((item) => (
                    <button
                      key={item.id}
                      aria-pressed={item.id === current.id}
                      onClick={() => pick(item.id)}
                    >
                      <span>
                        {item.name}
                        <small>{item.id}</small>
                      </span>
                      <em>{item.samples} 条</em>
                    </button>
                  ))}
                </div>
                <div aria-live="polite">
                  <SampleDraft item={current} user={user} />
                </div>
              </div>
            )}
          </>
        )}
      </div>
      <footer>
        <span>管理员可在「租户与成员」中绑定系统。当前配置只读。</span>
        <Jump to="connections">接入数据</Jump>
      </footer>
    </section>
  )
}

function Sources({ api, user }: Pick<PageProps, 'api' | 'user'>) {
  const dashboard = useResource<Evidence>(api, '/api/dashboard')
  const rules = useResource<(Rule & { field: string })[]>(api, '/api/rubrics')
  const tenant = dashboard.data?.portfolio.find((t) => t.id === user.tenant)
  return (
    <div className={s.chain}>
      <Section icon={Network} title="业务证据" tone="jade" footer={<Jump to="ontology">核对证据图谱</Jump>}>
        {!dashboard.data ? (
          <Pending {...dashboard} />
        ) : !tenant ||
          !Number.isSafeInteger(tenant.known) ||
          !Number.isSafeInteger(tenant.samples) ||
          tenant.known < 0 ||
          tenant.known > tenant.samples ? (
          <Pending error="工作区已变化，请重新核对。" reload={dashboard.reload} />
        ) : (
          <>
            <p>
              {tenant.samples} 条样本中，{tenant.known} 条有时点证据。
            </p>
            {!!tenant.samples && (
              <div className={s.meter} aria-hidden>
                <i style={{ width: (100 * tenant.known) / tenant.samples + '%' }} />
              </div>
            )}
            {dashboard.data.samples.slice(0, 2).map((row) => (
              <a key={row.id} href={'#ontology/' + encodeURIComponent(row.id)} className={s.item}>
                <span>
                  {row.title}
                  <small>{row.id}</small>
                </span>
                <ChevronRight size={16} />
              </a>
            ))}
            {!tenant.samples && <p>接入样本后，可逐条核对请求与回执。</p>}
          </>
        )}
      </Section>
      <Section
        icon={BookOpenCheck}
        title="验收标准"
        tone="violet"
        footer={<Jump to="rubrics">查看金标规则</Jump>}
      >
        <p>按字段核对判定方法与版本。</p>
        {!rules.data ? (
          <Pending {...rules} />
        ) : rules.data.length ? (
          <ul>
            {rules.data.slice(0, 3).map((rule) => (
              <li key={rule.field + ':' + rule.revision}>
                <span>
                  {rule.field} · v{rule.revision}
                </span>
                <em>{methods[rule.method]}</em>
              </li>
            ))}
          </ul>
        ) : (
          <p>暂无已发布的字段规则。可先发起专家评测，收集判断依据。</p>
        )}
      </Section>
    </div>
  )
}

function Processes({ api, full }: { api: Api; full: boolean }) {
  const plans = useResource<Plans>(api, full ? '/api/optimization/plans/catalog' : null)
  return (
    <Section
      icon={Workflow}
      title="业务流程"
      tone="jade"
      footer={
        <>
          {full ? (
            <Jump to="optimization/flows">编排业务流程</Jump>
          ) : (
            <Jump to="optimization/new">生成补证清单</Jump>
          )}
          <Jump to="reviews/select/new">发起问卷评测</Jump>
        </>
      }
    >
      {!full ? (
        <p>当前仅接入输入输出。可核对对外回复，内部办理状态需另行补证。</p>
      ) : !plans.data ? (
        <Pending {...plans} />
      ) : !plans.data.saved.length ? (
        <p>从内置模板开始，设置取证步骤和判断规则。保存后可在这里继续编辑。</p>
      ) : (
        <>
          <p>最近保存的版本</p>
          {plans.data.saved.slice(0, 3).map((flow) => (
            <a key={flow.id} className={s.item} href={'#optimization/flows/' + encodeURIComponent(flow.id)}>
              <GitBranch size={16} />
              <span>
                {flow.name} · v{flow.revision}
                {plans.data?.disabled_workflow_ids.includes(flow.id) && (
                  <small>依赖不可用，请核对工具版本</small>
                )}
              </span>
              <ChevronRight size={16} />
            </a>
          ))}
        </>
      )}
    </Section>
  )
}

function VoiceProjects({ api, demos }: { api: Api; demos: boolean }) {
  const projects = useResource<Projects>(api, base)
  return (
    <Section
      icon={AudioLines}
      title="语音项目"
      tone="amber"
      footer={
        <>
          <Jump to="voice">语音客服</Jump>
          <a className={s.jump} href="#voice/new">
            <FilePlus2 size={16} />
            新建语音项目
          </a>
        </>
      }
    >
      {!projects.data ? (
        <Pending {...projects} />
      ) : projects.data.items.length ? (
        <div className={s.projects}>
          {projects.data.items.map((item) => (
            <a key={item.project_id} href={'#' + route(item)} className={s.item}>
              <span>
                {item.name}
                <small>
                  {item.demo ? '演示 · ' : ''}
                  {item.contract_no} · v{item.version}
                </small>
              </span>
              <ChevronRight size={16} />
            </a>
          ))}
        </div>
      ) : (
        <p>尚未建立语音项目</p>
      )}
      {demos && (
        <nav className={s.demos} aria-label="业务演示">
          <a href="#voice/demo/service">
            <Headset size={16} />
            智能客服演示
          </a>
          <a href="#voice/demo/qa">
            <ListChecks size={16} />
            智能质检演示
          </a>
        </nav>
      )}
    </Section>
  )
}

export default function Modeling({
  api,
  user,
  accessChanged,
  onAccessChange,
}: PageProps & { accessChanged: boolean; onAccessChange: () => void }) {
  const [revision, refresh] = useState(0)
  const [hidden, hide] = useState(false)
  // Remounts after an external login retain the selected target ID only.
  const selection = useState<string>()
  const recheckButton = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (accessChanged) recheckButton.current?.focus()
  }, [accessChanged])
  useEffect(() => {
    const reread = () => {
      hide(document.hidden)
      refresh((n) => n + 1)
    }
    document.addEventListener('visibilitychange', reread)
    window.addEventListener('online', reread)
    return () => {
      document.removeEventListener('visibilitychange', reread)
      window.removeEventListener('online', reread)
    }
  }, [])
  const read = useCallback<Api>(
    async <T,>(path: string, options?: Parameters<Api>[1]) => {
      const deadline = AbortSignal.timeout(15000)
      const signal = options?.signal ? AbortSignal.any([options.signal, deadline]) : deadline
      try {
        const result = await api<T>(path, { ...options, signal })
        signal.throwIfAborted()
        // Only the verified re-read can put a saved draft on screen. A POST
        // acknowledgement alone is never rendered or automatically replayed.
        if (
          path === '/api/capabilities/discovery' ||
          path === '/api/capabilities/discovery/preview' ||
          path === '/api/capabilities/discovery/drafts/review' ||
          path === SITE_SCAN ||
          path.startsWith(SITE_SCAN + '/')
        ) {
          try {
            await confirmModelReader(api, user, signal)
          } catch (error) {
            if (!signal.aborted && error instanceof Error && 'status' in error && error.status === 403) {
              onAccessChange()
            }
            throw error
          }
        }
        signal.throwIfAborted()
        return result
      } catch (error) {
        if (deadline.aborted) throw new Error('读取超时，请重试。')
        throw error
      }
    },
    [api, user, onAccessChange],
  )
  if (accessChanged) {
    return (
      <section className={s.accessChanged} aria-label="企业与业务系统">
        <span className={s.accessIcon}>
          <ShieldAlert size={23} aria-hidden />
        </span>
        <div role="alert">
          <h1>建模授权已变化</h1>
          <p>已隐藏系统目录和个人草稿。请重新核对工作区，再按当前权限扫描或载入草稿。</p>
        </div>
        <button type="button" className="primary" ref={recheckButton} onClick={() => location.reload()}>
          <RefreshCw size={16} aria-hidden />
          重新核对工作区
        </button>
      </section>
    )
  }
  const full = user.mode === 'full'
  return (
    <div className={s.page}>
      <PageHeader
        inGrid
        title="业务建模"
        description={
          <>
            {user.tenant_name} · {full ? '全轨迹接入' : '仅输入输出'}
          </>
        }
        actions={
          <a className="btn" href="#dashboard">
            <ArrowLeft size={16} />
            返回大盘
          </a>
        }
      />
      {!hidden && (
        <div key={revision} className={s.content}>
          <Enterprise key={user.tenant} api={read} user={user} selection={selection} />
          <Sources api={read} user={user} />
          <div className={s.tools}>
            <Processes api={read} full={full} />
            {!user.is_agent && (
              <VoiceProjects api={read} demos={user.tenant === 'jc' || user.tenant === 'hl'} />
            )}
          </div>
        </div>
      )}
    </div>
  )
}
