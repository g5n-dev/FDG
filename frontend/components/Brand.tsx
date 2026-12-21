export const productName = '企业级 FDE 治理工具'

export function Brand() {
  return (
    <div className="fdg-logo">
      <svg viewBox="0 0 36 36" width="34" height="34" aria-hidden="true">
        <rect x="1" y="1" width="34" height="34" rx="10" fill="#103e34" />
        <path fill="#b6f5d6" d="M9 10h19l-5 5H9z" />
        <path fill="#78d8ac" d="M9 17h14l-5 5H9z" />
        <path fill="#f0fff7" d="M9 24h7l-5 5H9z" />
      </svg>
      <strong>FDG</strong>
      <span>{productName}</span>
    </div>
  )
}
