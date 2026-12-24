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
  ChevronDown,
} from 'lucide-react'
import { Brand } from './Brand'
import { client, describe } from '../lib/api'
import type { Session } from '../lib/types'
import styles from './Login.module.css'

// A decorative signal, deliberately independent of tenant or assessment data.
function Signal() {
  return (
    <svg
      className={styles.signal}
      viewBox="0 -40 760 420"
      preserveAspectRatio="none"
      aria-hidden="true"
      fill="none"
    >
      <defs>
        <linearGradient id="fdg-thread">
          <stop stopColor="#56bba6" />
          <stop offset=".3" stopColor="#b8ffe1" />
          <stop offset=".54" stopColor="#72f0b8" />
          <stop offset=".78" stopColor="#d2ffe9" />
          <stop offset="1" stopColor="#65c5ce" />
        </linearGradient>
        <linearGradient id="fdg-guide" x2="0" y2="1">
          <stop stopColor="#a6efd8" stopOpacity="0" />
          <stop offset=".46" stopColor="#a6efd8" stopOpacity=".48" />
          <stop offset="1" stopColor="#a6efd8" stopOpacity="0" />
        </linearGradient>
      </defs>
      <g stroke="url(#fdg-thread)" strokeWidth="1">
        {Array.from({ length: 48 }, (_, i) => (
          <path
            key={i}
            d={`M-5 ${137 + i * 3}
              C100 ${300 - i * 3} 128 ${33 + i * 1.3} 258 ${133 + i * 3}
              S427 ${362 - i * 7} 536 ${126 - i * 1.6}
              S677 ${103 + i * 5} 765 ${175 + i * 2}`}
            opacity={0.92 - i * 0.016}
          />
        ))}
      </g>
      {[
        [201, 110],
        [424, 259],
        [625, 18],
      ].map(([x, y]) => (
        <g key={x} transform={`translate(${x} 0)`}>
          <rect y="-40" width="1" height="420" fill="url(#fdg-guide)" />
          <g transform={`translate(0 ${y})`} strokeLinecap="round">
            <path
              d="M0 0h0"
              vectorEffect="non-scaling-stroke"
              stroke="#9bfcd4"
              strokeWidth="18"
              strokeOpacity=".23"
            />
            <path d="M0 0h0" vectorEffect="non-scaling-stroke" stroke="#072e27" strokeWidth="10" />
            <path d="M0 0h0" vectorEffect="non-scaling-stroke" stroke="#baffde" strokeWidth="6" />
          </g>
        </g>
      ))}
    </svg>
  )
}

function CredentialField({ name }: { name: 'username' | 'password' }) {
  const [visible, setVisible] = useState(false)
  const password = name === 'password'
  const label = password ? '密码' : '账号'
  const Icon = password ? LockKeyhole : UserRound
  return (
    <div className={styles.field}>
      <label htmlFor={name}>{label}</label>
      <div className={styles.entry}>
        <Icon size={18} aria-hidden />
        <input
          id={name}
          name={name}
          type={password && !visible ? 'password' : 'text'}
          autoComplete={password ? 'current-password' : 'username'}
          autoCapitalize="none"
          spellCheck={false}
          required
          maxLength={password ? 200 : 64}
          placeholder={'请输入' + label}
        />
        {password && (
          <label className={styles.peek} title={visible ? '隐藏密码' : '显示密码'}>
            <input
              type="checkbox"
              checked={visible}
              onChange={(e) => setVisible(e.target.checked)}
              aria-label="显示密码"
            />
            {visible ? <EyeOff size={18} aria-hidden /> : <Eye size={18} aria-hidden />}
          </label>
        )}
      </div>
    </div>
  )
}

export default function Login({ invite, onLogin }: { invite: boolean; onLogin: (s: Session) => void }) {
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
          <p className={styles.headline}>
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
          </p>
          <p>
            {invite
              ? '核验受邀身份后，进入你的专属答卷。'
              : '管理不同租户的 AI 与智能体项目，从授权接入到评测、回放与验收。'}
          </p>
        </div>
        <div className={styles.graphic}>
          <Signal />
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
          <h1>{invite ? '核验受邀身份' : '登录 FDG'}</h1>
          <p>{invite ? '请使用收到指派的专家账号。' : '使用组织分配的账号进入授权工作区。'}</p>
          <form className="wb-form" onSubmit={login} aria-busy={busy}>
            <CredentialField name="username" />
            <CredentialField name="password" />
            {error && (
              <p className="err" role="alert">
                {error}
              </p>
            )}
            <button type="submit" className="primary fdg-action" disabled={busy} aria-busy={busy}>
              {busy ? (
                <>
                  <LoaderCircle className="spin" size={18} aria-hidden />
                  正在核验
                </>
              ) : (
                <>
                  {invite ? '进入我的答卷' : '登录'}
                  <ArrowRight className={styles.arrow} size={18} aria-hidden />
                </>
              )}
            </button>
          </form>
          <details className={styles.help}>
            <summary>
              <CircleHelp size={15} />
              登录遇到问题
              <ChevronDown size={15} aria-hidden />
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
