import { useRef, useState } from 'react'
import { Braces, ChevronRight, Database } from 'lucide-react'
import {
  pageKinds,
  type Contracts,
  type Field,
  type Operation,
  type Report,
  type Shape,
} from '../../web/site-scan.js'
import s from './SiteScan.module.css'

function Fields({ fields }: { fields: Field[] }) {
  if (!fields.length) return <small>清单未声明字段。</small>
  return (
    <dl className={s.schema}>
      {fields.map((field, index) => (
        <div key={index}>
          <dt style={{ paddingInlineStart: Math.min(5, field.path.split('.').length - 1) * 10 }}>
            <code>{field.path}</code>
            {field.ref && <span> → {field.ref}</span>}
          </dt>
          <dd>
            <code>
              {field.type}
              {field.format && ' · ' + field.format}
            </code>
            <span>
              {field.required ? '必填' : '可选'} · {field.nullable ? '可空' : '不可空'}
            </span>
          </dd>
        </div>
      ))}
    </dl>
  )
}

function responseKind(status: string) {
  if (status.startsWith('2')) return '成功响应'
  if (status.startsWith('4') || status.startsWith('5')) return '失败响应'
  return '其他响应'
}

function Payload({ shape }: { shape: Shape }) {
  const { status, media, name, fields } = shape
  const title = status ? responseKind(status) + ' ' + status : '请求体'
  return (
    <details open={fields.length <= 6}>
      <summary>{[title, media, name].filter(Boolean).join(' · ')}</summary>
      {fields.length || media ? <Fields fields={fields} /> : <small>清单未声明响应体。</small>}
    </details>
  )
}

const identity = (op: Operation) => op.method + ' ' + op.path

function OperationDetail({
  operation,
  pages,
  names,
  reveal,
}: {
  operation: Operation
  pages: Report['pages']
  names: Set<string>
  reveal: (name: string) => void
}) {
  const linked = new Set<string>()
  const shapes = [...operation.request, ...operation.responses]
  for (const shape of shapes) if (names.has(shape.name)) linked.add(shape.name)
  for (const field of [...operation.parameters, ...shapes.flatMap((shape) => shape.fields)]) {
    if (names.has(field.ref)) linked.add(field.ref)
  }
  return (
    <section className={s.detail} aria-label="接口详情">
      <div>
        <h4>
          <span className={s.method}>{operation.method}</span>
          <code>{operation.path}</code>
        </h4>
        <small>operationId · {operation.operation_id || '未声明'}</small>
      </div>
      {operation.gaps.length > 0 && (
        <div className={s.warning}>
          <b>该接口仍有缺口</b>
          {operation.gaps.map((gap, i) => (
            <div key={i}>{gap}</div>
          ))}
        </div>
      )}
      {operation.pages.length > 0 && (
        <div>
          <b>页面线索</b>
          {operation.pages.map((path) => {
            const page = pages.find((item) => item.path === path)
            return (
              <small key={path}>
                {page ? page.name + ' · ' + pageKinds[page.kind] : '本次未读到页面'} · {path}
              </small>
            )
          })}
          <small>来自清单声明，实际调用关系待核实。</small>
        </div>
      )}
      {linked.size > 0 && (
        <div className={s.linked}>
          <b>关联对象</b>
          {[...linked].map((name) => (
            <button type="button" key={name} onClick={() => reveal(name)}>
              {name}
              <ChevronRight size={14} aria-hidden />
            </button>
          ))}
        </div>
      )}
      {operation.parameters.length > 0 ? (
        <details open>
          <summary>请求参数 · {operation.parameters.length} 项</summary>
          <Fields fields={operation.parameters} />
        </details>
      ) : (
        <small>未声明请求参数</small>
      )}
      {operation.request.length > 0 ? (
        operation.request.map((shape, i) => <Payload key={'request' + i} shape={shape} />)
      ) : (
        <small>未声明请求体</small>
      )}
      {operation.responses.length > 0 ? (
        operation.responses.map((shape, i) => <Payload key={'response' + i} shape={shape} />)
      ) : (
        <small>未声明响应</small>
      )}
    </section>
  )
}

function Inventory({ contracts, pages }: { contracts: Contracts; pages: Report['pages'] }) {
  const { operations, objects, declared, modeled, gaps } = contracts
  const [query, setQuery] = useState('')
  const [selected, select] = useState('')
  const [name, pick] = useState('')
  const picker = useRef<HTMLSelectElement>(null)
  const words = query.trim().toLowerCase().split(/\s+/)
  const filtered = operations.filter((op) => {
    const text = (identity(op) + ' ' + op.operation_id).toLowerCase()
    return words.every((word) => text.includes(word))
  })
  const current = filtered.find((op) => identity(op) === selected) ?? filtered[0]
  const model = objects.find((object) => object.name === name) ?? objects[0]
  return (
    <>
      <div>
        <b>
          {declared
            ? '已建模 ' + modeled + ' / ' + declared + ' 个声明接口'
            : '未读到有效接口声明，接口覆盖范围未知'}{' '}
          · {objects.length} 个数据对象
        </b>
        <small>按授权的 OpenAPI 清单建模，解析时不发起接口调用。清单外的覆盖范围未知。</small>
      </div>
      {gaps.length > 0 && (
        <details className={s.warning} open={gaps.length <= 3}>
          <summary>接口清单缺口 · {gaps.length} 项</summary>
          {gaps.map((gap, i) => (
            <div key={i}>{gap}</div>
          ))}
        </details>
      )}
      {operations.length > 0 && (
        <>
          <div className={s.lookup}>
            <input
              type="search"
              aria-label="查找接口"
              placeholder="方法、路径或 operationId"
              autoComplete="off"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <span role="status">
              {filtered.length ? '匹配 ' + filtered.length + ' 个接口' : '没有匹配的接口'}
            </span>
          </div>
          {current && (
            <div className={s.inspect}>
              <div className={s.pages} role="group" aria-label="已登记接口">
                {filtered.map((op) => (
                  <button
                    type="button"
                    key={identity(op)}
                    aria-pressed={current === op}
                    onClick={() => select(identity(op))}
                  >
                    <span>
                      <span className={s.method}>{op.method}</span>
                      {op.operation_id}
                      <code>{op.path}</code>
                      {op.gaps.length > 0 && <small>有缺口</small>}
                    </span>
                    <ChevronRight size={16} aria-hidden />
                  </button>
                ))}
              </div>
              <OperationDetail
                key={identity(current)}
                operation={current}
                pages={pages}
                names={new Set(objects.map((o) => o.name))}
                reveal={(target) => {
                  pick(target)
                  picker.current?.focus()
                }}
              />
            </div>
          )}
        </>
      )}
      {model && (
        <section className={s.detail} aria-label="数据对象">
          <div className={s.row}>
            <h4 className={s.inline}>
              <Database size={15} aria-hidden /> 数据对象
            </h4>
            <select
              ref={picker}
              aria-label="选择数据对象"
              value={model.name}
              onChange={(event) => pick(event.target.value)}
            >
              {objects.map((object) => (
                <option key={object.name} value={object.name}>
                  {object.name}
                </option>
              ))}
            </select>
          </div>
          <Fields key={model.name} fields={model.fields} />
        </section>
      )}
    </>
  )
}

export default function SiteInterfaces({ report }: { report: Report }) {
  return (
    <section className={s.interfaces} aria-label="业务接口与数据结构">
      <h4 className={s.inline}>
        <Braces size={16} aria-hidden /> 业务接口与数据结构
      </h4>
      {report.contracts ? (
        <Inventory contracts={report.contracts} pages={report.pages} />
      ) : (
        <small>本次没有授权接口清单，接口覆盖范围未知。页面字段仅代表已读到的界面。</small>
      )}
    </section>
  )
}
