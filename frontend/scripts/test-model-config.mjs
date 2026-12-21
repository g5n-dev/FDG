import assert from 'node:assert/strict'
import test from 'node:test'
import { parseDraft, parseProposal } from '../../web/model-config.js'

test('对话只回填明确指定的字段，模型类别不等于用途', () => {
  assert.deepEqual(parseDraft('语音转写，模型 whisper-1，按请求 600 次'), {
    feature: 'transcribe',
    model: 'whisper-1',
    unit: 'requests',
    quota: 600,
  })
  assert.deepEqual(parseDraft('多模态，模型 vision-v2，Token Plan 50000，上下文 8192'), {
    feature: 'vision',
    model: 'vision-v2',
    unit: 'tokens',
    quota: 50000,
    context: 8192,
  })
  assert.deepEqual(parseDraft('大语言模型，模型 qwen-2，候选生成，额度 3 万 Token'), {
    feature: 'generate',
    model: 'qwen-2',
    unit: 'tokens',
    quota: 30000,
  })
  assert.deepEqual(parseDraft('大语言模型，模型 qwen-2'), { model: 'qwen-2' })
  assert.deepEqual(parseDraft('上下文改为 8192 Token'), { context: 8192 })
  assert.deepEqual(parseDraft('请把模型改成 qwen/qwen2:7b；将额度调整为 500 次'), {
    model: 'qwen/qwen2:7b',
    quota: 500,
    unit: 'requests',
  })
})

test('键值、用途、明确的计量单位和单次费用', () => {
  assert.deepEqual(parseDraft('名称：转写服务；版本 v1.2；用途=交互与后台；计量单位：并发槽；额度 3'), {
    name: '转写服务',
    revision: 'v1.2',
    purpose: 'both',
    unit: 'slots',
    quota: 3,
  })
  assert.deepEqual(parseDraft('配置助手，额度 5000 分，单次费用上限 50 分'), {
    feature: 'configure',
    unit: 'cents',
    quota: 5000,
    max_cents_per_call: 50,
  })
  assert.deepEqual(parseDraft('feature=claim\npurpose=batch\nunit=requests\nquota=14'), {
    feature: 'claim',
    purpose: 'batch',
    unit: 'requests',
    quota: 14,
  })
  assert.deepEqual(parseDraft('模型能力：承诺识别，用途：仅交互使用'), {
    feature: 'claim',
    purpose: 'interactive',
  })
})

test('人工 JSON 和模型建议都只接受扁平、完整或部分白名单配置', () => {
  const plan = {
    name: '质检模型 A',
    model: 'qwen-2',
    revision: '1',
    feature: 'vision',
    purpose: 'interactive',
    unit: 'cents',
    quota: 1_000_000_000,
    context: 1_000_000,
    max_cents_per_call: 1_000_000,
  }
  for (const parse of [parseDraft, parseProposal]) {
    assert.deepEqual(parse(JSON.stringify(plan)), plan)
    assert.deepEqual(parse(' {"context":128} '), { context: 128 })
    assert.deepEqual(parse('{"unit":"requests","max_cents_per_call":0}'), {
      unit: 'requests',
      max_cents_per_call: 0,
    })
    assert.deepEqual(parse('{"model":"vision-v2"}'), { model: 'vision-v2' })
    for (const feature of ['claim', 'generate', 'transcribe', 'vision', 'configure']) {
      assert.deepEqual(parse(JSON.stringify({ feature })), { feature })
    }
  }
})

test('歧义、否定、冲突与不可转换的数字都不得部分回填', () => {
  for (const text of [
    '',
    '  ',
    '大语言模型',
    '不要语音转写',
    '语音转写或多模态',
    '语音转写，候选生成',
    '模型 a，模型 b',
    '模型 foo，其他设置按默认',
    '按请求 500 Token',
    '额度 20 次，计量单位 Token',
    '额度 12 或 800 次',
    '额度 500，额度 300',
    '额度 -2 次',
    '额度 3.4 万 Token',
    '额度 0 次',
    '额度 1e3 次',
    '额度 1,000 次',
    '上下文 100',
    '上下文 8000 次',
    '单次费用上限 10 元',
    '按请求 10 次，单次费用上限 5 分',
    '语音转写，直接提交',
    '模型 x，启用并发布',
  ])
    assert.throws(() => parseDraft(text), Error)
})

test('不允许注入表单范围外字段、重复键、敏感值或类型转换', () => {
  for (const parse of [parseDraft, parseProposal]) {
    for (const text of [
      '{}',
      '[]',
      null,
      {},
      'null',
      '"vision"',
      '{"feature":"vision","quota":"700"}',
      '{"model":"a","model":"b"}',
      '{"model":"a","\\u006dodel":"b"}',
      '{"__proto__":{"feature":"claim"}}',
      '{"constructor":"x"}',
      '{"purpose":"auto"}',
      '{"unit":"yuan"}',
      '{"feature":["claim"]}',
      '{"revision":1}',
      '{"quota":0}',
      '{"quota":-1}',
      '{"quota":1.5}',
      '{"quota":1000000001}',
      '{"quota":true}',
      '{"context":127}',
      '{"context":1000001}',
      '{"max_cents_per_call":1000001}',
      '{"max_cents_per_call":-1}',
      '{"unit":"cents","max_cents_per_call":0}',
      '{"name":" "}',
      '{"name":"a\\nb"}',
      '{"model":"a b"}',
      '{"model":"https://invalid.test"}',
      '{"revision":"sk-unsafe-test"}',
      '{"name":"FDG_CRED_JC_MODEL"}',
      '{"name":"Bearer synthetic"}',
      '{"name":"\\u0068ttps://invalid.test"}',
      '{"name":"http://127.0.0.1:9999"}',
      JSON.stringify({ model: 'a'.repeat(91) }),
      JSON.stringify({ name: 'a'.repeat(71) }),
      JSON.stringify({ revision: 'a'.repeat(65) }),
    ])
      assert.throws(() => parse(text), Error)
    for (const key of [
      'adapter',
      'endpoint',
      'credential_ref',
      'api_key',
      'terms_confirmed',
      'published',
      'tenant',
      'active',
      'capabilities',
      'remark',
    ]) {
      assert.throws(() => parse(JSON.stringify({ quota: 500, [key]: 'synthetic' })), Error)
    }
  }
})

test('不回显输入或随服务地址与凭证一并接收配置，模型回复只收 JSON', () => {
  for (const text of [
    '名称 合成密钥 abc',
    '模型 sk-unsafe-test',
    '资源名称 Bearer example',
    '名称 https://example.invalid',
    '名称 FDG_CRED_JC_MODEL',
  ]) {
    assert.throws(
      () => parseDraft(text),
      (err) => err instanceof Error && !err.message.includes('example') && !err.message.includes('unsafe'),
    )
  }
  for (const text of [
    '模型 vision-v2',
    '这里是建议 {"quota":500}',
    '{"quota":500} 已完成',
    '~~~json\n{"quota":1}\n~~~',
  ]) {
    assert.throws(() => parseProposal(text), Error)
  }
})

test('数字原文不得在解析时静默舍入，标识中允许版本小数点', () => {
  for (const parse of [parseDraft, parseProposal]) {
    for (const text of ['{"quota":1.0000000000000001}', '{"quota":1e3}', '{"max_cents_per_call":-0}']) {
      assert.throws(() => parse(text), Error)
    }
    assert.deepEqual(parse('{"revision":"v2.3","model":"repo/qwen:1.5b","quota":500}'), {
      revision: 'v2.3',
      model: 'repo/qwen:1.5b',
      quota: 500,
    })
  }
})

test('部分更新保留计量规则，不从展示名或模型名推定能力', () => {
  assert.deepEqual(parseDraft('资源名称：多模态模型，模型标识：whisper-1'), {
    name: '多模态模型',
    model: 'whisper-1',
  })
  assert.deepEqual(parseDraft('请帮我新增一个语音转写模型，模型标识改为 whisper-1，按请求计费 600 次'), {
    feature: 'transcribe',
    model: 'whisper-1',
    unit: 'requests',
    quota: 600,
  })
  assert.deepEqual(parseDraft('请把额度调整到 5万 Token；用途 仅交互'), {
    unit: 'tokens',
    quota: 50000,
    purpose: 'interactive',
  })
  assert.deepEqual(parseDraft('多模态模型，Token Plan 5 万，模型 vision-v2'), {
    feature: 'vision',
    unit: 'tokens',
    quota: 50000,
    model: 'vision-v2',
  })
  for (const text of [
    '名称 ＦＤＧ_CRED_JC_MODEL',
    '模型 api.example.invalid/v1/chat/completions',
    '名称 访问令牌 abc',
    '名称 API KEY abc',
  ]) {
    assert.throws(() => parseDraft(text), Error)
  }
})
