# 语音与 Agent 评测

在语音项目内打开当前合同版本的「TTS 与 Agent 评测」页（`#voice/<project>/<version>/assessments/<scenario>/<sample>`），可导入 TTS 音频或 Agent 的运行证据，提交人工标注，再按场景、模型、模型版本和语种查看统计。场景与样本进入链接，可直接分享和刷新。工作台与接口使用当前工作区的 FDE 登录身份。样本、音频和标注均绑定租户、项目及合同版本。

## 导入、标注和复核

1. 选择 **TTS**、**智能客服**、**智能质检**或**智能陪练**，点击「导入样本」。为每条样本填写模型、版本和语种；单条导入成功后，下一条会沿用这些取值。上线回归可用「批量导入」提交 JSON 数组：同批编号不可重复，任一条无效则整批不导入并逐条报错，相同操作号重试幂等复用。基线与候选样本用一致的 `input_key` 标记同一测试输入。
2. 录音可使用有权处理的 16 位 PCM WAV，支持 8–48 kHz、单声道或双声道，时长最多 5 分钟且文件最多 8 MiB。选择文件后立即在浏览器预检格式与时长，不合格当场提示；上传后服务端再次校验并从 WAV 计算时长。对话和工具证据使用受支持的结构化字段，只有明确观察到的否、空列表或空转写才应显式填写。
3. 从「评测样本」进入「打开标注」，页面滚动到标注工作区。有音频时显示波形回放：拖动定位、倍速、±5 秒，选中一个标签后可用「起点/终点 = 播放头」直接取当前播放位置，并对该片段循环试听。按维度填 1–5 分，对话问题可引用从 1 开始的轮次（下拉附原文预览）。可留空无法判断的维度。每位 FDE 的标注单独保留修订，统计使用该评审人的最新一版。保存后原地更新，不打断播放；遇到修订冲突时「读取最新标注」会保留当前草稿。
4. 样本列表支持按编号/名称搜索、按模型过滤和「只看我已标注」，每条显示本人标注修订。对照报告中的可判数、缺证数、算子错误数和切片分母，可通过「导出报告」下载 JSON。选择基线与候选两个模型组可并排对照：共同输入单列，独有输入分列，两侧展示各组全量结果。Δ 列按指标重新汇总同语种、两侧各有一条且都可判的共同输入，注明配对数与配对分数。没有可比输入和组级指标均显示“—”。模型组实际使用的输入、语种、版本或参考转写有差异时，先核对样本构成再解释分数差异。

## 指标口径

| 场景 | 人工标注 | 自动评测使用的证据 |
|---|---|---|
| TTS | 自然度、拟人度、可懂度、发音、韵律、风格契合度、情感表现力、音色相似度，支持标注误读、漏读、异常停顿、音频伪影、情感平淡、语速异常、底噪、削波、音色漂移 | CER/WER 使用参考文本与提供的音频转写；拼音字错率暴露多音字错读。首段音频延迟使用采集值并内置 300 ms 达标率，实时率使用合成耗时除以音频时长。削波、静音比、停顿比、语速、响度（LUFS）、信噪比由导入侧信号处理统计后作为证据导入。UTMOSv2、DNSMOS P.835（SIG/BAK/OVRL）、WavLM 说话人相似度等模型分离线预测后导入，须随样本记录模型版本 |
| 智能客服 | 回答依据、服务表现和策略执行，可引用对话轮次 | 业务解决使用提供的业务回执，转人工按期望与实际观测核对；工具调用拆分为名称召回、参数正确率、顺序正确率与免调用幻觉检出；意图微平均 P/R/F1 与序列匹配、槽位 F1 与联合目标准确率核对多轮状态；自助服务率与可验证自助解决率成对报告；同一任务多次独立运行按 pass^4 统计可靠性 |
| 智能质检 | 发现的质量问题及证据轮次，可人工复核质检结论 | 用参考规则记录与实际检出项累计 TP、FP、FN，计算微平均精确率、召回率和 F1，另按规则宏平均暴露长尾规则失效；严重违规漏检单列；机器结论与人工复核按一致率、不合格放行率、合格误拦率核对 |
| 智能陪练 | 场景一致性、反馈质量和改进建议是否可执行 | 用必评目标清单与陪练报告实际覆盖的目标计算覆盖率；关键必达目标漏做即不通过；反馈引用原话按转写精确核验；难度校准一致率核对脚本与实际；同一学员同一场景多次训练按首末量表得分差统计进步 |

- 自然度关注节奏、停顿和表达流畅程度。拟人度关注表达变化和语气是否像人在当前语境下说话。工作台使用 1–5 分听评量表。将自然度均分用于正式 MOS 项目时，还需固定听评材料、听众筛选、环境与实验流程。参考 [ITU-T P.85](https://www.itu.int/rec/T-REC-P.85)、[P.800](https://www.itu.int/rec/T-REC-P.800) 和 [P.808](https://www.itu.int/rec/T-REC-P.808)。
- CER/WER 以总编辑数除以总参考字符数或词数。插入项可使错误率超过 100%。中文优先用 CER。如需中文 WER，按同一分词规则成对提供 `reference_words` 和 `transcript_words`。自动转写引入的错误也会影响该结果。参考 [NIST SCTK](https://github.com/usnistgov/SCTK)。多音字错读在汉字 CER 中不可见，成对提供 `reference_pinyin` 与 `transcript_pinyin`（同一口播正字化与消歧口径）后按拼音音节编辑率统计。
- 客服评测分别核对对话回复、工具执行和业务回执。导入的回执由接入方核实来源和时间。未转人工不等于已解决：自助服务率与可验证自助解决率的差值即未解决的自助会话规模。工具全序列精确匹配过严时，用名称召回、参数正确率、顺序正确率定位偏差。pass^4 要求同一 `task_id` 至少 4 次独立运行且前 4 次均有回执结论。参考 [τ-bench](https://github.com/sierra-research/tau-bench) 与 [BFCL](https://gorilla.cs.berkeley.edu/leaderboard.html)。
- 质检应使用同一规则集和完整的检出清单。微平均先汇总规则命中计数再计算，会被高频规则主导；宏平均先按规则求比率再平均，暴露长尾规则失效，两者联看。
- 听评一致性按二次加权 Cohen κ 计算：同一样本至少两位评审人时，每个评审人对每份样本计一次，相邻分歧的惩罚小于远距分歧。全部评审只给出同一类别时机会一致率不可估，结果保持「零分母」而非宣称完全一致。
- 延迟与实时率报告 P50/P95/P99（最近秩法）。分位数样本不足 20 时 P95/P99 接近最大值，报告标注小样本警示；跨报告合并分位数须合并原始值，禁止对分位数取平均。参考 [Google SRE Book](https://sre.google/sre-book/monitoring-distributed-systems/)。

**音频来源与盲评隔离**。评测样本独立于通话导入，不进入独立验收分区。上传的音频只受租户、合同版本与 FDE 本人授权约束；通过 `source_call_id` 复用通话录音的样本则继承该通话的可见性：通话所属样本族日后进入留出隔离（holdout）时，这份评测音频随之失效，每次读取都会重新校验通话授权。禁止把验收集或留出样本的录音另行上传为评测样本。

工作台根据导入的观察数据离线计算。采集合成音频、生成转写、执行候选 Agent 和查验外部业务状态由接入方完成；削波、静音、响度、信噪比等信号统计与 UTMOS/DNSMOS/说话人相似度等模型分同样在导入侧离线算好再作为证据字段提交，算子不在评测时现算，保证离线可复算。仅会话工作区按可见证据评测，业务回执和工具轨迹需要完整接入权限。缺失证据、无有效分母和算子异常保留各自的状态。人工维度报告评分均值和分布，每份有效评分计一次。标签汇总按命中标签的样本数计，同类问题在一条样本中标多处仍算一条。组级算子（κ、宏平均、pass^4、训练进步）按组给出一次结果，逐样本覆盖率为空。pass^4 和训练进步按模型、版本、语种分组。前者要求第 1 至 4 次运行各有唯一的回执结论，后续运行不能补缺。后者排除训练轮次重复的学员与场景组合。组级指标在报告内计算，不出现在单样本明细。报告中的分组统计按当前样本和当前标注计算，交付时可保存报告和对应样本批次。

## API

前缀为 `/api/voice/projects/{project_id}/contracts/{version}/assessments`。`{version}` 为合同版本，样本体的 `version` 为模型版本。请求携带 FDG 登录会话和 `X-Tenant`，写入同时携带 `X-CSRF-Token`。

| 请求 | 用途 |
|---|---|
| `GET /catalog` | 获取场景、证据字段、标注维度、标签字典和算子目录（含 `scope`：sample/cohort） |
| `GET /samples?scenario=tts&offset=0&limit=25` | 浏览场景样本。可选 `q`（编号/名称子串，通配符已转义）、`model`（精确）、`mine=true`（只看本人已标注）。每条返回 `my_revision` |
| `POST /samples` | 导入样本。必填 `id`、`scenario`、`title`、`model`、`version` 和 `locale`。`evidence` 缺省为空。可选 `duration_ms`。上传音频时提交 `audio_b64` 和 `audio_authorized: true`；或改用 `source_call_id` 复用一通已授权的通话录音（二者互斥，同样须 `audio_authorized: true`） |
| `POST /samples/batch` | 批量导入。`operation` 为幂等键，`samples` 为 1–200 条样本数组，同批编号唯一，每批最多一条音频，上传与复用通话录音合并计数。先全量校验，任一条无效返回 422 并附逐条 `errors`（index/id/detail），整批不落库；相同操作号与内容重试复用原回执 |
| `GET /samples/{id}` | 查看样本、本人标注与单样本评测。可用 `?revision=1` 读取本人的历史标注，此时指标仍反映当前标注 |
| `GET /samples/{id}/audio` | 读取已授权的 WAV |
| `POST /samples/{id}/annotations` | 按 `previous` 提交本人新修订。首版的 `previous` 为 `0`，后续用最近一版 `revision`。提交评分、标签或备注中的至少一项 |
| `GET /report?scenario=tts` | 获取稳定的场景汇总、组级指标及模型、版本、语种切片。仅在请求带有 `include_manifest=true` 时返回样本编号、量表版本清单与生成时间 |
| `GET /compare?scenario=tts&left_model=A&left_version=v1&right_model=B&right_version=v2` | 基线与候选并排对照。可选 `locale` 限定语种。按 `input_key`（缺省样本编号）配对共同输入，`overlap` 单列共同、仅基线、仅候选。两侧的全量结果保留在 `left` 和 `right` 中。`paired` 按指标提供配对后的 `left`、`right` 和 `count`，无有效配对时省略该指标 |

最小 TTS 样本可先接入文本和耗时。听评时可增加授权的 WAV。

```json
{
  "id": "tts-demo-001",
  "scenario": "tts",
  "title": "物流通知样本",
  "model": "demo-tts",
  "version": "2026-01",
  "locale": "zh-CN",
  "duration_ms": 1200,
  "evidence": {
    "reference_text": "包裹已到站。",
    "transcript": "包裹已到站。",
    "first_audio_ms": 250,
    "synthesis_ms": 600
  }
}
```

此例的 CER 为 0%，首段音频延迟为 250 ms，实时率为 0.5。参考文本与转写中的中文标点不计入 CER。

对另一条已听评的样本，可以提交以下标注。`start_ms` 和 `end_ms` 使用左闭右开的时间范围，均以该样本音频开头为时间零点。

```json
{
  "previous": 0,
  "ratings": {"naturalness": 4, "human_likeness": 3},
  "tags": [
    {"key": "pause", "start_ms": 200, "end_ms": 400, "note": "句中停顿切断了语义。"}
  ]
}
```

Agent 样本同样通过 `POST /samples` 导入。下表给出三种场景的 `evidence` 片段。需要引用原文时附上 `turns`，例如 `[{"role":"user","text":"我想改约。"},{"role":"assistant","text":"请问您希望改到哪天？"}]`，标注标签可使用 `turn: 2` 引用第二条消息。

| `scenario` | `evidence` 片段 | 对应算子 |
|---|---|---|
| `service` | `{"expected_escalation":true,"escalated":true}` | 转人工决策正确。使用 `expected_tool_calls` 和 `tool_calls` 进一步核对实际工具名、参数和顺序 |
| `qa` | `{"expected_violations":["identity-check","notice"],"detected_violations":["notice"],"critical_violations":["identity-check"]}` | 精确率 100%，召回率 50%，F1 为 66.67%，严重违规漏检率 100% |
| `coaching` | `{"expected_objectives":["clarify-intent","confirm-next-step"],"covered_objectives":["clarify-intent"]}` | 量表目标覆盖率 50%，还可用人工量表复核反馈与对话的对应关系 |

更多成对证据示例：

| 场景 | `evidence` 片段 | 说明 |
|---|---|---|
| `tts` | `{"reference_pinyin":["yin2","hang2"],"transcript_pinyin":["yin2","xing2"]}` | 汉字相同但读音不同，拼音字错率 50%，汉字 CER 为 0 |
| `tts` | `{"clipped_samples":4,"total_samples":1000,"silence_ms":300,"loudness_lufs":-20,"snr_db":32}` | 信号统计由导入侧离线计算；削波率 0.4%，静音比按时长计 |
| `tts` | `{"utmos_v2":4.2,"utmos_model":"utmosv2-2024","secs_wavlm":0.82,"speaker_ref_id":"ref-01","secs_model":"wavlm-large-sv"}` | 模型分须带版本；SECS 须带参考音色标识 |
| `service` | `{"expected_intents":["reschedule"],"detected_intents":["reschedule"],"expected_slots":["日期=周日"],"extracted_slots":["日期=周日"]}` | 意图与槽位按集合核对，联合目标准确率要求全部槽位正确 |
| `service` | `{"task_id":"t1","trial_index":1,"receipt_id":"R-1","resolved":true}` | 同任务导入至少 4 次独立运行后统计 pass^4 |
| `qa` | `{"gold_pass":false,"machine_pass":true}` | 人工复核不合格而机器放行，计入不合格放行率 |
| `coaching` | `{"trainee_id":"u1","scenario_id":"s1","attempt_index":1,"rubric_score":60}` | 同学员同场景至少两次训练后统计进步均分 |

## 注册评测算子

评测算子由受信任的 Python 代码在服务启动前注册，随后出现在样本明细和统计报告。算子函数读取样本与当前评审标注，返回可相加的分子和分母，便于从同一口径计算单条结果和分组结果。缺字段时返回 `None`。`factor=100` 可把比例转换为百分比。变更口径时使用新的 `@版本`，例如 `@2`，以便报告引用明确的算子定义。

内置算子已覆盖首段音频达标率（`tts.first_audio_slo@1`，阈值 300 ms）。以下插件演示同一机制：把注册放入部署方加载的启动模块，再创建 FDG 应用。注意内置 ID 已占用，自定义算子请使用新的名字或版本。

```python
from fdg.assessment_ops import Measurement, Operator, register


def measure_first_audio_slo(sample, annotations):
    latency = sample["evidence"].get("first_audio_ms")
    return None if latency is None else Measurement(int(latency <= 200))


register(Operator(
    id="tts.first_audio_slo_strict@1",
    scenario="tts",
    label="首段音频达标率（200 ms）",
    description="实测首段音频延迟不超过 200 ms 的样本比例。",
    unit="%",
    factor=100,
    measure=measure_first_audio_slo,
))
```

**组级算子**：需要跨样本统计的指标（一致性 κ、按规则宏平均、pass^k、训练进步）声明 `scope="cohort"` 并提供 `aggregate(rows)`，读取整个模型组的全部样本与标注，返回同样的 `Measurement`。组级算子不出现在单样本明细，只在报告与切片中计算：

```python
def aggregate_pass(rows):
    # rows: [{"sample": ..., "annotations": [...], "metrics": {...}}, ...]
    ...
    return Measurement(passed_tasks, qualified_tasks)


register(Operator(
    id="service.pass_k_custom@1",
    scenario="service",
    label="任务可靠性（自定义 k）",
    description="同一任务前 k 次独立运行全部确认解决的任务占比。",
    unit="%",
    factor=100,
    measure=None,
    scope="cohort",
    aggregate=aggregate_pass,
))
```

使用 UTMOS 等外部模型时，可通过 `register(..., evidence_fields={...})` 声明输入字段。各模型及版本使用各自的字段与算子 ID，例如 `nisqa_nat` 和 `tts.nisqa_tts@1`，以保留预测分数的来源（UTMOSv2、DNSMOS、WavLM 相似度已内置）。预测分数与人工自然度均分分别统计。新增字段支持 `text`、`number`、`boolean` 和 `text_list`，数值字段可设置 `minimum`、`maximum`。注册后导入表单和 API 复用该字段定义。信号处理与外部模型打分坚持在导入侧离线算好再作为证据字段提交，不在算子内现算。[评测实现](../fdg/assessment_ops.py)
