'use client'
import dynamic from 'next/dynamic'
import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type Ref,
} from 'react'
import { LoaderCircle } from 'lucide-react'
import { client, describe } from '../lib/api'
import {
  announceChange,
  needsRecheck,
  readWorkspace,
  recoveryNotice,
  watchWorkspace,
} from '../../web/session-sync.js'
import { landing, pages, routeFor } from '../lib/navigation'
import type { Session, Toast } from '../lib/types'
import Login from './Login'
import { productName } from './Brand'
import { Shell } from './Shell'

function Loading() {
  return (
    <div role="status" className="page-status">
      <LoaderCircle className="spin" size={20} />
      正在读取工作区…
    </div>
  )
}
const Delivery = dynamic(() => import('./Delivery'), { loading: Loading })
const Dashboard = dynamic(() => import('./Dashboard'), { loading: Loading })
const Modeling = dynamic(() => import('./Modeling'), { loading: Loading })
const Voice = dynamic(() => import('./voice'), { loading: Loading })
const Evidence = dynamic(() => import('./evidence'), { loading: Loading })
const Automation = dynamic(() => import('./Automation'), { loading: Loading })
const Followup = dynamic(() => import('./Followup'), { loading: Loading })
const Administration = dynamic(() => import('./Administration'), { loading: Loading })
const ModulePage = dynamic(() => import('./ModulePage'), { loading: Loading })
const readHash = () => location.hash.slice(1)
const emptyHash = () => ''
function replaceHash(hash: string) {
  // Keep fragment navigation in the browser. A deferred router update can
  // otherwise restore the landing URL after the user has already followed a link.
  if (readHash() !== hash) location.replace('#' + hash)
}

// Modules can pin a record with replaceState without navigating. Updating a
// notice must not cause Workbench to read that new hash and remount the page.
function Notices({ ref }: { ref: Ref<Toast> }) {
  const [notice, setNotice] = useState({ text: '', type: 'info' })
  const timer = useRef<number>(undefined)
  const toast: Toast = useCallback((text, type = 'info') => {
    setNotice({ text, type })
    clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setNotice({ text: '', type: 'info' }), 4300)
  }, [])
  useImperativeHandle(ref, () => toast, [toast])
  useEffect(() => () => clearTimeout(timer.current), [])
  return (
    <div id="notice" aria-live="polite">
      {notice.text && <div className={'toast ' + notice.type}>{notice.text}</div>}
    </div>
  )
}

export default function Workbench() {
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision((n) => n + 1), [])
  const subscribe = useCallback(
    (listener: () => void) => {
      let last = readHash()
      function navigate(event: HashChangeEvent) {
        if (event.newURL !== location.href) return
        const next = readHash()
        // A module can silently replace the form URL with a progress URL.
        // Returning to that form is a real navigation, even via a direct link
        // or browser history, but React still holds the original hash.
        if (next === last) return refresh()
        last = next
        listener()
      }
      window.addEventListener('hashchange', navigate)
      return () => window.removeEventListener('hashchange', navigate)
    },
    [refresh],
  )
  const hash = useSyncExternalStore(subscribe, readHash, emptyHash)
  const [session, setSession] = useState<Session | null>()
  const [blockedView, blockView] = useState<string>()
  const onAccessChange = useCallback(() => blockView(session?.view), [session])
  const accessChanged = Boolean(blockedView && blockedView === session?.view)
  const [fatal, setFatal] = useState('')
  const [check, setCheck] = useState({ reason: '' })
  const recheck = useCallback((reason: string) => {
    if (readHash().split('/')[0] === 'service') return
    // Never carry an object route or an editor into a different workspace.
    replaceHash('')
    setSession(undefined)
    setFatal('')
    setCheck({ reason })
  }, [])
  const [busy, setBusy] = useState<'switch' | 'logout' | null>(null)
  const notices = useRef<Toast>(null)
  const toast = useCallback<Toast>((text, type) => notices.current?.(text, type), [])
  const go = useCallback(
    (to: string) => {
      const next = to.replace(/^#/, '')
      if (readHash() === next) refresh()
      else location.hash = next
    },
    [refresh],
  )
  const api = useMemo(
    () => client(session ?? null, () => setSession((s) => (s === session ? null : s))),
    [session],
  )
  const service = hash.split('/')[0] === 'service'
  const active = session ? routeFor(session.user, hash) : null
  const canonical = active && hash.split('/')[0] !== active ? active : hash
  useEffect(() => {
    const controller = new AbortController()
    readWorkspace(controller.signal)
      .then((value) => {
        if (controller.signal.aborted) return
        setSession(value)
        if (check.reason) toast(recoveryNotice(check.reason, value))
      })
      .catch((e) => {
        if (!controller.signal.aborted) setFatal(describe(e))
      })
    return () => controller.abort()
  }, [check, toast])
  const activeSession = useRef(session)
  useEffect(() => {
    activeSession.current = session
  }, [session])
  useEffect(
    () =>
      watchWorkspace(
        () => recheck('peer'),
        () => activeSession.current,
      ),
    [recheck],
  )
  useEffect(() => {
    function onError(e: PromiseRejectionEvent) {
      if (e.reason?.name !== 'AbortError') toast(describe(e.reason), 'error')
      else e.preventDefault()
    }
    function onShow(e: PageTransitionEvent) {
      if (e.persisted) location.reload()
    }
    window.addEventListener('pageshow', onShow)
    window.addEventListener('unhandledrejection', onError)
    return () => {
      window.removeEventListener('pageshow', onShow)
      window.removeEventListener('unhandledrejection', onError)
    }
  }, [toast])
  useEffect(() => {
    if (!service && active && canonical !== hash && readHash() === hash) replaceHash(canonical)
    const section = service ? '服务反馈' : active ? pages[active][0] : session === null ? '登录' : ''
    document.title = (section ? section + ' · ' : '') + 'FDG ' + productName
    window.scrollTo(0, 0)
  }, [service, active, canonical, hash, session])

  const switchTenant = useCallback(
    async (tenant: string, destination?: string) => {
      setBusy('switch')
      try {
        const updated = await api<Session>('/api/switch', { method: 'POST', body: { tenant } })
        announceChange()
        setSession(updated)
        replaceHash(destination || landing(updated.user))
        toast('已切换至' + updated.user.tenant_name)
      } catch (e) {
        if (needsRecheck(e)) {
          announceChange()
          recheck('switch')
        } else toast(describe(e), 'error')
      } finally {
        setBusy(null)
      }
    },
    [api, toast, recheck],
  )
  const signout = useCallback(async () => {
    setBusy('logout')
    try {
      await api('/api/logout', { method: 'POST' })
      announceChange()
      setSession(null)
      replaceHash('')
    } catch (e) {
      if (needsRecheck(e)) {
        announceChange()
        recheck('logout')
      } else toast(describe(e), 'error')
    } finally {
      setBusy(null)
    }
  }, [api, toast, recheck])

  function content() {
    // Unmount the old workspace before awaiting the switch. An outstanding
    // read may still resolve after the server has committed the new tenant.
    if (busy === 'switch')
      return (
        <div role="status" className="page-status">
          <LoaderCircle className="spin" size={20} />
          正在切换工作区…
        </div>
      )
    if (service)
      return (
        <main className="wb-alone">
          <Followup key={hash + revision} view="service" {...{ hash, api, go, toast, refresh }} />
        </main>
      )
    if (fatal)
      return (
        <main className="panel wb-center stack" role="alert">
          <h1>无法连接工作台</h1>
          <p>{fatal}</p>
          <button
            onClick={() => {
              setFatal('')
              setCheck({ ...check })
            }}
          >
            {check.reason ? '重新核对登录状态' : '重新连接'}
          </button>
        </main>
      )
    if (session === undefined) return <Loading />
    if (!session || !active)
      return (
        <Login
          invite={hash.startsWith('invite/')}
          onLogin={(next) => {
            announceChange()
            setSession(next)
          }}
        />
      )
    const props = {
      accessChanged,
      onAccessChange,
      user: session.user,
      session,
      updateSession: (next: Session) => {
        announceChange()
        setSession((current) => (current === session ? next : current))
      },
      recheck,
      api,
      view: active,
      hash: canonical,
      toast,
      go,
      refresh,
      signout,
      switchTenant,
    }
    const key = [session.user.id, session.user.tenant, canonical, revision].join(':')
    // A confirmed access change also invalidates the shell's scope and navigation.
    if (accessChanged)
      return (
        <main className="wb-alone">
          <Modeling {...props} />
        </main>
      )
    if (active === 'invite')
      return (
        <main className="wb-alone">
          <ModulePage key={key} {...props} />
        </main>
      )
    const Component =
      active === 'dashboard' || active === 'guide'
        ? Dashboard
        : active === 'delivery'
          ? Delivery
          : active === 'modeling'
            ? Modeling
            : active === 'voice'
              ? Voice
              : active === 'automation'
                ? Automation
                : active === 'cases'
                  ? Followup
                  : ['workspace', 'audit', 'account'].includes(active)
                    ? Administration
                    : ['samples', 'rubrics', 'insights'].includes(active)
                      ? Evidence
                      : ModulePage
    return (
      <Shell {...props} locked={busy !== null}>
        <Component key={key} {...props} />
      </Shell>
    )
  }
  return (
    <>
      {content()}
      <Notices ref={notices} />
    </>
  )
}
