import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react'
import {
  Building2,
  ChevronDown,
  ChevronRight,
  LogOut,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  RefreshCw,
  X,
} from 'lucide-react'
import { Badge } from './ui/Feedback'
import { PageFinder } from './ui/PageFinder'
import { Brand } from './Brand'
import { menuFor, pages, type View } from '../lib/navigation'
import type { WorkspaceProps } from '../lib/types'

// Only a user-initiated page refresh can be cancelled. An access change must
// still unmount the previous workspace immediately.
const RefreshWarning = createContext<RefObject<string> | null>(null)

export function useRefreshWarning(message: string) {
  const warningRef = useContext(RefreshWarning)
  useLayoutEffect(() => {
    if (!warningRef || !message) return
    warningRef.current = message
    return () => {
      warningRef.current = ''
    }
  }, [warningRef, message])
}

type NavigationProps = Pick<WorkspaceProps, 'session' | 'user' | 'signout'> & {
  menu: ReturnType<typeof menuFor>
  parent: View
  locked: boolean
  closeButton: RefObject<HTMLButtonElement | null>
  onClose: () => void
}

function Sidebar({ menu, parent, user, session, signout, locked, onClose, closeButton }: NavigationProps) {
  const nav = useRef<HTMLElement>(null)
  useLayoutEffect(() => {
    const list = nav.current!
    function revealActivePage() {
      const active = list.querySelector('a[aria-current]')
      if (!active) return
      const item = active.getBoundingClientRect()
      const bounds = list.getBoundingClientRect()
      if (item.bottom > bounds.bottom) list.scrollTop += item.bottom - bounds.bottom + 4
      else if (item.top < bounds.top) list.scrollTop += item.top - bounds.top - 4
    }
    // A deep link or a newly opened drawer may start below the fold.
    const observer = new ResizeObserver(revealActivePage)
    observer.observe(list)
    return () => observer.disconnect()
  }, [parent])
  return (
    <aside className="wb-side" id="sidebar" aria-label="工作区导航">
      <div className="brand-line">
        <Brand />
        <button className="ghost wb-menu" ref={closeButton} aria-label="关闭菜单" onClick={onClose}>
          <X size={19} />
        </button>
      </div>
      <nav ref={nav} aria-label="主导航">
        {menu.map(({ name, links }) => (
          <div key={name}>
            <div className="nav-title">{name}</div>
            {links.map((key) => {
              const [label, Icon] = pages[key]
              return (
                <a
                  key={key}
                  title={label}
                  href={'#' + key}
                  aria-current={key === parent ? 'page' : undefined}
                  onClick={onClose}
                >
                  <Icon size={17} strokeWidth={1.8} aria-hidden />
                  <span>{label}</span>
                </a>
              )
            })}
          </div>
        ))}
      </nav>
      <div className="wb-user row">
        <a className="wb-avatar" href="#account" aria-label="账户设置" onClick={onClose}>
          {Array.from(user.name)[0]}
        </a>
        <a className="user-info" href="#account" onClick={onClose}>
          <b>{user.name}</b>
          <small>
            {session.roles[user.role] === user.name ? '@' + user.username : session.roles[user.role]}
          </small>
        </a>
        <button
          id="logout"
          className="ghost"
          aria-label="退出登录"
          title="退出登录"
          onClick={signout}
          disabled={locked}
        >
          <LogOut size={17} />
        </button>
      </div>
    </aside>
  )
}

export function Shell({
  children,
  session,
  user,
  view,
  refresh,
  switchTenant,
  signout,
  locked,
}: WorkspaceProps & { children: ReactNode; locked: boolean }) {
  const [open, setOpen] = useState(false)
  const [compact, setCompact] = useState(false)
  const menuButton = useRef<HTMLButtonElement>(null)
  const closeButton = useRef<HTMLButtonElement>(null)
  const warningRef = useRef('')
  function refreshFromHeader() {
    if (!warningRef.current || window.confirm(warningRef.current)) refresh()
  }
  const menu = menuFor(user)
  const active = view as View
  const parent = active === 'voice' ? 'modeling' : active
  const section = menu.find((g) => g.links.includes(parent))
  useEffect(() => {
    if (!open) return
    const trigger = menuButton.current
    const desktop = window.matchMedia('(min-width: 831px)')
    const close = () => setOpen(false)
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') close()
    }
    closeButton.current?.focus({ preventScroll: true })
    document.addEventListener('keydown', escape)
    desktop.addEventListener('change', close)
    window.addEventListener('hashchange', close)
    return () => {
      document.removeEventListener('keydown', escape)
      desktop.removeEventListener('change', close)
      window.removeEventListener('hashchange', close)
      trigger?.focus({ preventScroll: true })
    }
  }, [open])
  const toggleLabel = compact ? '展开侧栏' : '收起侧栏'
  const ToggleIcon = compact ? PanelLeftOpen : PanelLeftClose
  return (
    <div className={'wb-shell fdg-shell' + (open ? ' shown' : '')} data-compact={compact || undefined}>
      {open && (
        <button className="nav-shade" tabIndex={-1} onClick={() => setOpen(false)} aria-label="收起导航" />
      )}
      <Sidebar
        {...{ menu, parent, user, session, signout, locked, closeButton }}
        onClose={() => setOpen(false)}
      />
      <div className="wb-content" inert={open}>
        <header className="wb-top">
          <div className="top-left">
            <button
              ref={menuButton}
              className="ghost wb-menu"
              aria-label="菜单"
              aria-controls="sidebar"
              aria-expanded={open}
              onClick={() => setOpen(true)}
            >
              <Menu size={20} />
            </button>
            <button
              type="button"
              className="ghost rail-toggle"
              aria-label={toggleLabel}
              title={toggleLabel}
              aria-controls="sidebar"
              aria-expanded={!compact}
              onClick={() => setCompact(!compact)}
            >
              <ToggleIcon size={18} aria-hidden />
            </button>
            <label className="tenant-control">
              <Building2 size={16} aria-hidden />
              <select
                disabled={locked}
                aria-label="切换租户"
                id="tenant"
                value={user.tenant}
                onChange={(e) => switchTenant(e.target.value)}
              >
                {session.tenants.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
              <ChevronDown size={14} />
            </label>
            <span className="context">
              {section?.name || '个人'}
              <ChevronRight size={14} />
              {parent !== active && (
                <>
                  <a href={'#' + parent}>{pages[parent][0]}</a>
                  <ChevronRight size={14} />
                </>
              )}
              <b>{pages[active][0]}</b>
            </span>
          </div>
          <div className="top-right">
            <PageFinder menu={menu} active={parent} disabled={locked} />
            <span className="wb-launch">本地隔离环境</span>
            <Badge tone={user.mode === 'full' ? 'good' : 'warn'}>
              {user.mode === 'full' ? '全轨迹接入' : '仅输入输出'}
            </Badge>
            <button
              className="ghost"
              aria-label="刷新页面"
              title="刷新页面"
              id="refresh"
              onClick={refreshFromHeader}
            >
              <RefreshCw size={16} />
            </button>
          </div>
        </header>
        <main className="wb-view" aria-busy={locked}>
          <RefreshWarning.Provider value={warningRef}>{children}</RefreshWarning.Provider>
        </main>
      </div>
    </div>
  )
}
