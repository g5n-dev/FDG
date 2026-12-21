// Fill a local form only. No inferred defaults, adapter selection, network or persistence.
const labels = {
  feature: {
    claim: ['承诺识别'],
    generate: ['候选生成', '生成候选'],
    transcribe: ['语音转写', '语音转写模型', '语音转文字', '语音识别'],
    vision: ['多模态', '多模态模型', '视觉理解', '图像理解'],
    configure: ['配置助手', '模型配置助手', '配置建议'],
  },
  unit: {
    requests: ['次', '请求', '次请求', '请求次数'],
    tokens: ['token', 'token plan'],
    slots: ['并发', '并发槽', '个并发槽'],
    cents: ['分', '金额', '按分'],
  },
  purpose: {
    batch: ['批量', '批处理', '后台批处理'],
    interactive: ['交互', '仅交互', '仅交互使用'],
    both: ['交互与后台', '后台与交互', '交互与批处理', '两者都用'],
  },
}
const ranges = { quota: [1, 1_000_000_000], context: [128, 1_000_000], max_cents_per_call: [0, 1_000_000] }
const lengths = { name: 70, model: 90, revision: 64 }
const restricted =
  /:\/\/|localhost|\/v\d+\/|(?:\d{1,3}\.){3}\d{1,3}|fdg_cred_|(?:^|[^a-z0-9])sk[-_]|bearer|password|credential|secret|(?:api|access|auth|refresh)[\s_-]*(?:key|token)|endpoint|authorization|密钥|密码|凭证|令牌|口令|授权|端点|网址|发布|上线|启用|停用/i

function invalid() {
  throw new Error('请明确填写模型、能力或额度等配置。每项仅指定一个值，不含地址、凭证或发布设置。')
}

function input(text) {
  if (typeof text !== 'string' || text.length > 2048 || !text.trim()) invalid()
  return text.trim()
}

function validate(draft) {
  if (!Object.keys(draft).length) invalid()
  for (const [key, value] of Object.entries(draft)) {
    if (Object.hasOwn(labels, key)) {
      if (typeof value !== 'string' || !Object.hasOwn(labels[key], value)) invalid()
    } else if (Object.hasOwn(ranges, key)) {
      const [min, max] = ranges[key]
      if (!Number.isSafeInteger(value) || value < min || value > max) invalid()
    } else if (Object.hasOwn(lengths, key)) {
      if (typeof value !== 'string' || restricted.test(value.normalize('NFKC')) || /\p{C}/u.test(value))
        invalid()
      const clean = value.trim()
      const format = key === 'model' ? /^[a-z0-9][a-z0-9_.:/-]*$/i : /^[\p{L}\p{N}][\p{L}\p{N} ._+:/()-]*$/u
      if (!format.test(clean) || [...clean].length > lengths[key]) invalid()
      draft[key] = clean
    } else invalid()
  }
  const { unit, max_cents_per_call: cost } = draft
  if (unit && cost !== undefined && (unit === 'cents' ? cost === 0 : cost > 0)) invalid()
  return draft
}

// Only a flat JSON object may cross the proposal boundary. JSON.parse alone
// silently keeps the last duplicate, including the same key spelled with escapes.
export function parseProposal(text) {
  const source = input(text)
  let draft
  try {
    draft = JSON.parse(source)
  } catch {
    invalid()
  }
  if (!draft || typeof draft !== 'object' || Array.isArray(draft)) invalid()
  // Count keys and inspect numeric literals outside strings. Reject decimals
  // before JS can round a near-integer such as 1.0000000000000001 down to 1.
  const shape = source.replace(/"(?:[^"\\]|\\.)*"/g, '""')
  if (shape.match(/:/g)?.length !== Object.keys(draft).length || /:\s*(?:-|\d+[eE.])/.test(shape)) invalid()
  return validate(draft)
}

function option(key, text) {
  const value = text.toLowerCase()
  return Object.keys(labels[key]).find((code) => code === value || labels[key][code].includes(value))
}

function put(draft, key, value) {
  if (value === undefined || (Object.hasOwn(draft, key) && draft[key] !== value)) invalid()
  draft[key] = value
}

function amount(draft, key, text) {
  const match = /^(0|[1-9]\d*)\s*(万?)\s*(.*)$/.exec(text)
  if (!match) invalid()
  const [, digits, scale, suffix] = match
  put(draft, key, Number(digits) * (scale ? 10000 : 1))
  if (!suffix) return
  const unit = option('unit', suffix)
  if (key === 'quota') put(draft, 'unit', unit)
  else if (unit !== (key === 'context' ? 'tokens' : 'cents')) invalid()
}

const fields = {
  name: '资源名称|名称',
  model: '模型标识|模型名称|模型',
  revision: '版本',
  feature: '模型能力|能力',
  purpose: '允许用途|用途',
  unit: '计量单位|单位',
  quota: '本期总额|总额度|额度',
  context: '上下文上限|上下文',
  max_cents_per_call: '单次费用上限|单次上限',
}
const assignments = Object.entries(fields).map(([key, names]) => [
  key,
  new RegExp(
    '^(?:' +
      key +
      '|' +
      names +
      ')(?:\\s*(?:[:：=]|改为|改成|调整为|调整到|设置为|设为|为)\\s*|\\s+|(?=\\d))(.+)$',
    'i',
  ),
])

function clause(draft, raw) {
  const text = raw.replace(
    /^(?:请帮我|帮我|请)?(?:把|将|修改|调整|(?:新增|添加|登记)(?:一个|一款)?)?\s*/,
    '',
  )
  // A model family alone says nothing about which operation to enable.
  if (/^(大语言模型|语言模型|LLM)$/i.test(text)) return
  for (const [key, pattern] of assignments) {
    const match = pattern.exec(text)
    if (!match) continue
    const value = match[1].trim()
    if (Object.hasOwn(ranges, key)) amount(draft, key, value)
    else put(draft, key, Object.hasOwn(labels, key) ? option(key, value) : value)
    return
  }
  for (const key of ['feature', 'purpose', 'unit']) {
    const value = option(key, text)
    if (value) return put(draft, key, value)
  }
  const plan = /^(按请求|按次|按并发槽|按金额|按Token|Token\s+Plan)(?:计费|计量)?\s*[:：=]?\s*(.*)$/i.exec(
    text,
  )
  if (plan) {
    put(draft, 'unit', option('unit', plan[1].replace(/^按/, '').replace(/\s+/g, ' ')))
    if (plan[2]) amount(draft, 'quota', plan[2])
    return
  }
  if (/^\d+\s*万?\s*(?:次|次请求|Token[s]?|并发槽|分)$/i.test(text)) return amount(draft, 'quota', text)
  invalid()
}

export function parseDraft(text) {
  const source = input(text)
  if (source.startsWith('{')) return parseProposal(source)
  if (restricted.test(source)) invalid()
  const draft = {}
  for (const part of source.split(/[，,；;。\r\n]+/)) {
    if (part.trim()) clause(draft, part.trim())
  }
  return validate(draft)
}
