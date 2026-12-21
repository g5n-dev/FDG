'use client'

import { CalendarClock, Pause, Play, Plus, RefreshCw, X } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { Pending, time, useResource } from '../evidence/shared'
import { ApiError, describe } from '../../lib/api'
import type { Context } from './model'
import s from './ReplayViews.module.css'

type Destinations = { destinations: number; channel_ids: string[] }
type Template = Destinations & { id: string; name: string; created: string }
type Channel = { id: string; name: string; mode: 'live' | 'preview'; confirmation_id?: string }
type Creation = { operation: string; template_id: string; minutes: number; first_at: string }
type Schedule = Destinations & {
  operation: string
  revision: number
  first_at: string | null
  id: string
  name: string
  template: string
  minutes: number
  next_at: string
  enabled: number
  last_job: string | null
  error: string
}
type Plans = { templates: Template[]; items: Schedule[]; channels: Channel[] }

export default function Schedules({ path, api, link, toast }: Context) {
  const url = path + '/replays/schedules'
  const source = useResource<Plans>(api, url)
  const [checked, setChecked] = useState<Plans>()
  const data = {
    ...source,
    data: checked ?? source.data,
    reload: () => {
      setChecked(undefined)
      source.reload()
    },
  }
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [operation, setOperation] = useState('')
  const [selected, setSelected] = useState('')
  const template = data.data?.templates.find((t) => t.id === selected)
  const [pending, setPending] = useState<Creation | null>(null)
  const [missing, setMissing] = useState(false)
  const [notice, setNotice] = useState('')
  const locked = busy || pending !== null
  function finish(message: string, plans?: Plans) {
    setPending(null)
    setMissing(false)
    setOpen(false)
    setSelected('')
    setError('')
    setNotice(message)
    if (plans) setChecked(plans)
    else data.reload()
    toast(message, 'success')
  }
  // Read-only recovery. Never infer success from a sibling plan using the same template.
  async function reconcile(body: Creation, id?: string) {
    setBusy(true)
    setPending(body)
    setMissing(false)
    setError('')
    try {
      const plans = await api<Plans>(url)
      if (plans.items.some((item) => !item.operation)) throw Error('请升级服务后再核对计划。')
      const saved = plans.items.find((item) => item.operation === body.operation)
      if (!saved) {
        setMissing(true)
        setError('未查到本次保存的计划。可重新核对，或按原配置重试。')
        return
      }
      const sameTime =
        saved.first_at === body.first_at ||
        (saved.first_at && body.first_at && Date.parse(saved.first_at) === Date.parse(body.first_at))
      if (
        (id && id !== saved.id) ||
        !sameTime ||
        saved.template !== body.template_id ||
        saved.minutes !== body.minutes
      ) {
        throw Error('已存计划与本次提交不符。请先核对原计划。')
      }
      finish(saved.enabled ? '已核对保存结果，计划已启用。' : '已核对保存结果，计划当前已暂停。', plans)
    } catch (e) {
      setError('暂时无法核对保存结果，请勿重复新建。' + describe(e))
    } finally {
      setBusy(false)
    }
  }
  async function save(
    endpoint: string,
    body: Creation | { enabled: boolean; revision: number },
    target: Destinations | null,
  ) {
    if (busy) return
    const ids = target?.channel_ids ?? []
    const channels = data.data?.channels?.filter((c) => ids.includes(c.id)) ?? []
    const live = channels.filter((c) => c.mode === 'live')
    if (channels.length !== (target?.destinations ?? 0) || live.some((c) => !c.confirmation_id)) {
      setError('无法核对模板的通知目标。请刷新并核对渠道，勿重复建立计划。')
      return
    }
    if (
      live.length &&
      !window.confirm(
        '每次生成报告时将向以下真实渠道发送汇总。请核对接收范围后确认启用。\n' +
          live.map((channel) => channel.name).join('\n'),
      )
    )
      return
    const consent = live.length
      ? {
          confirm_live: true,
          confirmation_ids: Object.fromEntries(live.map((c) => [c.id, c.confirmation_id])),
        }
      : {}
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const reply = await api<{ id?: string; ok?: boolean }>(endpoint, {
        method: 'POST',
        body: { ...body, ...consent },
      })
      if ('operation' in body) {
        await reconcile(body, reply.id)
      } else {
        if (reply.ok !== true) throw Error('未收到有效的启停回执。')
        finish(body.enabled ? '计划已启用。' : '计划已暂停。')
      }
    } catch (e) {
      if (
        'operation' in body &&
        (!(e instanceof ApiError) || e.status >= 500 || e.status < 400 || e.status === 408)
      ) {
        await reconcile(body)
      } else {
        const reload =
          !('operation' in body) || (e instanceof ApiError && [401, 403, 404, 409].includes(e.status))
        setPending(null)
        setMissing(false)
        if (reload) {
          setOpen(false)
          setSelected('')
          data.reload()
        }
        setError(describe(e) + (reload ? ' 请重新核对最新计划。' : ''))
      }
    } finally {
      setBusy(false)
    }
  }
  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!template || locked) return
    const form = new FormData(e.currentTarget)
    const start = String(form.get('first_at'))
    await save(
      url,
      {
        operation,
        template_id: template.id,
        minutes: Number(form.get('minutes')),
        first_at: start ? new Date(start).toISOString() : '',
      },
      template,
    )
  }
  return (
    <section className={'panel ' + s.section}>
      <div className={s.head}>
        <div>
          <h2>
            <CalendarClock />
            定时评测
          </h2>
          <p>按固定间隔复用任务配置，每次重新冻结可见通话和当时生效的规则。</p>
        </div>
        <div className={s.controls}>
          <button onClick={data.reload} disabled={locked} aria-label="刷新定时计划">
            <RefreshCw size={15} />
          </button>
          <button
            onClick={() => {
              setOperation(crypto.randomUUID())
              setNotice('')
              setError('')
              setOpen(!open)
            }}
            disabled={locked || !data.data?.templates.length}
          >
            {open ? (
              <>
                <X size={15} />
                收起计划
              </>
            ) : (
              <>
                <Plus size={15} />
                新建计划
              </>
            )}
          </button>
        </div>
      </div>
      {!data.data ? (
        <Pending {...data} />
      ) : (
        <>
          {open && (
            <form className={s.form} onSubmit={create} onChange={() => setOperation(crypto.randomUUID())}>
              <label>
                模板任务
                <select
                  required
                  disabled={locked}
                  value={selected}
                  onChange={(e) => setSelected(e.target.value)}
                >
                  <option value="">选择已结束的任务</option>
                  {data.data.templates.map((t) => (
                    <option value={t.id} key={t.id}>
                      {t.name} · {time(t.created)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                运行间隔（分钟）
                <input
                  name="minutes"
                  disabled={locked}
                  type="number"
                  min="5"
                  max="43200"
                  step="1"
                  required
                  defaultValue={1440}
                />
              </label>
              <label>
                首次执行时间（本地选填）
                <input type="datetime-local" name="first_at" disabled={locked} />
              </label>
              <button className="primary" disabled={locked || !selected}>
                保存并启用
              </button>
              <small>
                最短间隔 5
                分钟。不填时间时从下个间隔开始。服务关闭期间不补跑重复批次，上个任务仍在运行时跳过。任务仅使用沙盒，不自动发布。
                {template && (
                  <>
                    {' '}
                    <a href={link + '/replay/' + template.id}>核对模板与通知</a>
                  </>
                )}
              </small>
            </form>
          )}
          {!data.data.items.length && !open && (
            <small>暂无计划。先运行一次评测，即可用该任务作为模板。</small>
          )}
          {data.data.items.map((item) => (
            <div key={item.id} className={s.row}>
              <div>
                <span className={'badge ' + (item.enabled ? 'good' : 'gray')}>
                  {item.enabled ? '已启用' : '已暂停'}
                </span>{' '}
                <a href={link + '/replay/' + item.template}>{item.name}</a>
                <p>
                  每 {item.minutes} 分钟 {item.enabled ? ' · 下次 ' + time(item.next_at) : ''}
                </p>
                {(!Number.isInteger(item.revision) || item.revision < 1) && (
                  <small className="err">请升级服务并刷新后再启停计划。</small>
                )}
                {item.error && <small className="err">{item.error}</small>}
              </div>
              <div className={s.controls}>
                {item.last_job && <a href={link + '/replay/' + item.last_job}>最近任务</a>}
                <button
                  disabled={locked || !Number.isInteger(item.revision) || item.revision < 1}
                  onClick={() =>
                    save(
                      url + '/' + item.id + '/toggle',
                      { enabled: !item.enabled, revision: item.revision },
                      item.enabled ? null : item,
                    )
                  }
                >
                  {item.enabled ? (
                    <>
                      <Pause size={15} />
                      暂停计划
                    </>
                  ) : (
                    <>
                      <Play size={15} />
                      恢复计划
                    </>
                  )}
                </button>
              </div>
            </div>
          ))}
        </>
      )}
      {notice && <p role="status">{notice}</p>}
      {pending && !busy && (
        <div className={s.controls}>
          <button onClick={() => reconcile(pending)}>核对保存结果</button>
          {missing && template && (
            <button onClick={() => save(url, pending, template)}>按原配置重试</button>
          )}
        </div>
      )}
      {error && (
        <p role="alert" className="err">
          {error}
        </p>
      )}
    </section>
  )
}
