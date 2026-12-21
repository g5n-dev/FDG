import { useEffect, useRef, useState } from 'react'
import type { WorkspaceProps } from '../lib/types'
import { describe } from '../lib/api'

import { escapeText, scopedApi } from '../lib/compatibility'

// These existing modules own only the contents of their route container.
// Never interpolate unescaped API values into a dialog template.
function dialog(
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
