// Both workbenches start from the FDE portfolio already scoped by /api/dashboard.
export function groupPortfolio(rows, dimension) {
  const names = new Map()
  const groups = new Map()
  if (dimension === 'tenant') {
    for (const { name } of rows) names.set(name, (names.get(name) || 0) + 1)
  }
  for (const row of rows) {
    let key, label
    if (dimension === 'tenant') {
      key = row.id
      label = names.get(row.name) > 1 ? row.name + ' · ' + key : row.name || key
    } else if (dimension === 'industry') {
      key = row.industry?.trim() || ''
      label = key || '未声明行业'
    } else if (dimension === 'mode') {
      key = row.mode || ''
      label = key === 'full' ? '全轨迹' : key === 'io' ? '仅输入输出' : '未声明接入范围'
    } else {
      throw new RangeError('未知的分组维度')
    }
    if (!groups.has(key)) groups.set(key, { key, label, rows: [] })
    groups.get(key).rows.push(row)
  }
  return [...groups.values()]
}

export function total(rows, field) {
  if (!rows.length) return null
  let sum = 0
  for (const row of rows) {
    const count = row[field]
    if (!Number.isSafeInteger(count) || count < 0) return null
    sum += count
    if (!Number.isSafeInteger(sum)) return null
  }
  return sum
}

export function fraction(numerator, denominator) {
  if (!Number.isFinite(numerator) || !Number.isFinite(denominator) ||
      denominator <= 0 || numerator < 0 || numerator > denominator) return null
  return numerator / denominator
}

// Carry the tenant in a drill-down so a bookmarked link cannot silently
// substitute another workspace's receipts.
export function usagePath(tenant, metric) {
  const kind = metric === 'model_disputes' ? 'disputes' : metric === 'model_estimated' ? 'estimated' : ''
  return kind ? 'models/ledger/by/' + encodeURIComponent(tenant) + '/' + kind + '/0' : ''
}
