import { useEffect, useRef, useState } from 'react'
import type { WorkspaceProps } from '../lib/types'
import { describe } from '../lib/api'

import { dialog, escapeText, scopedApi } from '../lib/compatibility'

function load(view: string) {
  switch (view) {
    case 'summary':
    case 'reviews':
    case 'tasks':
    case 'invite':
      return import('../../web/reviews.js')
    case 'optimization':
    case 'experiments':
      return import('../../web/optimization.js')
    case 'connections':
    case 'ontology':
    case 'models':
      return import('../../web/capabilities.js')
    case 'ai':
      return import('../../web/assistant.js')
    default:
      throw Error('没有对应的业务模块。')
  }
}

export default function ModulePage({
  api,
  user,
  session,
  view,
  hash,
  toast,
  go,
  refresh,
  switchTenant,
  signout,
}: WorkspaceProps) {
  const host = useRef<HTMLDivElement>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    const root = document.createElement('div')
    root.innerHTML = '<p class="loading">正在读取授权数据…</p>'
    host.current!.replaceChildren(root)
    const scoped = scopedApi(api, signal)
    load(view)
      .then((module) => {
        if (signal.aborted) return
        return module.render({
          root,
          api: scoped,
          user,
          view,
          hash,
          go,
          toast,
          refresh,
          switchTenant,
          signout,
          signal,
          dialog,
          roles: session.roles,
          tenants: session.tenants,
          esc: escapeText,
          automationEnabled: true,
        })
      })
      .catch((e) => {
        if (!signal.aborted) setError(describe(e))
      })
    return () => {
      controller.abort()
      root.remove()
    }
  }, [api, user, session, view, hash, toast, go, refresh, switchTenant, signout])
  return error ? (
    <section className="panel stack" role="alert">
      <h2>暂时无法打开此页</h2>
      <p>{error}</p>
      <div className="row">
        <button onClick={refresh}>重试</button>
        <button onClick={signout}>退出登录</button>
      </div>
    </section>
  ) : (
    <>
      <div ref={host} />
      <dialog id="promptBox" />
    </>
  )
}
