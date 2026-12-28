import { useEffect, useRef, useState } from 'react'
import { ApiError, describe } from '../../lib/api'
import type { PageProps } from '../../lib/types'
import { base } from './model'

type Pending = { operation: string; digest: string }
type Receipt = { operation: string; actor: string; tenant: string; run_id: string | null }
type Phase = 'checking' | 'ready' | 'posting' | 'unconfirmed' | 'missing'
const endpoint = base + '/automated-runs'
const runId = /^opt_[a-zA-Z0-9_-]+$/

// Keep neither the form nor the sample identifiers in browser storage.
async function digest(value: unknown) {
  if (!crypto.subtle) throw Error('请通过 HTTPS 或本机地址访问工作台。')
  const bytes = new TextEncoder().encode(JSON.stringify(value))
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, '0')).join('')
}

function read(key: string): Pending | null {
  let raw
  try {
    raw = localStorage.getItem(key)
  } catch {
    // Unavailable storage may still hold a valid pending operation.
    throw Error('无法读取本地建单记录，请检查浏览器存储并核对最近任务。')
  }
  if (raw === null) return null
  let data
  try {
    data = JSON.parse(raw)
  } catch {
    // Only a record we actually read and found corrupt may be removed.
    data = null
  }
  if (
    typeof data?.operation !== 'string' ||
    !/^[a-f0-9-]{36}$/.test(data.operation) ||
    typeof data.digest !== 'string' ||
    !/^[a-f0-9]{64}$/.test(data.digest)
  ) {
    localStorage.removeItem(key)
    return null
  }
  return data
}

// Serialize short read-modify-write operations across tabs, never network I/O.
async function update<T>(key: string, fn: (stored: Pending | null) => T): Promise<T> {
  const apply = () => fn(read(key))
  return navigator.locks ? navigator.locks.request(key, apply) : apply()
}

function clear(key: string, operation: string) {
  return update(key, (stored) => {
    if (stored?.operation === operation) localStorage.removeItem(key)
  })
}

async function bounded<T>(parent: AbortSignal, request: (signal: AbortSignal) => Promise<T>) {
  const timer = new AbortController()
  const timeout = window.setTimeout(() => timer.abort(), 15000)
  const signal = AbortSignal.any([parent, timer.signal])
  try {
    const result = await request(signal)
    signal.throwIfAborted()
    return result
  } catch (error) {
    if (timer.signal.aborted) throw Error('建单回执核对超时。')
    throw error
  } finally {
    window.clearTimeout(timeout)
  }
}

export function useCreation({ api, user, go }: Pick<PageProps, 'api' | 'user' | 'go'>) {
  const { tenant, id } = user
  const [phase, setPhase] = useState<Phase>('checking')
  const [notice, setNotice] = useState('')
  const [attempt, setAttempt] = useState(0)
  const current = useRef<AbortController | null>(null)
  const pending = useRef<Pending | null>(null)
  const storage = useRef('')

  function recover() {
    setPhase('checking')
    setNotice('')
    setAttempt((n) => n + 1)
  }

  useEffect(() => {
    const controller = new AbortController()
    current.current = controller
    const { signal } = controller
    async function lookup() {
      // Older releases only used the automation endpoint. Migrate their
      // pending receipt before allowing a new POST after an upgrade.
      const key = 'fdg.automation.' + (await digest([tenant, id, endpoint]))
      const legacyKey = 'fdg.automation.' + (await digest([tenant, id]))
      signal.throwIfAborted()
      if (key !== storage.current) pending.current = null
      storage.current = key
      const saved = pending.current ?? await update(key, (stored) => {
        signal.throwIfAborted()
        if (stored) return stored
        const legacy = read(legacyKey)
        if (legacy) {
          localStorage.setItem(key, JSON.stringify(legacy))
          localStorage.removeItem(legacyKey)
        }
        return legacy
      })
      signal.throwIfAborted()
      if (!saved) return
      pending.current = saved
      const receipt = await bounded(signal, (requestSignal) =>
        api<Receipt>(endpoint + '/receipt/' + saved.operation, { signal: requestSignal }),
      )
      signal.throwIfAborted()
      if (
        receipt.operation !== saved.operation ||
        receipt.tenant !== tenant ||
        receipt.actor !== id ||
        (receipt.run_id !== null && (typeof receipt.run_id !== 'string' || !runId.test(receipt.run_id)))
      ) {
        throw Error('建单回执不匹配。')
      }
      if (receipt.run_id) await clear(key, saved.operation)
      return receipt
    }
    lookup().then(
      (receipt) => {
        if (signal.aborted) return
        if (receipt?.run_id) return go('automation/' + receipt.run_id)
        setPhase(receipt ? 'missing' : 'ready')
        setNotice(receipt ? '未查到建单回执。请核对原配置后再提交，系统将沿用原操作号。' : '')
      },
      (error) => {
        if (signal.aborted) return
        setPhase('unconfirmed')
        setNotice(describe(error) + ' 暂停提交，请先核对建单回执。')
      },
    )
    return () => controller.abort()
  }, [api, attempt, go, id, tenant])

  async function create(plan: object, autoGate: boolean) {
    const signal = current.current?.signal
    if (!signal || signal.aborted || (phase !== 'ready' && phase !== 'missing')) return
    const body = { plan, auto_gate: autoGate }
    const key = storage.current
    const hash = await digest(body)
    signal.throwIfAborted()
    const prior = pending.current
    if (prior && prior.digest !== hash) {
      setNotice('与原配置不一致。请恢复原设置重试，或核对最近任务后明确放弃本次重试。')
      return
    }
    const record = prior ?? { operation: crypto.randomUUID(), digest: hash }
    // Record intent before the first write. An interrupted navigation can only
    // resume with a read, never by replaying the form automatically.
    const other = await update(key, (stored) => {
      signal.throwIfAborted()
      if (stored && stored.operation !== record.operation) return stored
      try {
        localStorage.setItem(key, JSON.stringify(record))
      } catch {
        throw Error('无法保存建单操作号，尚未提交。请检查浏览器存储空间后重试。')
      }
      return null
    })
    signal.throwIfAborted()
    if (other) {
      pending.current = other
      return recover()
    }
    pending.current = record
    setNotice('')
    setPhase('posting')
    try {
      const result = await bounded(signal, (requestSignal) =>
        api<{ id: string; created_by: string }>(endpoint, {
          method: 'POST',
          body: { ...body, operation: record.operation },
          signal: requestSignal,
        }),
      )
      signal.throwIfAborted()
      if (result.created_by !== id || typeof result.id !== 'string' || !runId.test(result.id)) {
        return recover()
      }
      await clear(key, record.operation)
      signal.throwIfAborted()
      go('automation/' + result.id)
    } catch (error) {
      if (signal.aborted) return
      if (
        error instanceof ApiError &&
        [400, 403, 409, 422].includes(error.status) &&
        !error.message.includes('已绑定其他配置')
      ) {
        await clear(key, record.operation)
        pending.current = null
        setPhase('ready')
        throw error
      }
      return recover()
    }
  }

  async function discard() {
    const record = pending.current
    if (
      phase !== 'missing' ||
      !record ||
      !confirm('原请求可能仍在处理。请先确认最近任务，放弃后再次提交将创建新的任务。')
    )
      return
    try {
      await clear(storage.current, record.operation)
    } catch (error) {
      setNotice(describe(error))
      return
    }
    pending.current = null
    setNotice('')
    setPhase('ready')
  }

  return { phase, notice, create, recover, discard }
}
