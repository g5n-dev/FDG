'use client'
export default function ErrorPage({ reset }: { reset: () => void }) {
  return (
    <main className="panel wb-center stack" role="alert">
      <h1>暂时无法打开此页</h1>
      <p>如果刚才提交过操作，请先检查记录，避免重复提交。</p>
      <div className="row">
        <button className="primary" onClick={reset}>
          重试
        </button>
        <button onClick={() => location.reload()}>重新加载工作台</button>
      </div>
    </main>
  )
}
