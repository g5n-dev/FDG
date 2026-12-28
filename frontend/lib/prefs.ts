// Theme + language preferences. Shared by the Next shell and the legacy
// native client (web/app.js reads the same localStorage keys).
//
// Keys use the established `fdg:` prefix. The inline bootstrap in layout.tsx
// applies them before first paint to avoid a flash of the wrong theme.

export type Theme = 'light' | 'dark' | 'system'
export type Lang = 'zh' | 'en'

export const THEME_KEY = 'fdg:theme'
export const LANG_KEY = 'fdg:lang'
export const PREFS_EVENT = 'fdg:prefs'

export function readTheme(): Theme {
  if (typeof window === 'undefined') return 'light'
  const v = window.localStorage.getItem(THEME_KEY)
  return v === 'dark' || v === 'system' ? v : 'light'
}

export function readLang(): Lang {
  if (typeof window === 'undefined') return 'zh'
  return window.localStorage.getItem(LANG_KEY) === 'en' ? 'en' : 'zh'
}

export function resolveTheme(theme: Theme): 'light' | 'dark' {
  if (theme !== 'system') return theme
  if (typeof window === 'undefined' || !window.matchMedia) return 'light'
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

export function applyTheme(theme: Theme) {
  const root = document.documentElement
  const resolved = resolveTheme(theme)
  root.dataset.theme = resolved
  root.style.colorScheme = resolved
}

export function applyLang(lang: Lang) {
  document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN'
}

export function setTheme(theme: Theme) {
  window.localStorage.setItem(THEME_KEY, theme)
  applyTheme(theme)
  window.dispatchEvent(new CustomEvent(PREFS_EVENT, { detail: { theme } }))
}

export function setLang(lang: Lang) {
  window.localStorage.setItem(LANG_KEY, lang)
  applyLang(lang)
  window.dispatchEvent(new CustomEvent(PREFS_EVENT, { detail: { lang } }))
}

// Cross-tab sync: another tab changing prefs fires a storage event.
export function watchPrefs(onChange: () => void): () => void {
  function onStorage(e: StorageEvent) {
    if (e.key === THEME_KEY || e.key === LANG_KEY || e.key === null) onChange()
  }
  window.addEventListener('storage', onStorage)
  window.addEventListener(PREFS_EVENT, onChange)
  const mq = window.matchMedia?.('(prefers-color-scheme: dark)')
  const onSystem = () => {
    if (readTheme() === 'system') {
      applyTheme('system')
      onChange()
    }
  }
  mq?.addEventListener?.('change', onSystem)
  return () => {
    window.removeEventListener('storage', onStorage)
    window.removeEventListener(PREFS_EVENT, onChange)
    mq?.removeEventListener?.('change', onSystem)
  }
}

// Inline bootstrap executed before first paint. Kept as a string so the CSP
// hasher in fdg/frontend.py can whitelist it automatically. Must stay in sync
// with readTheme/readLang/resolveTheme above.
export const BOOTSTRAP = `(function(){try{var d=document.documentElement;var t=localStorage.getItem('fdg:theme');var r=t==='dark'?'dark':t==='system'?(window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):'light';d.dataset.theme=r;d.style.colorScheme=r;var l=localStorage.getItem('fdg:lang');d.lang=l==='en'?'en':'zh-CN';}catch(e){}})();`
