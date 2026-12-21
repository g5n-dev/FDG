// Tabs share the HttpOnly login cookie. Broadcast only an invalidation signal.
// Every recipient reads its own current session before mounting another workspace.
const name = 'fdg:session-change'
let channel
export function announceChange() {
  if (channel) channel.postMessage('changed')
  else {
    try {
      localStorage.setItem(name, crypto.randomUUID())
    } catch {
      /* Storage may be unavailable. */
    }
  }
}
export function watchWorkspace(changed, current) {
  // A public service form belongs to its own link. Leave the customer's draft
  // mounted, then check the shared workspace before showing any operator view.
  const inService = () => location.hash.split('/')[0] === '#service'
  let pending
  const invalidate = () => {
    pending?.abort()
    pending = undefined
    if (!inService()) changed()
  }
  const onReturn = (event) => {
    if (new URL(event.oldURL).hash.split('/')[0] === '#service') invalidate()
  }
  const onStorage = (event) => {
    if (event.key === name) invalidate()
  }
  // A storage notification can also be lost (e.g. quota exceeded). Check on
  // re-entry only. An unchanged workspace must keep its in-progress editor.
  async function onResume() {
    if (document.hidden || inService()) {
      pending?.abort()
      pending = undefined
      return
    }
    const before = current()
    if (before === undefined) return
    // A previous foreground read may still refer to the prior workspace.
    pending?.abort()
    const view = before?.view
    const controller = new AbortController()
    pending = controller
    try {
      const next = await readWorkspace(controller.signal)
      if (controller.signal.aborted || inService()) return
      const active = current()
      if (active === undefined || (active && active.view !== view)) return
      if (next?.view !== view) invalidate()
    } catch {
      if (!controller.signal.aborted && current()?.view === view) invalidate()
    } finally {
      if (pending === controller) pending = undefined
    }
  }
  window.addEventListener('hashchange', onReturn, true)
  if (typeof BroadcastChannel !== 'undefined') {
    try {
      channel = new BroadcastChannel(name)
    } catch { /* Browser policy may expose the API but deny construction. */ }
  }
  if (channel) {
    channel.onmessage = invalidate
  } else {
    window.addEventListener('storage', onStorage)
    window.addEventListener('focus', onResume)
    document.addEventListener('visibilitychange', onResume)
  }
  return () => {
    window.removeEventListener('hashchange', onReturn, true)
    pending?.abort()
    window.removeEventListener('storage', onStorage)
    window.removeEventListener('focus', onResume)
    document.removeEventListener('visibilitychange', onResume)
    channel?.close()
    channel = undefined
  }
}

export function needsRecheck(error) {
  return (
    error?.name !== 'AbortError' &&
    (!error?.status || error.status >= 500 || [403, 408, 409].includes(error.status))
  )
}

// A response can be in flight when another administrator changes the
// reader's role. Check again after it arrives, through the same session-bound
// client, so an expired session exits and an interrupted check can be retried.
export async function confirmWorkspaceReader(api, user, signal) {
  const current = await api('/api/session', { signal })
  const reader = current?.user
  if (!current?.view || reader?.id !== user.id || reader?.tenant !== user.tenant || reader?.role !== user.role) {
    throw Error('当前工作区或权限已变化，请重新核对登录状态。')
  }
}

// Full model data can arrive after a tenant switched to input/output only.
// Use the workspace-bound client so a replaced view is rejected as well.
export async function confirmModelReader(api, user, signal) {
  const changed = () => Object.assign(new Error('建模授权已变化，请重新核对工作区。'), { status: 403 })
  signal?.throwIfAborted()
  let current
  try {
    current = await api('/api/session', { signal })
  } catch (error) {
    if (error?.status === 409) throw changed()
    throw error
  }
  signal?.throwIfAborted()
  const reader = current?.user
  if (
    !current?.view || !reader?.id || reader.id !== user.id || reader.tenant !== user.tenant ||
    reader.role !== 'fde' || reader.mode !== 'full' || reader.is_agent
  ) throw changed()
}

// Give the page read and its final permission check one shared deadline.
// The caller owns the cursor and reissues the identical read on manual retry.
export async function readAuditPage(api, user, path, signal) {
  const deadline = new AbortController()
  const timer = setTimeout(() => deadline.abort(), 15000)
  const current = signal ? AbortSignal.any([signal, deadline.signal]) : deadline.signal
  try {
    const page = await api(path, { signal: current })
    current.throwIfAborted()
    await confirmWorkspaceReader(api, user, current)
    current.throwIfAborted()
    if (!Array.isArray(page?.items)) throw Error('服务未返回分页信息，请更新工作台后重试。')
    return page
  } catch (error) {
    if (deadline.signal.aborted) throw Error('核对审计记录超时，请重试本页。')
    throw error
  } finally {
    clearTimeout(timer)
  }
}

export async function readWorkspace(signal) {
  const response = await fetch('/api/session', {
    cache: 'no-store',
    credentials: 'same-origin',
    redirect: 'error',
    signal,
  })
  if (response.status === 401) return null
  if (!response.ok) throw Error('暂时无法核对登录状态。')
  const next = await response.json()
  if (!next?.user?.tenant || !next.view || !next.csrf || next.view !== response.headers.get('X-FDG-View')) {
    throw Error('无法确认当前工作区，请重新核对。')
  }
  return next
}

export function recoveryNotice(reason, next) {
  if (reason === 'password') return '密码操作的结果尚未确认。请核对后再操作，不要重复提交。'
  if (!next) return '当前会话已结束，请重新登录。'
  return '已重新核对，当前工作区为' + next.user.tenant_name + '。'
}
