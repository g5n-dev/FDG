import { ArrowRight, CircleCheck, Copy, Link2, MessageSquareText, UserRound } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { PageProps } from '../../lib/types'
import {
  display,
  Empty,
  errorText,
  EvidenceStatus,
  Pager,
  roles,
  samplePath,
  time,
  type Detail,
} from './shared'
import s from './evidence.module.css'

function ServiceLink({ api, toast, id }: PageProps & { id: string }) {
  const [link, setLink] = useState<{ url: string; expires: string }>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function create() {
    setError('')
    setBusy(true)
    try {
      const result = await api<{ token: string; expires: string }>(
        '/api/samples/' + encodeURIComponent(id) + '/service-link',
        { method: 'POST' },
      )
      const url = new URL(window.location.href)
      url.search = ''
      url.hash = 'service/' + encodeURIComponent(result.token)
      setLink({ url: url.href, expires: result.expires })
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }
  async function copy() {
    if (!link) return
    try {
      await navigator.clipboard.writeText(link.url)
      toast('已复制反馈链接。', 'success')
    } catch {
      setError('请选中上方链接，手动复制。')
    }
  }
  return (
    <details className={s.disclosure}>
      <summary>服务反馈链接</summary>
      <div className={s.stack}>
        <p>链接有效期 24 小时。生成后旧链接失效，请仅交给本次服务对象。</p>
        {link ? (
          <>
            <input readOnly aria-label="服务反馈链接" value={link.url} onFocus={(e) => e.target.select()} />
            <small>有效期至 {time(link.expires)}</small>
            <div className={s.row}>
              <button onClick={copy}>
                <Copy size={14} />
                复制链接
              </button>
              <a href={link.url} target="_blank" rel="noreferrer">
                打开反馈页
              </a>
            </div>
          </>
        ) : (
          <button onClick={create} disabled={busy}>
            <Link2 size={15} />
            {busy ? '生成中…' : '生成反馈链接'}
          </button>
        )}
        {error && <p role="alert">{error}</p>}
      </div>
    </details>
  )
}

function Conversation({ sample }: Pick<Detail, 'sample'>) {
  const { chat, meta } = sample
  const [keysOnly, setKeysOnly] = useState(false)
  const [selected, setSelected] = useState(meta.cutoff ?? 1)
  const [notice, setNotice] = useState('')
  const container = useRef<HTMLDivElement>(null)
  const messages = useMemo(() => {
    if (!keysOnly) return chat
    const cutoff = meta.cutoff ?? 1
    const key = new Set([
      chat[0]?.turn,
      chat.at(-1)?.turn,
      cutoff - 1,
      cutoff,
      cutoff + 1,
      ...(meta.observations ?? []).map((p) => p.turn),
      ...(sample.trace.checkpoints ?? []).map((p) => p.turn),
    ])
    return chat.filter((m) => key.has(m.turn))
  }, [chat, keysOnly, meta, sample.trace.checkpoints])
  const focus = messages.findIndex((m) => m.role === 'user' && m.turn === meta.cutoff)
  const pageSize = 40
  const focusPage = Math.floor(Math.max(0, focus) / pageSize) * pageSize
  const [page, setPage] = useState<number | null>(null)
  const offset = page ?? focusPage
  useEffect(() => {
    const div = container.current
    if (!div) return
    const target = div.querySelector<HTMLElement>('[data-turn="' + selected + '"]')
    div.scrollTop = target ? Math.max(0, target.offsetTop - div.clientHeight / 3) : 0
  }, [selected, offset, keysOnly])
  return (
    <section className={s.panel}>
      <div className={s.spread}>
        <h2>对话原文</h2>
        <small>
          共 {sample.turns} 轮 · 已采集 {chat.length} 条消息
        </small>
      </div>
      {meta.question && (
        <div className={s.callout}>
          <strong>第 {meta.cutoff} 轮</strong>　{meta.question}
          {focus >= 0 && offset !== focusPage && (
            <button
              className="ghost"
              onClick={() => {
                setPage(null)
                setSelected(meta.cutoff ?? 1)
              }}
            >
              回到目标轮
            </button>
          )}
        </div>
      )}
      {meta.complete === false && (
        <p className={s.warning}>材料不完整，部分上下文缺失。请登记补证后再确认业务事实。</p>
      )}
      <form
        className={s.row}
        onSubmit={(event) => {
          event.preventDefault()
          const turn = Number(new FormData(event.currentTarget).get('turn'))
          const idx = chat.findIndex((m) => m.turn === turn)
          if (idx === -1) {
            setNotice('当前材料未提供第 ' + turn + ' 轮。')
            return
          }
          setNotice('')
          setKeysOnly(false)
          setPage(Math.floor(idx / pageSize) * pageSize)
          setSelected(turn)
        }}
      >
        <input
          type="number"
          aria-label="跳到轮次"
          name="turn"
          defaultValue={meta.cutoff ?? 1}
          min={1}
          max={sample.turns}
          required
        />
        <button type="submit">定位</button>
        <button
          type="button"
          aria-pressed={keysOnly}
          onClick={() => {
            setKeysOnly(!keysOnly)
            setPage(null)
            setSelected(meta.cutoff ?? 1)
            setNotice('')
          }}
        >
          仅关键轮次
        </button>
      </form>
      {notice && <small role="status">{notice}</small>}
      <div className={s.chat} ref={container}>
        {messages.slice(offset, offset + pageSize).map((m, index) => {
          const Icon = m.role === 'user' ? UserRound : MessageSquareText
          const prior = messages[offset + index - 1]?.turn ?? 0
          const target = focus === offset + index
          return (
            <div key={index + offset}>
              {!keysOnly && m.turn > prior + 1 && (
                <div className={s.omitted}>
                  未采集第 {prior + 1} 至 {m.turn - 1} 轮消息
                </div>
              )}
              <article className={s.message} data-turn={m.turn} data-target={m.turn === selected}>
                <span className={s.avatar} data-role={m.role}>
                  <Icon size={15} />
                </span>
                <div>
                  <div className={s.row}>
                    <b>{roles[m.role]}</b>
                    <small>第 {m.turn} 轮</small>
                    {target && <span className={s.info}>目标请求</span>}
                  </div>
                  <p>{m.text}</p>
                </div>
              </article>
            </div>
          )
        })}
        {!chat.length && <Empty title="没有可展示的对话" />}
      </div>
      <Pager offset={offset} size={pageSize} change={setPage} more={offset + pageSize < messages.length} />
    </section>
  )
}

export function SampleOverview(props: PageProps & { detail: Detail }) {
  const { sample, gold } = props.detail
  const { meta, trace } = sample
  const full = props.user.mode === 'full' && meta.source_mode !== 'io'
  const observations = useMemo(() => {
    const entries = [
      ...(meta.observations ?? []).filter((point) => point.visible),
      ...(full ? (trace.checkpoints ?? []) : []),
    ]
    return Array.from(
      new Map(entries.map((m) => [JSON.stringify([m.turn, m.stage, m.field]), m])).values(),
    ).sort((a, b) => a.turn - b.turn)
  }, [full, meta.observations, trace.checkpoints])
  const statuses: Record<string, string> = { PENDING: '待确认', REJECTED: '已拒绝', CONFIRMED: '已确认' }
  return (
    <div className={s.split}>
      <Conversation sample={sample} />
      <aside className={s.stack}>
        <section className={s.panel}>
          <div className={s.spread}>
            <h2>时点证据</h2>
            <EvidenceStatus item={sample} />
          </div>
          <dl className={s.facts}>
            <dt>请求编号</dt>
            <dd>{meta.request_id || '未采集'}</dd>
            {full && meta.snapshot_id && meta.source_mode === 'full' && !props.user.is_agent && (
              <>
                <dt>接入环境</dt>
                <dd>{meta.environment ?? '未声明环境'}</dd>
              </>
            )}
            <dt>回复时状态</dt>
            <dd>{full ? (statuses[meta.status ?? ''] ?? '未知') : '未知 · 仅输入输出'}</dd>
            <dt>目标回复</dt>
            <dd>{meta.response || '未采集'}</dd>
            <dt>核验字段</dt>
            <dd>{meta.fields?.join('、') || '未指定'}</dd>
          </dl>
          {meta.reason && <p className={s.muted}>{meta.reason}</p>}
          <div className={s.row}>
            <a href={samplePath(sample.id) + '/compare'}>
              查看轨迹对照 <ArrowRight size={14} />
            </a>
          </div>
          <ServiceLink {...props} id={sample.id} />
        </section>
        <section className={s.panel}>
          <div className={s.spread}>
            <h2>观测记录</h2>
            {gold.length > 0 && (
              <span className={s.good}>
                <CircleCheck size={13} /> 金标 v{gold[0].revision}
              </span>
            )}
          </div>
          {observations.length > 0 ? (
            <div className={s.observations}>
              {observations.map((m, i) => (
                <div key={i}>
                  <small>
                    第 {m.turn} 轮 · {m.stage || '对外回复'} · {m.visible ? '可见' : '内部'}
                  </small>
                  <div>
                    {m.field}　<b>{display(m.actual)}</b>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <p className={s.muted}>暂无字段观测，无法从对话推断内部状态。</p>
          )}
          {full && Object.keys(trace).length > 0 && (
            <details className={s.disclosure}>
              <summary>查看可用业务证据</summary>
              <pre>{JSON.stringify(trace, null, 2)}</pre>
            </details>
          )}
          {gold.length > 0 ? (
            <a className="btn" href={samplePath(sample.id) + '/evaluate'}>
              核对金标并评测 <ArrowRight size={15} />
            </a>
          ) : (
            <p className={s.muted}>尚无冻结金标。可发起独立盲标，复核冻结后再评测。</p>
          )}
        </section>
      </aside>
    </div>
  )
}
