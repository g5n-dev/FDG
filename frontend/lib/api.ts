import type { Api, ApiOptions, Session } from './types'

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
    public data: unknown,
  ) {
    super(
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && 'message' in detail
          ? String(detail.message)
          : '操作未完成，请检查输入。',
    )
  }
}

export function client(session: Session | null, expired?: () => void): Api {
  return async function request<T>(path: string, options: ApiOptions = {}): Promise<T> {
    const url = new URL(path, location.origin)
    if (!path.startsWith('/api/') || url.origin !== location.origin || !url.pathname.startsWith('/api/')) {
      throw Error('只允许调用工作台接口。')
    }
    const headers = new Headers(options.headers)
    const { body, method, signal } = options
    if (session) {
      headers.set('X-CSRF-Token', session.csrf)
      headers.set('X-Tenant', session.user.tenant)
    }
    const json = body != null && !(body instanceof FormData) && typeof body !== 'string'
    if (json) headers.set('Content-Type', 'application/json')
    let response: Response
    try {
      const init: RequestInit = {
        headers,
        method,
        signal,
        body: json ? JSON.stringify(body) : (body as BodyInit | undefined),
        credentials: 'same-origin',
        redirect: 'error',
        cache: 'no-store',
      }
      response = await fetch(url, init)
      if (
        session && (method ?? 'GET').toUpperCase() === 'GET' &&
        !url.pathname.startsWith('/api/service/') &&
        response.ok && response.headers.get('X-FDG-View') !== session.view
      ) {
        // Never read a previous session's body. Retry a safe read once, never a write.
        await response.body?.cancel()
        headers.set('Cache-Control', 'no-cache')
        response = await fetch(url, init)
        if (response.ok && response.headers.get('X-FDG-View') !== session.view) {
          await response.body?.cancel()
          throw new ApiError(409, '工作区已变化，请刷新后重试。', null)
        }
      }
    } catch (error) {
      if (signal?.aborted || error instanceof ApiError) throw error
      throw Error('无法连接服务，请检查网络后重试。')
    }
    const data = response.status === 204 ? {} : await response.json().catch(() => null)
    if (response.status === 401 && session) expired?.()
    if (!response.ok || !data) {
      throw new ApiError(
        response.status,
        data?.detail ?? data?.error ?? '服务暂时不可用，请稍后重试。',
        data,
      )
    }
    return data as T
  }
}

export function describe(error: unknown) {
  return error instanceof Error ? error.message : '请求未完成，请重试。'
}
