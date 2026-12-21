import type { Api } from './types'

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
