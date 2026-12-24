import type { ReactNode } from 'react'

type HeaderProps = {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
  artwork?: ReactNode
  className?: string
  /** Use the parent grid's gap when the header is a grid item. */
  inGrid?: boolean
}

export function PageHeader({ title, description, actions, artwork, className = '', inGrid }: HeaderProps) {
  return (
    <header className={`page-head console-head ${className}`} data-in-grid={inGrid || undefined}>
      {artwork}
      <div className="console-title">
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions}
    </header>
  )
}
