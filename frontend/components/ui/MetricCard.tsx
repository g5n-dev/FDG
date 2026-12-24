import type { ReactNode } from 'react'
import { ArrowUpRight, type LucideIcon } from 'lucide-react'
import styles from './MetricCard.module.css'

type MetricCardProps = {
  label: string
  value: ReactNode
  detail?: ReactNode
  icon?: LucideIcon
  href?: string
  tone?: 'jade' | 'blue' | 'violet' | 'amber'
}

export function MetricCard({ label, value, detail, icon: Icon, href, tone = 'jade' }: MetricCardProps) {
  const content = (
    <>
      <span className={styles.label}>
        {Icon && <Icon size={17} aria-hidden />}
        {label}
        {href && <ArrowUpRight className={styles.arrow} size={16} aria-hidden />}
      </span>
      <strong>{value}</strong>
      {detail != null && <small>{detail}</small>}
    </>
  )
  const className = 'panel ' + styles.card
  return href ? (
    <a href={href} data-tone={tone} className={className}>
      {content}
    </a>
  ) : (
    <div data-tone={tone} className={className}>
      {content}
    </div>
  )
}
