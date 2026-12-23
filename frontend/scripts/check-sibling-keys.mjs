// Fail the build when two keyed elements can be siblings in one children
// array with the same key. React then cannot tell them apart: after the key
// changes it keeps the old subtree mounted next to the new one, so the stale
// element stays on screen and stays clickable.
//
// Only static children of the same element or fragment are compared. An
// element inside a .map() belongs to its own array, and two branches of one
// conditional never render together, so neither pair can collide.
import ts from 'typescript'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'

const ARRAY_CALLS = new Set(['map', 'flatMap', 'filter', 'forEach', 'reduce'])
const FRONTEND = join(import.meta.dirname, '..')
const ROOTS = ['app', 'components', 'lib']

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) walk(path, out)
    else if (name.endsWith('.tsx')) out.push(path)
  }
  return out
}

const isJsx = (node) => ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)
const isContainer = (node) => ts.isJsxElement(node) || ts.isJsxFragment(node)

function keyOf(node, src) {
  const tag = ts.isJsxElement(node) ? node.openingElement : node
  const attr = tag.attributes.properties.find(
    (a) => ts.isJsxAttribute(a) && a.name.getText(src) === 'key',
  )
  return attr?.initializer?.getText(src).trim()
}

// Items of one children array, each with the conditional branches it sits in.
function collectItems(node, src, path, items) {
  if (!node) return
  if (isJsx(node)) {
    const key = keyOf(node, src)
    if (key) items.push({ key, path, node })
    return
  }
  if (ts.isJsxFragment(node)) return
  if (ts.isParenthesizedExpression(node)) return collectItems(node.expression, src, path, items)
  if (ts.isConditionalExpression(node)) {
    collectItems(node.whenTrue, src, [...path, { id: node.getStart(src), branch: 'true' }], items)
    collectItems(node.whenFalse, src, [...path, { id: node.getStart(src), branch: 'false' }], items)
    return
  }
  if (ts.isBinaryExpression(node)) {
    collectItems(node.left, src, path, items)
    collectItems(node.right, src, path, items)
    return
  }
  if (ts.isCallExpression(node)) {
    const name = ts.isPropertyAccessExpression(node.expression)
      ? node.expression.name.getText(src)
      : null
    if (name && ARRAY_CALLS.has(name)) return // its own array: a separate key scope
    for (const arg of node.arguments) collectItems(arg, src, path, items)
    return
  }
  if (ts.isJsxExpression(node)) return collectItems(node.expression, src, path, items)
}

// Two items never render together when they sit in different branches of the
// same conditional. Anything else can coexist, including when one item is
// behind a conditional the other does not have.
function exclusive(a, b) {
  const mine = new Map(a.path.map((p) => [p.id, p.branch]))
  return b.path.some((p) => mine.has(p.id) && mine.get(p.id) !== p.branch)
}

const findings = []
for (const root of ROOTS) {
  for (const file of walk(join(FRONTEND, root))) {
    const src = ts.createSourceFile(
      file,
      readFileSync(file, 'utf8'),
      ts.ScriptTarget.Latest,
      true,
      ts.ScriptKind.TSX,
    )
    const line = (pos) => src.getLineAndCharacterOfPosition(pos).line + 1
    const visit = (node) => {
      if (isContainer(node)) {
        const items = []
        for (const child of node.children) collectItems(child, src, [], items)
        for (let i = 0; i < items.length; i += 1) {
          for (let j = i + 1; j < items.length; j += 1) {
            if (items[i].key !== items[j].key) continue
            if (exclusive(items[i], items[j])) continue
            findings.push({
              file: relative(FRONTEND, file),
              key: items[i].key,
              lines: [line(items[i].node.getStart(src)), line(items[j].node.getStart(src))],
            })
          }
        }
      }
      ts.forEachChild(node, visit)
    }
    ts.forEachChild(src, visit)
  }
}

if (findings.length) {
  console.error('两个兄弟元素共用了同一个 key，React 无法区分它们：')
  for (const f of findings) {
    console.error(`  ${f.file}:${f.lines.join(' 与 ')}  key=${f.key}`)
  }
  console.error('改用互不相同的前缀，例如 key={"optimize:" + id} 与 key={"changes:" + id}。')
  process.exit(1)
}
console.log('兄弟元素 key 检查通过。')
