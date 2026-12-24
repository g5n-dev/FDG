import type { ReactNode } from 'react'
import { AlertCircle, Inbox, LoaderCircle, RefreshCw } from 'lucide-react'

export function Badge({
  tone,
  children,
}: {
  tone?: 'good' | 'warn' | 'bad' | 'gray' | ''
  children: ReactNode
}) {
  return <span className={tone ? 'badge ' + tone : 'badge'}>{children}</span>
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="console-state">
      <Inbox size={26} aria-hidden="true" />
      <strong>{title}</strong>
      {children}
    </div>
  )
}

export function Pending({ error, reload }: { error?: string; reload: () => void }) {
  if (!error)
    return (
      <div className="console-state" role="status">
        <LoaderCircle className="spin" size={22} aria-hidden="true" />
        正在读取数据…
      </div>
    )
  return (
    <div className="console-state" role="alert">
      <AlertCircle size={24} aria-hidden="true" />
      <strong>{error}</strong>
      <button onClick={reload}>
        <RefreshCw size={14} />
        重试
      </button>
    </div>
  )
}
