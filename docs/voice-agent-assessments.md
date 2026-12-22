# 语音与 Agent 评测

在语音项目内打开当前合同版本的「TTS 与 Agent 评测」页（`#voice/<project>/<version>/assessments`），可导入 TTS 音频或 Agent 的运行证据，提交人工标注，再按场景、模型、模型版本和语种查看统计。工作台与接口使用当前工作区的 FDE 登录身份。样本、音频和标注均绑定租户、项目及合同版本。

## 导入、标注和复核

1. 选择 **TTS**、**智能客服**、**智能质检**或**智能陪练**，点击「导入样本」。为每条样本填写模型、版本和语种。上线回归时用一致的输入和抽样口径分别导入基线与候选样本。
2. 录音可使用有权处理的 16 位 PCM WAV，支持 8–48 kHz、单声道或双声道，时长最多 5 分钟且文件最多 8 MiB。上传后从 WAV 计算时长。对话和工具证据使用受支持的结构化字段，只有明确观察到的否、空列表或空转写才应显式填写。
3. 从「评测样本」进入「打开标注」，播放音频或查看对话，按维度填 1–5 分。音频问题可以标记毫秒范围，对话问题可以引用从 1 开始的轮次。可留空无法判断的维度。每位 FDE 的标注单独保留修订，统计使用该评审人的最新一版。
4. 对照报告中的可判数、缺证数、算子错误数和切片分母，可通过「导出报告」下载 JSON。模型组实际使用的输入、语种、版本或参考转写有差异时，先核对样本构成再解释分数差异。

## 指标口径

| 场景 | 人工标注 | 自动评测使用的证据 |
|---|---|---|
| TTS | 自然度、拟人度、可懂度、发音、韵律、风格契合度等，支持标注误读、漏读、异常停顿和音频伪影 | CER/WER 使用参考文本与提供的音频转写。首段音频延迟使用采集值，实时率使用合成耗时除以音频时长 |
| 智能客服 | 回答依据、服务表现和策略执行，可引用对话轮次 | 业务解决使用提供的业务回执，转人工和工具调用按期望与实际观测核对 |
| 智能质检 | 发现的质量问题及证据轮次，可人工复核质检结论 | 用参考规则记录与实际检出项累计 TP、FP、FN，计算精确率、召回率和 F1 |
| 智能陪练 | 场景一致性、反馈质量和改进建议是否可执行 | 用必评目标清单与陪练报告实际覆盖的目标计算覆盖率 |

- 自然度关注节奏、停顿和表达流畅程度。拟人度关注表达变化和语气是否像人在当前语境下说话。工作台使用 1–5 分听评量表。将自然度均分用于正式 MOS 项目时，还需固定听评材料、听众筛选、环境与实验流程。参考 [ITU-T P.85](https://www.itu.int/rec/T-REC-P.85)、[P.800](https://www.itu.int/rec/T-REC-P.800) 和 [P.808](https://www.itu.int/rec/T-REC-P.808)。
- CER/WER 以总编辑数除以总参考字符数或词数。插入项可使错误率超过 100%。中文优先用 CER。如需中文 WER，按同一分词规则成对提供 `reference_words` 和 `transcript_words`。自动转写引入的错误也会影响该结果。参考 [NIST SCTK](https://github.com/usnistgov/SCTK)。
- 客服评测分别核对对话回复、工具执行和业务回执。导入的回执由接入方核实来源和时间。质检应使用同一规则集和完整的检出清单，微平均精确率、召回率和 F1 先汇总规则命中计数再计算。参考 [τ-bench](https://github.com/sierra-research/tau-bench)。

工作台根据导入的观察数据离线计算。采集合成音频、生成转写、执行候选 Agent 和查验外部业务状态由接入方完成。仅会话工作区按可见证据评测，业务回执和工具轨迹需要完整接入权限。缺失证据、无有效分母和算子异常保留各自的状态。人工维度报告评分均值和分布，每份有效评分计一次。标签汇总按命中标签的样本数计，同类问题在一条样本中标多处仍算一条。报告中的分组统计按当前样本和当前标注计算，交付时可保存报告和对应样本批次。

## API

前缀为 `/api/voice/projects/{project_id}/contracts/{version}/assessments`。`{version}` 为合同版本，样本体的 `version` 为模型版本。请求携带 FDG 登录会话和 `X-Tenant`，写入同时携带 `X-CSRF-Token`。

| 请求 | 用途 |
|---|---|
| `GET /catalog` | 获取场景、证据字段、标注维度、标签字典和算子目录 |
| `GET /samples?scenario=tts&offset=0&limit=25` | 浏览场景样本 |
| `POST /samples` | 导入样本。必填 `id`、`scenario`、`title`、`model`、`version` 和 `locale`。`evidence` 缺省为空。可选 `duration_ms`。上传音频时提交 `audio_b64` 和 `audio_authorized: true` |
| `GET /samples/{id}` | 查看样本、本人标注与单样本评测。可用 `?revision=1` 读取本人的历史标注，此时指标仍反映当前标注 |
| `GET /samples/{id}/audio` | 读取已授权的 WAV |
| `POST /samples/{id}/annotations` | 按 `previous` 提交本人新修订。首版的 `previous` 为 `0`，后续用最近一版 `revision`。提交评分、标签或备注中的至少一项 |
| `GET /report?scenario=tts` | 获取场景汇总及模型、版本、语种切片 |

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

## 注册评测算子

评测算子由受信任的 Python 代码在服务启动前注册，随后出现在样本明细和统计报告。算子函数读取样本与当前评审标注，返回可相加的分子和分母，便于从同一口径计算单条结果和分组结果。缺字段时返回 `None`。`factor=100` 可把比例转换为百分比。变更口径时使用新的 `@版本`，例如 `@2`，以便报告引用明确的算子定义。

以下插件利用当前 TTS 场景已经提供的首段音频延迟，统计延迟不超过 300 ms 的样本比例。把注册放入部署方加载的启动模块，再创建 FDG 应用。

```python
from fdg.assessment_ops import Measurement, Operator, register


def measure_first_audio_slo(sample, annotations):
    latency = sample["evidence"].get("first_audio_ms")
    return None if latency is None else Measurement(int(latency <= 300))


register(Operator(
    id="tts.first_audio_slo@1",
    scenario="tts",
    label="首段音频达标率",
    description="实测首段音频延迟不超过 300 ms 的样本比例。",
    unit="%",
    factor=100,
    measure=measure_first_audio_slo,
))
```

使用 UTMOS 等外部模型时，可通过 `register(..., evidence_fields={...})` 声明输入字段。各模型及版本使用各自的字段与算子 ID，例如 `utmos_v2` 和 `tts.utmos_v2@1`，以保留预测分数的来源。预测分数与人工自然度均分分别统计。新增字段支持 `text`、`number`、`boolean` 和 `text_list`，数值字段可设置 `minimum`、`maximum`。注册后导入表单和 API 复用该字段定义。[评测实现](../fdg/assessment_ops.py)
