import { useEffect, useRef } from 'react'
import styles from './ReviewProgress.module.css'

export function ReviewProgress({ count, goal }: { count: number; goal: number }) {
  const previous = useRef(count)
  const gain = useRef<HTMLSpanElement>(null)
  const medal = useRef<SVGSVGElement>(null)
  const complete = count >= goal

  useEffect(() => {
    // The first accepted sample of a new round goes from the previous goal to one.
    const advanced = count > 0 && count !== previous.current
    previous.current = count
    if (!advanced || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return

    const plus = gain.current?.animate(
      [
        { opacity: 0, transform: 'translateY(4px)' },
        { opacity: 1, transform: 'translateY(0)', offset: 0.24 },
        { opacity: 1, transform: 'translateY(-2px)', offset: 0.7 },
        { opacity: 0, transform: 'translateY(-8px)' },
      ],
      { duration: 780, easing: 'ease-out' },
    )
    const shine = complete
      ? medal.current?.animate(
          [
            { transform: 'scale(1)' },
            { transform: 'scale(1.12) rotate(-6deg)', filter: 'brightness(1.14)' },
            { transform: 'scale(1)' },
          ],
          { duration: 480, easing: 'ease-out' },
        )
      : undefined
    return () => {
      plus?.cancel()
      shine?.cancel()
    }
  }, [count, complete])

  return (
    <div className={styles.round} data-complete={complete || undefined}>
      <svg ref={medal} width="36" height="38" viewBox="0 0 36 38" fill="none" aria-hidden>
        <path d="m9 20-3 16 7-4 4 5 3-16m7-1 3 16-7-4-4 5-3-16" fill="currentColor" />
        <circle cx="18" cy="16" r="15" fill="currentColor" />
        <circle cx="18" cy="16" r="12" stroke="white" strokeOpacity=".7" />
        <path d="m18 7 2.7 5.7 6.3.8-4.6 4.5 1.2 6.3-5.6-3-5.6 3 1.2-6.3L9 13.5l6.3-.8Z" />
      </svg>
      <div className={styles.caption}>
        <span>{complete ? '本轮达成' : '本轮已完成'}</span>
        <span className={styles.gain} ref={gain} aria-hidden>
          +1
        </span>
        <span className={styles.count}>
          <strong>{count}</strong> / {goal}
        </span>
      </div>
      <progress
        className={styles.track}
        aria-label="本轮标注进度"
        aria-valuemin={0}
        aria-valuenow={count}
        aria-valuemax={goal}
        value={count}
        max={goal}
      />
    </div>
  )
}
