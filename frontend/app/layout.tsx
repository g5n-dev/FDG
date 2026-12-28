import type { Metadata } from 'next'
import { productName } from '../components/Brand'
import type { ReactNode } from 'react'
import '../../web/base.css'
import '../../web/reviews.css'
import '../../web/capabilities.css'
import '../../web/optimization.css'
import '../../web/delivery.css'
import '../../web/theme.css'
import './globals.css'
import './shell.css'
import './console.css'
import './controls.css'
import { BOOTSTRAP } from '../lib/prefs'

export const metadata: Metadata = {
  title: 'FDG · ' + productName,
  description: '面向企业 FDE 团队，治理多租户 AI 与智能体项目的接入、调优、验收和变更。',
  icons: { icon: '/assets/mark.svg' },
  robots: { index: false, follow: false },
  referrer: 'no-referrer',
}
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: BOOTSTRAP }} />
      </head>
      <body>{children}</body>
    </html>
  )
}
