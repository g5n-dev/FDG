import { apiToken, field, h, opts } from './cap_ui.js'
import { parseDraft, parseProposal } from './model-config.js'

export const features = {
  claim: '承诺识别',
  generate: '候选生成',
  vision: '图文理解',
  transcribe: '语音转写',
  configure: '配置助手',
}
export const adapters = {
  rule: '内置规则',
  openai_local: '本机 OpenAI 兼容接口',
  openai_transcription: '本机语音转写接口',
}
const types = [
  ['rule', '内置规则', '本地判定'],
  ['generate', '大语言模型', '文本 → 文本'],
  ['vision', '多模态', '图片 + 文本'],
  ['transcribe', '语音转写', '音频 → 文本'],
  ['configure', '配置助手', '需求 → 草稿'],
]
const names = {
  model: '模型',
  feature: '能力',
  adapter: '接口',
  revision: '版本',
  purpose: '用途',
  unit: '单位',
  quota: '总额',
  context: '上下文',
  max_cents_per_call: '费用上限',
  name: '名称',
}
const labels = {
  feature: features,
  adapter: adapters,
  purpose: { batch: '后台批处理', interactive: '仅交互使用', both: '交互与后台' },
  unit: { requests: '次请求', tokens: 'Token', cents: '分', slots: '并发槽' },
}
const display = (key, value) => labels[key]?.[value] || value || '未填写'

export function planTerms(p) {
  const amount =
    Number.isSafeInteger(p.quota) && p.quota > 0
      ? `${p.quota.toLocaleString('zh-CN')} ${display('unit', p.unit)}`
      : '未提供'
  return `总额 ${amount} · ${display('purpose', p.purpose)} · 方案 ${p.id}`
}

const planName = (p) => p.name + ' · ' + p.model + (p.adapter === 'rule' ? '' : ' · ' + p.revision)

export function planLabel(p, items) {
  const name = planName(p)
  return items.some((other) => other.id !== p.id && planName(other) === name)
    ? name + ' · ' + planTerms(p)
    : name
}

export function studio(data) {
  const assistants = data.items.filter(
    (p) =>
      p.capabilities.includes('configure') &&
      p.active &&
      p.terms_confirmed &&
      !p.problems.length &&
      !p.disputed &&
      p.available > 0 &&
      (!p.expires_at || Date.parse(p.expires_at) > Date.now()),
  )
  return `<section class="panel cap-stack model-studio" aria-label="模型配置">
    <div class="cap-header"><h2>选择模型类型</h2><small>选择后可继续手动填写或用对话调整</small></div>
    <div class="model-types">${types.map(([kind, title, subtitle]) => `<button type="button" data-type="${kind}" aria-label="${title}" aria-pressed="false"><b>${title}</b><small>${subtitle}</small></button>`).join('')}</div>
    <div class="model-brief">
      <div class="cap-stack">
        <label class="field">配置需求<textarea maxlength="2048" rows="2" placeholder="多模态，模型 vision-v2，Token Plan 50000，上下文 8192"></textarea></label>
        <div class="row"><button type="button" class="btn" data-parse>解析到表单</button><small>本地解析中文指令或 JSON，不计量</small></div>
      </div>
      <div class="cap-stack">
        ${field('使用本租户的配置助手', 'assistant_id', opts([['', '选择已登记的助手'], ...assistants.map((p) => [p.id, planLabel(p, assistants)])]))}
        <div class="row"><button type="button" class="btn" data-assist disabled>调用助手并计量</button><small data-price>${assistants.length ? '只发送左侧需求' : '先选择「配置助手」登记交互模型'}</small></div>
      </div>
    </div>
    <small>请勿在需求中输入密钥、凭证或地址。建议仅填入当前表单，需人工核对并保存。</small>
    <div data-local-result role="status" hidden></div>
    <div data-agent-result role="status" hidden></div>
    <div data-model-preview aria-live="polite" hidden></div>
    <div class="cap-header model-required" data-model-required hidden>
      <span role="status"></span><button type="button" class="btn">填写模型标识</button>
    </div>
  </section>`
}

export function bindStudio(root, data, send, store, readLedger) {
  const form = root.querySelector('#cap-register')
  const editor = root.querySelector('.model-studio')
  const f = form.elements
  const preview = editor?.querySelector('[data-model-preview]')
  const read = () => Object.fromEntries(Object.keys(names).map((k) => [k, f[k].value]))
  const clearAccess = () => {
    f.terms_confirmed.checked = false
    f.endpoint.value = ''
    f.credential_ref.value = ''
  }
  // Select elements already expose their new value when change fires.
  // Compare with the last applied configuration, including after an undo.
  let original
  let applied = read()
  const required = editor?.querySelector('[data-model-required]')
  if (required) required.querySelector('button').onclick = () => f.model.focus()
  function refresh(editingModel = false) {
    const local = f.adapter.value === 'rule',
      speech = f.adapter.value === 'openai_transcription'
    root.querySelector('#cap-cost').hidden = f.unit.value !== 'cents'
    f.max_cents_per_call.disabled = f.unit.value !== 'cents'
    root.querySelector('#cap-endpoint').hidden = local
    f.model.readOnly = f.revision.readOnly = local
    f.endpoint.required = !local
    f.endpoint.placeholder =
      'http://127.0.0.1:端口/v1/' + (speech ? 'audio/transcriptions' : 'chat/completions')
    if (!editingModel) applied = read()
    if (!editor) return
    f.model.placeholder = local ? '' : '填写服务端实际部署的模型标识'
    required.hidden = local || !!f.model.value.trim()
    if (!required.hidden)
      required.querySelector('span').textContent =
        `${features[f.feature.value]}还缺模型标识。请核对部署版本与连接地址后再保存。`
    const selected = local ? 'rule' : f.feature.value === 'claim' ? 'generate' : f.feature.value
    for (const b of editor.querySelectorAll('button[data-type]'))
      b.setAttribute('aria-pressed', String(b.dataset.type === selected))
    if (!original) return
    const fields = read()
    const changes = Object.keys(names)
      .filter((k) => fields[k] !== original[k])
      .map(
        (k) => `<span>${names[k]}　${h(display(k, original[k]))} → <b>${h(display(k, fields[k]))}</b></span>`,
      )
    // Keep the undo button mounted across blur/change and pointer events.
    if (preview.hidden) {
      preview.hidden = false
      preview.innerHTML = `<div class="cap-header"><b>当前草稿 · 未保存</b><button type="button" class="btn" data-undo>撤销填入</button></div><div class="model-diff"></div><small>撤销会恢复填入前的表单。连接地址、凭证引用和授权需重新核对。</small>`
      preview.querySelector('[data-undo]').onclick = () => {
        for (const [key, value] of Object.entries(original)) f[key].value = value
        original = null
        clearAccess()
        preview.hidden = true
        preview.replaceChildren()
        refresh()
        editor.querySelector('[data-parse]').focus()
      }
    }
    preview.querySelector('.model-diff').innerHTML = changes.join('') || '与填入前相同'
  }
  function choose(kind) {
    const previous = applied.adapter === 'rule' ? 'rule' : applied.feature
    f.adapter.value =
      kind === 'rule' ? 'rule' : kind === 'transcribe' ? 'openai_transcription' : 'openai_local'
    if (kind === 'rule') {
      f.model.value = 'claim-rules'
      f.revision.value = '1'
    } else if (previous !== kind) {
      f.model.value = ''
      f.revision.value = '1'
    }
    if (previous === 'configure' && kind !== 'configure') f.purpose.value = 'batch'
    f.feature.value = kind === 'rule' ? 'claim' : kind
    if (kind === 'configure') f.purpose.value = 'interactive'
    clearAccess()
    refresh()
  }
  form.onchange = (e) => {
    if (e.target === f.adapter)
      choose({ rule: 'rule', openai_local: 'claim', openai_transcription: 'transcribe' }[f.adapter.value])
    else if (e.target === f.feature) choose(f.feature.value)
    refresh()
  }
  form.oninput = (e) => {
    if (e.target !== f.terms_confirmed) f.terms_confirmed.checked = false
    if (e.target === f.model && applied.model && f.model.value.trim() !== applied.model.trim()) {
      f.revision.value = '1'
      clearAccess()
    }
    if (e.target.tagName !== 'SELECT') refresh(e.target === f.model)
  }
  refresh()
  if (!editor) return
  const instruction = editor.querySelector('textarea'),
    agent = editor.querySelector('select')
  const result = editor.querySelector('[data-agent-result]'),
    call = editor.querySelector('[data-assist]')
  const say = (message) => {
    result.hidden = false
    result.textContent = message
  }
  let pendingId = ''
  let retryId = ''
  const current = () => data.items.find((p) => p.id === agent.value)
  async function reconcile(row) {
    const { items, ledger } = await readLedger(row.reservation)
    const plan = items.find((p) => p.id === row.model_id)
    const entry = ledger?.length === 1 && ledger[0]
    if (
      !editor.isConnected ||
      !plan ||
      !plan.capabilities.includes('configure') ||
      plan.unit !== row.unit ||
      entry?.id !== row.reservation ||
      entry.model_id !== plan.id ||
      entry.kind !== 'inference' ||
      entry.status !== row.status ||
      entry.actual !== row.actual ||
      entry.usage_source !== row.usage_source ||
      entry.estimated !== row.estimated ||
      !Number.isSafeInteger(plan.available)
    )
      throw Error('无法核对用量')
    Object.assign(
      data.items.find((p) => p.id === plan.id),
      plan,
    )
    return plan
  }
  const refreshAgent = () => {
    const p = current()
    call.disabled =
      !p ||
      !!pendingId ||
      (!retryId && !!store.ids().length) ||
      !p.active ||
      !p.available ||
      !!p.problems.length ||
      !!p.disputed
    if (p) {
      const available = '可用 ' + p.available.toLocaleString('zh-CN') + ' ' + display('unit', p.unit)
      editor.querySelector('[data-price]').textContent = available + ' · ' + planTerms(p)
    } else if (agent.options.length > 1) editor.querySelector('[data-price]').textContent = '仅发送配置需求'
  }
  agent.onchange = refreshAgent
  class FeeConflict extends Error {}
  function apply(draft) {
    // An omitted unit refers to the current plan. Never show a fee change
    // in the preview if registration would silently drop it.
    if (draft.max_cents_per_call !== undefined &&
        (draft.max_cents_per_call > 0) !== ((draft.unit || f.unit.value) === 'cents'))
      throw new FeeConflict('单次费用上限只适用于按金额计量的方案，请同时明确金额单位和正数上限。')
    if (
      (draft.feature || f.feature.value) === 'configure' &&
      draft.purpose &&
      draft.purpose !== 'interactive'
    )
      throw Error('配置助手仅允许交互用途。')
    if (!draft.feature && draft.model && f.adapter.value === 'rule' && draft.model !== 'claim-rules')
      throw Error('请指定模型能力，或先选择对应的模型类型。')
    if (!draft.feature && f.adapter.value === 'rule' && draft.revision && draft.revision !== '1')
      throw Error('内置规则固定为版本 1。请先选择其他模型类型。')
    original = read()
    if (draft.feature) choose(draft.feature)
    if (draft.model && draft.model !== f.model.value) f.revision.value = '1'
    for (const [key, value] of Object.entries(draft)) f[key].value = String(value)
    clearAccess()
    refresh()
  }
  for (const b of editor.querySelectorAll('button[data-type]')) b.onclick = () => choose(b.dataset.type)
  editor.querySelector('[data-parse]').onclick = () => {
    try {
      apply(parseDraft(instruction.value))
      editor.querySelector('[data-local-result]').textContent = '已在本机解析。可在下方继续调整。'
    } catch (error) {
      editor.querySelector('[data-local-result]').textContent = error.message
    } finally {
      editor.querySelector('[data-local-result]').hidden = false
    }
  }
  function receipt(row, id, mid) {
    return (
      row?.operation_id === id &&
      row.kind === 'inference' &&
      /^quota[\w-]{20}$/.test(row.reservation) &&
      (!mid || mid === row.model_id) &&
      data.items.some(
        (p) => p.id === row.model_id && p.capabilities.includes('configure') && p.unit === row.unit,
      )
    )
  }
  function link(row) {
    const a = document.createElement('a')
    a.href = '#models/ledger/entry/' + row.reservation
    a.textContent = ' 核对这笔台账 →'
    // A later selection must not change the plan shown on this receipt.
    const source = document.createElement('small')
    source.textContent = '本次计量方案 ' + row.model_id
    result.append(source, a)
  }
  function recover(id) {
    pendingId = id
    say('上次助手调用的用量待核对，不会自动重发。')
    call.disabled = true
    const retry = document.createElement('button')
    retry.type = 'button'
    retry.className = 'btn'
    retry.textContent = '核对助手回执'
    result.append(retry)
    retry.onclick = async () => {
      retry.disabled = true
      try {
        const row = await send('receipt', { kind: 'configuration', operation_id: id })
        if (!editor.isConnected) return
        if (row?.status === 'missing' && row.kind === 'configuration' && row.operation_id === id) {
          say('未查到这次调用。可沿用原操作号，重新填写并核对需求后再手动提交。')
          const reuse = document.createElement('button')
          reuse.type = 'button'
          reuse.className = 'btn'
          reuse.textContent = '沿用原操作号'
          result.append(reuse)
          reuse.onclick = () => {
            pendingId = ''
            retryId = id
            say('将沿用原操作号。请核对助手与需求，点击调用后才会重试。')
            refreshAgent()
            instruction.focus()
          }
          return
        }
        if (!receipt(row, id)) {
          retry.textContent = '尚未查到回执，再次核对'
          return
        }
        await reconcile(row)
        pendingId = ''
        store.forget(id)
        say(row.status === 'settled' ? '已核对用量，原建议未保存。' : '调用待对账，请先查看台账。')
        link(row)
        if (store.ids().length) recover(store.ids()[0])
        else refreshAgent()
      } catch {
        retry.textContent = '核对失败，再次核对'
      } finally {
        retry.disabled = false
      }
    }
  }
  refreshAgent()
  if (store.ids().length) recover(store.ids()[0])
  call.onclick = async () => {
    const text = instruction.value.trim(),
      p = current()
    if (!text || !p) return say('请填写配置需求并选择助手。')
    if (!retryId && store.ids().length) return recover(store.ids()[0])
    const id = retryId || apiToken()
    retryId = ''
    const frozen = [
      ...root.querySelectorAll(
        '.model-studio button,.model-studio textarea,.model-studio select,#cap-register :is(button,input,select)',
      ),
    ].filter((el) => !el.disabled)
    frozen.forEach((el) => {
      el.disabled = true
    })
    editor.querySelector('[data-local-result]').hidden = true
    say('助手正在生成建议，尚未修改配置。')
    store.remember(id)
    let uncertain = false
    try {
      const row = await send('infer', {
        text,
        model_id: p.id,
        operation_id: id,
        capability: 'configure',
        purpose: 'interactive',
      })
      if (!editor.isConnected) return
      if (!receipt(row, id, p.id)) {
        uncertain = true
        return
      }
      let live
      try {
        live = await reconcile(row)
      } catch {
        uncertain = true
        return
      }
      store.forget(id)
      if (
        !live.active ||
        live.problems.length ||
        !live.terms_confirmed ||
        (live.expires_at && Date.parse(live.expires_at) <= Date.now())
      ) {
        say('助手配置已变更，未填入建议。请核对台账。')
      } else if (row.status !== 'settled' || !Number.isSafeInteger(row.actual) || row.actual < 0) {
        say('用量待核对，未使用助手建议。')
      } else {
        const amount =
          (row.estimated ? '上限估算用量 ' : row.estimated === false ? '用量 ' : '已记账 ') +
          row.actual +
          ' ' +
          display('unit', row.unit) +
          '。'
        try {
          if (row.duplicate || row.proposal_invalid || typeof row.output !== 'string') throw Error()
          apply(parseProposal(row.output))
          say(amount + '已填入助手建议。')
        } catch (error) {
          say(amount + (error instanceof FeeConflict ? error.message : '未得到可用配置。请明确能力与额度，原表单已保留。'))
        }
      }
      link(row)
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && ![408, 409].includes(error.status)) {
        store.forget(id)
        say(error.message)
      } else uncertain = true
    } finally {
      frozen.forEach((el) => {
        el.disabled = false
      })
      // Restoring the previous controls must not enable a hidden amount
      // field after a switch to another unit.
      if (form.isConnected) refresh()
      refreshAgent()
      if (uncertain) recover(id)
    }
  }
}

export function bindInference(form, items) {
  const f = form.elements,
    file = form.querySelector('input[type=file]')
  let previous = ''
  function sync() {
    const p = items.find((item) => item.id === f.model_id.value)
    if (!p) return
    if (previous !== p.id) {
      f.capability.innerHTML = opts(p.capabilities.map((k) => [k, features[k]]))
      f.purpose.value = p.purpose === 'interactive' ? 'interactive' : 'batch'
      previous = p.id
    }
    const voice = f.capability.value === 'transcribe',
      image = f.capability.value === 'vision'
    file.value = ''
    file.required = voice || image
    file.closest('label').hidden = !file.required
    file.accept = voice ? 'audio/wav,.wav' : 'image/png,image/jpeg'
    form.querySelector('[data-input]').textContent = voice
      ? '转写提示（可选）'
      : image
        ? '图片分析要求'
        : '待处理的脱敏文本'
    form.querySelector('[data-media]').textContent = voice
      ? '授权录音 · 16 位 PCM WAV，最多 60 秒、2 MiB'
      : '授权原图 · PNG / JPEG，最多 2 MiB'
    f.text.required = !voice
    if (voice || image) f.text.value = ''
    form.querySelector('[data-note]').textContent = voice
      ? '仅选择已授权录音。发送到所选本机语音端点，不会回写通话。'
      : image
        ? '请先移除图片中的隐私与元数据。将向所选本机端点发送原图。'
        : '承诺识别只判断文字表述，不能证明订单已完成。'
  }
  f.model_id.onchange = f.capability.onchange = sync
  sync()
}

export async function readMedia(form, values) {
  if (!['transcribe', 'vision'].includes(values.capability)) return values
  const file = form.querySelector('input[type=file]').files[0]
  if (!file || file.size > 2097152 || !file.size) throw Error('请选择不超过 2 MiB 的授权文件。')
  const reader = new FileReader()
  const data = await new Promise((resolve, reject) => {
    reader.onload = () => resolve(reader.result)
    reader.onerror = () => reject(Error('文件读取失败，请重新选择。'))
    reader.readAsDataURL(file)
  })
  if (
    !form.isConnected ||
    form.querySelector('input[type=file]').files[0] !== file ||
    Object.entries(values).some(([k, v]) => form.elements[k].value !== v)
  )
    throw Error('输入已变更，请核对后再试。')
  return { ...values, media: data.replace(/^data:audio\/(x-wav|wave);/, 'data:audio/wav;') }
}
