import { useState, type FormEvent } from 'react'
import {
  ArrowRight,
  Eye,
  EyeOff,
  LockKeyhole,
  UserRound,
  ShieldCheck,
  LoaderCircle,
  CircleHelp,
} from 'lucide-react'
import { Brand } from './Brand'
import { client, describe } from '../lib/api'
import type { Session } from '../lib/types'
import styles from './Login.module.css'

/* Project each rounded sheet through the same plane. The drawing scales without bitmaps. */
function Layers() {
  return (
    <svg className={styles.layers} viewBox="0 0 760 410" aria-hidden="true" fill="none">
      <defs>
        <pattern id="fdg-isometric" width="144" height="72" patternUnits="userSpaceOnUse">
          <path d="M0 0 144 72M0 72 144 0" stroke="#a3f0cd" strokeOpacity=".14" strokeWidth=".8" />
          <path d="M68 36h8m-4-4v8" stroke="#a3f0cd" strokeOpacity=".46" />
        </pattern>
        <radialGradient id="fdg-fade">
          <stop offset=".32" stopColor="white" />
          <stop offset="1" stopColor="white" stopOpacity="0" />
        </radialGradient>
        <mask id="fdg-grid-mask">
          <ellipse cx="380" cy="215" rx="470" ry="224" fill="url(#fdg-fade)" />
        </mask>
        <linearGradient id="fdg-glass" x1="0" y1="0" x2="1" y2="1">
          <stop stopColor="#b3f8d5" />
          <stop offset=".55" stopColor="#47b697" />
          <stop offset="1" stopColor="#12725f" />
        </linearGradient>
        <linearGradient id="fdg-edge">
          <stop stopColor="#42ac93" />
          <stop offset=".48" stopColor="#d9ffe4" />
          <stop offset="1" stopColor="#50ab93" />
        </linearGradient>
      </defs>
      <rect width="760" height="410" fill="url(#fdg-isometric)" mask="url(#fdg-grid-mask)" />
      <g stroke="#95d6ba" strokeWidth="1" strokeDasharray="3 6" opacity=".6">
        <path d="M39 352 684 30M88 34l595 298M380 10v386" />
      </g>
      {Array.from({ length: 33 }, (_, index) => {
        const top = index === 32
        return (
          <g
            key={index}
            transform={`translate(380 ${270 - index * 4.25}) scale(1 .5) rotate(${index * 1.125 + 9})`}
          >
            <rect
              x="-166"
              y="-166"
              width="332"
              height="332"
              rx="38"
              fill={top ? 'url(#fdg-glass)' : '#103e36'}
              stroke="url(#fdg-edge)"
              strokeOpacity={0.27 + index * 0.022}
              strokeWidth={top ? 2 : 1.2}
            />
            {top &&
              Array.from({ length: 13 }, (_, i) => (
                <rect
                  key={i}
                  x={-154 + i * 10}
                  y={-154 + i * 10}
                  width={308 - i * 20}
                  height={308 - i * 20}
                  rx={35 - i * 1.5}
                  stroke="#defdeb"
                  strokeOpacity=".62"
                  strokeWidth="1.2"
                />
              ))}
          </g>
        )
      })}
      <path d="M365 134h30m-15-7v14" stroke="#ecfff5" strokeWidth="2" />
      {[
        [92, 326],
        [638, 53],
        [616, 299],
      ].map(([x, y]) => (
        <g key={x} transform={`translate(${x} ${y})`}>
          <circle r="9" stroke="#a3f0cd" strokeOpacity=".42" />
          <circle r="3.5" fill="#a3f0cd" />
        </g>
      ))}
    </svg>
  )
}

export default function Login({ invite, onLogin }: { invite: boolean; onLogin: (s: Session) => void }) {
  const [visible, setVisible] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const body = Object.fromEntries(new FormData(event.currentTarget))
      onLogin(await client(null)<Session>('/api/login', { method: 'POST', body }))
    } catch (e) {
      setError(describe(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <main className={styles.screen}>
      <section className={styles.art}>
        <Brand />
        <div className={styles.story}>
          <h1>
            {invite ? (
              <>
                回到原场景，
                <br />
                <span>独立完成判断。</span>
              </>
            ) : (
              <>
                跨项目复用方法，
                <br />
                <span>逐次验证变更。</span>
              </>
            )}
          </h1>
          <p>
            {invite
              ? '核验受邀身份后，进入你的专属答卷。'
              : '管理不同租户的 AI 与智能体项目，从授权接入到评测、回放与验收。'}
          </p>
        </div>
        <div className={styles.graphic}>
          <Layers />
        </div>
        <div className={styles.foot}>
          <ShieldCheck size={17} />
          租户隔离
          <span />
          独立授权
          <span />
          操作留痕
        </div>
      </section>
      <section className={styles.access}>
        <div className={styles.inner}>
          <h2>{invite ? '核验受邀身份' : '登录 FDG'}</h2>
          <p>{invite ? '请使用收到指派的专家账号。' : '使用组织分配的账号进入授权工作区。'}</p>
          <form className="wb-form" onSubmit={login}>
            <label htmlFor="username">账号</label>
            <div className={styles.entry}>
              <UserRound size={18} />
              <input
                id="username"
                name="username"
                autoComplete="username"
                required
                maxLength={64}
                placeholder="请输入账号"
              />
            </div>
            <label htmlFor="password">密码</label>
            <div className={styles.entry}>
              <LockKeyhole size={18} />
              <input
                id="password"
                type={visible ? 'text' : 'password'}
                name="password"
                autoComplete="current-password"
                required
                maxLength={200}
                placeholder="请输入密码"
              />
              <label className={styles.peek} title={visible ? '隐藏密码' : '显示密码'}>
                <input
                  type="checkbox"
                  checked={visible}
                  onChange={(e) => setVisible(e.target.checked)}
                  aria-label="显示密码"
                />
                {visible ? <EyeOff size={18} /> : <Eye size={18} />}
              </label>
            </div>
            {error && (
              <p className="err" role="alert">
                {error}
              </p>
            )}
            <button type="submit" className="primary" disabled={busy}>
              {busy ? (
                <>
                  <LoaderCircle className="spin" size={18} />
                  正在核验
                </>
              ) : (
                <>
                  {invite ? '进入我的答卷' : '登录'}
                  <ArrowRight size={18} />
                </>
              )}
            </button>
          </form>
          <details className={styles.help}>
            <summary>
              <CircleHelp size={15} />
              登录遇到问题
            </summary>
            <p>
              本地首次启动时，管理员可在数据目录的 initial-accounts.txt
              查看初始账号。已修改密码的账号请使用新密码。
            </p>
          </details>
        </div>
        <span className={styles.environment}>
          <i />
          本地隔离环境
        </span>
      </section>
    </main>
  )
}
