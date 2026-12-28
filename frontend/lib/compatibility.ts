import type { Api } from './types'
import { describe } from './api'

export const escapeText = (value: unknown) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c] ?? c,
  )

// Cancel all module requests when leaving its route, including tenant switches.
export function scopedApi(api: Api, signal: AbortSignal): Api {
  return (path, options = {}) => {
    signal.throwIfAborted()
    const combined = options.signal ? AbortSignal.any([signal, options.signal]) : signal
    return api(path, { ...options, signal: combined })
  }
}

// These existing modules own only the contents of their route container.
// Never interpolate unescaped API values into a dialog template.
export function dialog(
  title: string,
  body: string,
  submit?: (values: Record<string, FormDataEntryValue>, form: HTMLFormElement) => Promise<unknown>,
  label = '确认',
) {
  const box = document.getElementById('promptBox') as HTMLDialogElement

  box.innerHTML = `<form class="stack"><div class="spread"><h2>${escapeText(title)}</h2><button type="button" aria-label="关闭" class="ghost" data-x>✕</button></div>${body}<p class="err" role="alert"></p><div class="row" style="justify-content:flex-end"><button type="button" data-x>取消</button>${submit ? '<button class="primary" type="submit">' + escapeText(label) + '</button>' : ''}</div></form>`
  box.querySelectorAll('[data-x]').forEach((x) => x.addEventListener('click', () => box.close()))
  const form = box.querySelector('form')!
  form.onsubmit = async (e) => {
    e.preventDefault()
    if (!submit) return
    const button = form.querySelector<HTMLButtonElement>('[type=submit]')!
    button.disabled = true
    try {
      const res = await submit(Object.fromEntries(new FormData(form)), form)
      if (res !== false && form.isConnected) box.close()
    } catch (error) {
      form.querySelector('.err')!.textContent = describe(error)
    } finally {
      button.disabled = false
    }
  }
  if (!box.open) box.showModal()
  form.querySelector<HTMLElement>('input:not([type=hidden]),textarea,select')?.focus()
  return form
}
