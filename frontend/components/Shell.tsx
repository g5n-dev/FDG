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
import { Building2, ChevronDown, ChevronRight, LogOut, Menu, RefreshCw, X } from 'lucide-react'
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
    function close(e: KeyboardEvent) {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('keydown', close)
    return () => document.removeEventListener('keydown', close)
  }, [open])
  return (
    <div className={'wb-shell fdg-shell' + (open ? ' shown' : '')}>
      {open && <button className="nav-shade" onClick={() => setOpen(false)} aria-label="收起导航" />}
      <aside className="wb-side" id="sidebar">
        <div className="brand-line">
          <Brand />
          <button className="ghost wb-menu" aria-label="关闭菜单" onClick={() => setOpen(false)}>
            <X size={19} />
          </button>
        </div>
        <nav aria-label="主导航">
          {menu.map(({ name, links }) => (
            <div key={name}>
              <div className="nav-title">{name}</div>
              {links.map((key) => {
                const [label, Icon] = pages[key]
                return (
                  <a
                    key={key}
                    href={'#' + key}
                    aria-current={key === parent ? 'page' : undefined}
                    onClick={() => setOpen(false)}
                  >
                    <Icon size={17} strokeWidth={1.8} aria-hidden />
                    {label}
                  </a>
                )
              })}
            </div>
          ))}
        </nav>
        <div className="wb-user row">
          <a className="wb-avatar" href="#account" aria-label="账户设置" onClick={() => setOpen(false)}>
            {Array.from(user.name)[0]}
          </a>
          <a href="#account" onClick={() => setOpen(false)}>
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
      <div className="wb-content">
        <header className="wb-top">
          <div className="top-left">
            <button
              className="ghost wb-menu"
              aria-label="菜单"
              aria-controls="sidebar"
              aria-expanded={open}
              onClick={() => setOpen(true)}
            >
              <Menu size={20} />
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
            <span className="wb-launch">本地隔离环境</span>
            <span className={'badge ' + (user.mode === 'full' ? 'good' : 'warn')}>
              {user.mode === 'full' ? '全轨迹接入' : '仅输入输出'}
            </span>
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
