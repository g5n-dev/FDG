import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { ArrowUpRight, Cable, Search, X } from 'lucide-react'
import { pages, type View, type menuFor } from '../../lib/navigation'
import styles from './PageFinder.module.css'

type FinderProps = {
  menu: ReturnType<typeof menuFor>
  active: View
  disabled: boolean
}

export function PageFinder({ menu, active, disabled }: FinderProps) {
  const [open, setOpen] = useState(false)
  const button = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    function shortcut(event: globalThis.KeyboardEvent) {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.altKey ||
        event.shiftKey ||
        !(event.metaKey || event.ctrlKey) ||
        event.key.toLowerCase() !== 'k' ||
        (event.target instanceof HTMLElement &&
          event.target.closest('input,textarea,select,[contenteditable]')) ||
        document.querySelector('dialog[open], [aria-modal="true"]') ||
        button.current?.closest('[inert]') ||
        button.current?.disabled
      )
        return
      event.preventDefault()
      button.current?.click()
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  return (
    <>
      <button
        type="button"
        ref={button}
        className={styles.trigger}
        aria-label="查找页面"
        title="查找页面 (Ctrl / ⌘ + K)"
        aria-keyshortcuts="Control+k Meta+k"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        disabled={disabled}
      >
        <Search size={16} aria-hidden />
        <span>查找页面</span>
        <kbd>
          {typeof navigator !== 'undefined' && navigator.platform.includes('Mac') ? '⌘ K' : 'Ctrl K'}
        </kbd>
      </button>
      {open && !disabled && <FinderDialog menu={menu} active={active} onClose={() => setOpen(false)} />}
    </>
  )
}

function FinderDialog({ menu, active, onClose }: Omit<FinderProps, 'disabled'> & { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const term = query.trim().toLowerCase()
  const results = menu.flatMap(({ name, links }) => {
    const matches: { href: string; name: string; label: string; Icon: typeof Cable }[] = links
      .filter((key) => (name + ' ' + pages[key][0] + ' ' + key).toLowerCase().includes(term))
      .map((key) => ({ href: key, name, label: pages[key][0], Icon: pages[key][1] }))
    if (
      term &&
      links.includes('connections') &&
      '工具连接器 connectors openapi swagger mcp fdg 插件'.includes(term)
    ) {
      matches.push({ href: 'connections/connectors', name, label: '工具连接器', Icon: Cable })
    }
    return matches
  })
  useEffect(() => {
    const box = dialog.current!
    box.showModal()
    input.current?.focus()
    const close = () => box.close()
    window.addEventListener('hashchange', close)
    return () => window.removeEventListener('hashchange', close)
  }, [])

  function navigate(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.nativeEvent.isComposing || event.metaKey || event.altKey || event.ctrlKey) return
    if (event.key === 'Escape') {
      event.preventDefault()
      dialog.current?.close()
      return
    }
    const links = Array.from(dialog.current!.querySelectorAll('a'))
    const index = links.findIndex((link) => link === event.target)
    if (event.key === 'Enter' && event.target === input.current) {
      event.preventDefault()
      links[0]?.click()
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const next = event.key === 'ArrowDown' ? index + 1 : index === -1 ? links.length - 1 : index - 1
      const destination = links[next] ?? input.current
      destination?.focus()
    }
  }

  return (
    <dialog
      ref={dialog}
      className={styles.dialog}
      aria-label="查找页面"
      onClose={onClose}
      onKeyDown={navigate}
      onClick={(event) => {
        if (event.target === event.currentTarget) dialog.current?.close()
      }}
    >
      <div className={styles.input}>
        <Search size={20} aria-hidden />
        <input
          ref={input}
          type="search"
          aria-label="页面或分组名称"
          placeholder="输入页面或分组名称"
          autoComplete="off"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <button
          type="button"
          className="ghost"
          aria-label="关闭页面查找"
          onClick={() => dialog.current?.close()}
        >
          <X size={18} aria-hidden />
        </button>
      </div>
      <div className={styles.results} key={term}>
        {results.map(({ href, name, label, Icon }) => {
          return (
            <a
              key={href}
              href={'#' + href}
              aria-current={active === href ? 'page' : undefined}
              onClick={() => dialog.current?.close()}
            >
              <Icon size={17} aria-hidden />
              {label}
              <small>{name}</small>
              <ArrowUpRight size={15} aria-hidden />
            </a>
          )
        })}
        {!results.length && <p role="status">没有匹配的页面，请更换关键词。</p>}
      </div>
      <footer>↑ ↓ 选择　 Enter 打开　 Esc 关闭</footer>
    </dialog>
  )
}
