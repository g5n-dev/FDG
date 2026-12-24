# 语音与 Agent 评测

在语音项目内打开当前合同版本的「TTS 与 Agent 评测」页（`#voice/<project>/<version>/assessments/<scenario>/<sample>`），可导入 TTS 音频或 Agent 的运行证据，提交人工标注，再按场景、模型、模型版本和语种查看统计。场景与样本进入链接，可直接分享和刷新。工作台与接口使用当前工作区的 FDE 登录身份。样本、音频和标注均绑定租户、项目及合同版本。

## 导入、标注和复核

1. 选择 **TTS**、**智能客服**、**智能质检**或**智能陪练**，点击「导入样本」。为每条样本填写模型、版本和语种；单条导入成功后，下一条会沿用这些取值。上线回归可用「批量导入」提交 JSON 数组：同批编号不可重复，任一条无效则整批不导入并逐条报错，相同操作号重试幂等复用。基线与候选样本用一致的 `input_key` 标记同一测试输入。
2. 录音可使用有权处理的 16 位 PCM WAV，支持 8–48 kHz、单声道或双声道，时长最多 5 分钟且文件最多 8 MiB。选择文件后立即在浏览器预检格式与时长，不合格当场提示；上传后服务端再次校验并从 WAV 计算时长。对话和工具证据使用受支持的结构化字段，只有明确观察到的否、空列表或空转写才应显式填写。
3. 从「评测样本」进入「打开标注」，页面滚动到标注工作区。有音频时显示波形回放：拖动定位、倍速、±5 秒，选中一个标签后可用「起点/终点 = 播放头」直接取当前播放位置，并对该片段循环试听。按维度填 1–5 分，对话问题可引用从 1 开始的轮次（下拉附原文预览）。可留空无法判断的维度。每位 FDE 的标注单独保留修订，统计使用该评审人的最新一版。保存后原地更新，不打断播放；遇到修订冲突时，核对差异后可选择「以最新版为基线保留我的草稿」，再提交新修订。
4. 样本列表支持按编号/名称搜索、按模型过滤和「只看我已标注」，每条显示本人标注修订。对照报告中的可判数、缺证数、算子错误数和切片分母，可通过「导出报告」下载 JSON。选择基线与候选两个模型组可并排对照：共同输入单列，独有输入分列，两侧展示各组全量结果。Δ 列按指标重新汇总同语种、两侧各有一条且都可判的共同输入，注明配对数与配对分数。没有可比输入和组级指标均显示“—”。模型组实际使用的输入、语种、版本或参考转写有差异时，先核对样本构成再解释分数差异。

- **标注音频片段。** 在「音频时间轴」单击定位，拖选一段波形或填写毫秒起止值。已上传音频时可点击「播放选区」复听，再用「为选区添加标签」将证据范围带入标注，最后点击「保存标注」。
- **标注对话证据。** 在「对话证据」点选轮次，点击「为第 N 轮添加标签」。选择识别到的打断事件会标出发起轮次和关联轮次，可以从该事件直接添加打断标签或打断意图。已保存的标签可通过「查看证据」回到对应位置。

## 连续标注

在「评测样本」选好场景、关键词和模型后，选每轮 5、10 或 20 条，点击「开始连续标注」。队列从本人的待标列表首条开始，队友已标过的样本仍可独立判断。目标会按剩余条数缩小。只想处理一条时，直接点「打开标注」。

| 操作 | 快捷键 |
|---|---|
| 给高亮维度打分并移动到下一项 | `1` 至 `5`，也可以点对应分值 |
| 跳过、回到上一维或前往下一维 | `0` 跳过并保留已有评分，`↑`、`↓` 移动。用下拉框的「未评分」清除原分值 |
| 有音频时播放、暂停、跳转或复听 | `空格` 播放或暂停，`←`、`→` 前后跳 2 秒，`R` 复听有效选区 |
| 保存后打开下一条待标样本 | `Ctrl+Enter` 或 `⌘+Enter`。只点「保存标注」可留在当前样本 |

进入队列会聚焦标注工作区。单键操作仅在工作区、评分区或时间轴本身有焦点时生效。输入说明、操作下拉框或拖动播放头时保留控件自身的按键行为。证据不足可留空，没音频时不要凭文本推断听评得分。

服务器确认首次保存后本轮进度才会增加。修订同一条、校验失败、网络错误或版本冲突均不增加进度。达成目标会点亮星章，有更多待标样本时可接着做。轮次数据只在当前页面保留，切换筛选、结束本轮或刷新后清零，已提交的标注和历史修订仍保留。轮次进度不参与模型评分、人员排名或外发报告。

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

## Agent 打断与打断意图

三个 Agent 场景均可导入毫秒级轮次。评测把谁先说话、为什么插话、系统是否妥善恢复分别记录。原有「合同与口径」中的抢话通话占比继续按原通话链路统计坐席在客户发言期间起声的情况。这一评测页以本场景导入的 Agent 样本作为独立统计范围。

| 评测项 | 证据与口径 |
|---|---|
| 坐席抢话、用户插话 | 在对方发言区间内起声时识别方向，各自以本方发言轮次为分母。同一时刻同时起声计入语音重叠 |
| 重叠时长、用户插话后停说 | 重叠时长按样本合计。停说时延从用户起声算至被插话的 Agent 发言结束，按插话事件统计均值 |
| 打断意图 | 在发起打断的轮次标记纠正、澄清、补充信息、切换话题、接过话轮、停止当前播报、要求转人工、简短应和等意图，可同时引用被打断的关联轮次 |
| 意图模型评测 | 轮次和意图均一致才算命中。金标准确率以金标条数为分母，F1 同时考虑漏报和误报。人工标注准确率用现有标注中结论一致的轮次与模型输出比较，争议轮次先留待复核 |
| 打断后恢复 | 关联后续会话，人工复核 Agent 是否让出话轮、处理用户的新要求并接续任务 |

只有时间覆盖完整时设置 `turn_timing_complete: true`，并为全部用户与 Agent 的发言提供同一时间基准下成对的 `start_ms`、`end_ms`，同一方的发言区间须各自独立。例如第 2 轮 Agent 在 200–1400 ms 发言，第 3 轮用户在 1000–1600 ms 纠正日期，则重叠为 1000–1400 ms，图上可定位用户插话及关联的 Agent 轮次。重叠时长和停说时延均为 400 ms。确认语义后可以标 `interruption_intent_correction`，设置 `turn: 3` 和 `related_turn: 2`。

自动意图评分使用 `reference_interruption_intents` 与 `predicted_interruption_intents`。上例的参考值可写为 `[{"turn":3,"intent":"correction"}]`，预测字段用同一结构，每侧的每个发言轮次最多一个意图。时间重叠用于定位发生条件。意图金标来自明确的参考标注，留空表示缺证，空列表表示已完整核对并确认该侧无事件。

每位评审每个发言轮次只能选一个主要打断意图，修改时更新该轮原标注。工具调用不能作为打断发起方。人工标注准确率以至少一人标注且所有已标意见一致的轮次为分母。分歧率只看至少两名不同评审都标注意图的轮次，其中意见不一致的轮次计入分子。两项都只用各评审的最新修订。

以下 `evidence` 可用于导入一条 `service` 样本。模型把纠正识别成了澄清，因此报告能同时显示 400 ms 的用户插话后停说时延和一次打断意图错判。

```json
{
  "turns": [
    {"role": "user", "text": "想改期。", "start_ms": 0, "end_ms": 160},
    {"role": "assistant", "text": "周六可以办理。", "start_ms": 200, "end_ms": 1400},
    {"role": "user", "text": "我说的是周日。", "start_ms": 1000, "end_ms": 1600}
  ],
  "turn_timing_complete": true,
  "task_goal": "将预约改到周日",
  "expected_final_state": "BOOKED_SUNDAY",
  "observed_final_state": "BOOKED_SUNDAY",
  "outcome_reference": "receipt-demo-173",
  "task_elapsed_ms": 3200,
  "reference_interruption_intents": [{"turn": 3, "intent": "correction"}],
  "predicted_interruption_intents": [{"turn": 3, "intent": "clarification"}]
}
```

## Agent 端到端任务

上例中，意图预测出错，最终改约却成功了。三个 Agent 场景均可按任务导入证据，每条样本代表一次执行。

- **端到端任务成功率**的分母是同时提供预期终态、回执终态和有效证据编号的样本数。两个状态代码严格相等计成功。接入方负责验证回执，FDG 不访问外部系统查单。`task_goal` 用于人工复核，缺回执的样本无法判定成功与否。
- **用户插话任务成功率**在上述分母中只取时间轴完整且发生过用户打断 Agent 的样本。同一任务发生多次插话仍只计一次。此项衡量最终结果，打断恢复的过程质量可另外听评。
- **端到端任务耗时**按实测的 `task_elapsed_ms` 汇总均值、P50 和 P95，从发出任务请求算到取得最终结果，包含工具等待。耗时可与回执独立提供。

## τ-Voice 端到端评测

完整接入工作区的 FDE 可在「TTS 与 Agent 评测」选择「τ-Voice 端到端」。先用 [Sierra τ2-bench](https://github.com/sierra-research/tau2-bench/tree/9daa383b5fe51615248e320759c86a9e100ba5fa) 运行任务，再在 FDG 填写评测名称，选择以下一种或两种输入，点击「计算并保存报告」。每个文件须为 JSON 对象，文件总量和封装后的请求各限 12 MiB。

| 输入 | 文件与约束 |
|---|---|
| 任务结果 | 最多 64 份 `results.json`，每个语种和领域组合一份，同批使用相同模型、基准版本和运行条件。提供 `info`、非空 `tasks`，以及 `simulation_index[].reward` 或 `simulations[].reward_info.reward`。重复试验标明 `trial`，默认从 0 开始 |
| 交互轨迹 | 最多 1000 份 `simulations/*.json`，每份有唯一 `id`。仅含非空 `ticks` 的通话参与交互统计。单独导入按每个 tick 0.2 秒计算。若搭配任务结果，限一份对应的 `results.json`，轨迹编号须在结果中，优先使用 `info.audio_native_config.tick_duration_seconds` |

**任务计分。** 计划试次为任务数乘 `info.num_trials`。奖励 1 计成功，0 计失败。`infrastructure_error`、`unexpected_error` 单列为异常，另列已有记录但无奖励的试次和缺失试次。三类均不参与观测成功率。先对每项任务的有效试次求平均，再按已评分任务等权、已评分语种与领域组合等权逐级汇总。若任一任务无有效评分，或存在未评分、缺失试次，总分 `score` 留空，可另看 `observed_score` 与覆盖数。每项任务有 n 次有效试验、s 次成功时，`pass^k` 为不放回抽取 k 次全部成功的概率 C(s,k) / C(n,k)。仅展示所有已评分任务都支持的 k。

**交互计分。** 按[上游交互指标](https://github.com/sierra-research/tau2-bench/blob/9daa383b5fe51615248e320759c86a9e100ba5fa/docs/interaction-metrics.md)跨通话汇总事件。响应率按可判定的用户轮次计算，让话率按符合条件的打断次数计算。两种平均时延分别只计实际响应和成功让话的事件，接口单位为秒，界面显示毫秒。抢话次数除以可响应轮次，界面折算为每 100 轮次数，同一轮可能多次。简短应和、口头语和非指向性发言分别按各自事件数计算正确处理率。无分母时返回 `null`。这里按基准的离散时间片和事件规则计分，和上文 Agent 样本按发言轮次统计的抢话率分开解读。

**最小示例。** 向下文 API 前缀下的 `POST /benchmarks/tau-voice` 提交以下请求体。用界面试算时，将 `results` 和 `trajectories` 数组内的对象分别保存为 `results.json` 和 `s1.json`，依次在「任务结果」和「交互轨迹」中选择它们。

```json
{
  "id": "tau-demo-01",
  "name": "零售任务试算",
  "results": [{
    "info": {
      "language": "en",
      "environment_info": {"domain_name": "retail"},
      "num_trials": 2,
      "audio_native_config": {"model": "demo"}
    },
    "tasks": [{"id": "a"}],
    "simulation_index": [
      {"id": "s1", "task_id": "a", "trial": 0, "reward": 1},
      {"id": "s2", "task_id": "a", "trial": 1, "reward": 0}
    ]
  }],
  "trajectories": [{
    "id": "s1",
    "ticks": [
      {"user_chunk": {"contains_speech": true}},
      {"user_chunk": {"contains_speech": false}},
      {"agent_chunk": {"contains_speech": true}},
      {"user_chunk": {"contains_speech": true}, "agent_chunk": {"contains_speech": true}},
      {"user_chunk": {"contains_speech": true}},
      {"user_chunk": {"contains_speech": false}}
    ]
  }]
}
```

此例两次执行的观测成功率为 50%，`pass^2` 为 0%。交互只统计提供了轨迹的 `s1`，平均响应和让话时延均为 200 ms。可核对报告中的时间片长度 `tick_duration_seconds`、上传轨迹数 `submitted_trajectories` 和有效通话数 `interaction.counts.n_simulations`。

**本地批量计分。** 对超过 12 MiB 的任务结果，可在项目 Python 环境执行 `python -m fdg.tau_voice PATH [PATH ...]`。每个路径指向一份 `results.json` 或其所在目录。旧版结果无试验索引时，请提供目录以便读取 `simulations/*.json`。例如以下命令把两个领域的任务汇总写入本地文件，交互部分 `interaction` 为 `null`，不会写入工作区的历史评测。

```sh
python -m fdg.tau_voice ./retail/results.json ./airline > task-summary.json
```

FDG 仅离线复算导入范围的结果，不运行候选模型、不重新裁决上游奖励，也不向官方榜单提交。比较批次前应核对任务清单、运行条件和覆盖数。

## 分层评测配置与批次对比

完整接入工作区的 FDE 可在当前合同下打开「评测配置与对比」。选定数据来源及指标后保存配置，再用该配置为不同数据集或模型版本保存批次。

| 层 | 可以回答的问题 | 指标示例 |
|---|---|---|
| 单项与轮次 | 哪个能力或轮次出现偏差 | TTS 词错率、人工标注打断意图准确率 |
| 整段对话 | 对话是否及时、顺畅地恢复 | 打断恢复质量、平均响应时延 |
| 端到端任务 | 实际完成了多少业务任务 | 业务回执成功率、τ-Voice 任务成功率 |

1. 在「评测配置」选择内部样本、已导入的 τ-Voice 报告、外部任务回执或第三方汇总。内部样本和外部任务回执每份配置对应一个场景。按层选指标，可设置「至少」或「至多」阈值。第三方汇总须填写可核对的「方法口径版本」。
2. 在「创建评测批次」填写数据集名称及版本、模型名称及版本。内部样本按每行 `任务 ID,样本 ID` 提交映射，也可从当前场景的样本列表选取。批次中每个任务 ID 和样本 ID 各自唯一，样本的模型名和版本须与批次一致。τ-Voice 选择当前合同下已保存的报告。第三方汇总填写结构化 JSON。
3. 选择基线和候选批次后查看对比表。同一指标只有版本化 ID、方法、层、单位、聚合方式和比例系数一致时才计算差值。外部方法口径版本也须一致。相同定义且两次都有有效值时可查看汇总差值，不同指标或口径保留两侧原值和各自的覆盖。

**配对口径。** 两个批次均未填写命名空间时，同名同版数据集可使用相同任务 ID 匹配。跨数据集配对时，在两个批次填相同的「共同任务命名空间」，再用相同任务 ID 表示同一任务。配对差值只使用两侧该指标均有有效观测的共同任务，分子和分母从这个交集重新汇总。差值以候选减基线计算，百分比指标以百分点显示。「查看配对任务」在工作区内展示共同任务及双方的指标值和分母。只含汇总的来源可比较同口径的汇总值，需结合各自样本构成解读。

**阈值与覆盖。** 「分母」是指标实际用于计分的数量，如参考词元数。「覆盖」是有效观测数与计划数。配置了阈值的指标按当前有效值判定达标或未达标，缺少有效值或来源标记为部分结果时，判定为缺证。比较阈值结果时一并核对覆盖与缺失数。

**保存和交付。** 配置保存适配器、指标定义和阈值。批次保存使用的配置、源数据指纹、内部标注修订及计算结果。后续改标会更新实时统计，已保存批次仍可按当时的结果回看。使用新编号保存新配置或批次。批次报告和对比表支持下载汇总，内容包含指标及统计数据，省略模型、数据集和批次标识、任务 ID、逐句内容、录音和个人标注。外发前核对小样本统计的分发范围。

### 配置与运行 API

以下路径均接在本手册 [API](#api) 的合同评测前缀后。只读和写入均校验工作区、项目和合同版本。每份配置最多 40 项指标，每次内部或外部回执批次最多 500 个样本，总请求上限 12 MiB。

| 请求 | 用途 |
|---|---|
| `GET /evaluations/catalog` | 查看适配器、支持的输入和各层指标定义 |
| `GET /evaluations/plans` · `POST /evaluations/plans` | 浏览和保存配置，可用 `GET /evaluations/plans/{id}` 读取已保存定义 |
| `GET /evaluations/runs` · `POST /evaluations/runs` | 浏览和保存批次，可用 `GET /evaluations/runs/{id}` 读取固定报告 |
| `GET /evaluations/compare?left={基线}&right={候选}` | 返回两侧指标、汇总差值及配对统计。配置与批次列表可按 `offset`、`limit` 分页 |
| `GET /evaluations/compare/cases?left={基线}&right={候选}&metric={指标ID}` | 查看共同任务的受保护明细，可按 `offset`、`limit` 分页 |

同一合同内，相同编号和内容的写入可重试。相同编号的内容冲突返回 409。

组级指标在场景报告中按整组样本计算。内部样本适配器只列出能在单条样本上计算的指标，便于核对每一对任务的输入和得分。

### 内部数据配对示例

先用 `POST /samples` 导入四条 `service` 样本，`model` 都用 `demo-agent`，`locale` 用 `zh-CN`，各自填写样本标题。为每条样本提供 `expected_final_state: "BOOKED"` 和有效的 `outcome_reference`，例如 `receipt-base-shared`。用下表填写样本 `id`、模型 `version` 和证据中的 `observed_final_state`。

| 样本 ID | 模型版本 | 实际终态 |
|---|---|---|
| `base-shared` | `v1` | `BOOKED` |
| `base-only` | `v1` | `PENDING` |
| `new-shared` | `v2` | `PENDING` |
| `new-only` | `v2` | `BOOKED` |

向 `POST /evaluations/plans` 提交下列配置。

```json
{"id":"booking-plan","name":"预约成功率","adapter":"inhouse@1","metric_ids":["service.task_success@1"],"thresholds":{"service.task_success@1":{"op":"gte","value":50}}}
```

将下列两个对象分别提交给 `POST /evaluations/runs`。

```json
{"id":"base","name":"基线","plan_id":"booking-plan","dataset":{"name":"售前改约","version":"1","case_namespace":"booking-v1"},"model":{"name":"demo-agent","version":"v1"},"input":{"scenario":"service","samples":[{"case_id":"shared","sample_id":"base-shared"},{"case_id":"base","sample_id":"base-only"}]}}
```

```json
{"id":"candidate","name":"候选","plan_id":"booking-plan","dataset":{"name":"售后改约","version":"2","case_namespace":"booking-v1"},"model":{"name":"demo-agent","version":"v2"},"input":{"scenario":"service","samples":[{"case_id":"shared","sample_id":"new-shared"},{"case_id":"new","sample_id":"new-only"}]}}
```

`GET /evaluations/compare?left=base&right=candidate` 会显示两个批次的成功率均为 50%。共同任务 `shared` 从 100% 降到 0%，配对差值为 −100 个百分点，共同任务数为 1。

### 外部数据示例

如果外部任务与内部任务使用同一条终态达标规则，可选 `task-receipt@1`，并复用内部的 `service.task_success@1` 指标。为上面的预约任务在新配置选择「智能客服」，然后向新批次提供以下输入。模型执行方负责验证回执来源和终态代码。把批次的数据集 `case_namespace` 设为 `booking-v1`，即可用同一任务 `shared` 与 `base` 做跨来源配对。

```json
{"scenario":"service","cases":[{"case_id":"shared","expected_final_state":"BOOKED","observed_final_state":"PENDING","outcome_reference":"receipt-partner-shared"}]}
```

保存 `tau-voice@1` 配置，将 `metric_ids` 设为 `["tau-voice.task_success@1"]`。以上文保存的 `tau-demo-01` 为基线时，运行请求使用 `"input":{"benchmark_id":"tau-demo-01"}`，另填批次、数据集和模型字段。观测任务成功率为 50%，有效试验为 2 次。指标按任务、语种与领域组合汇总，分母与试验覆盖数可以不同。

第三方汇总的最小配置与运行如下，分别提交给 `POST /evaluations/plans` 和 `POST /evaluations/runs`。

```json
{"id":"vendor-plan","name":"供应商裁决","adapter":"external@1","method_profile":"vendor.binary-v1","metric_ids":["external.task_success@1"]}
```

```json
{"id":"vendor-baseline","name":"供应商基线","plan_id":"vendor-plan","dataset":{"name":"预约外部评测","version":"1"},"model":{"name":"demo-agent","version":"v1"},"input":{"metrics":{"external.task_success@1":{"numerator":8,"denominator":10,"known":10,"total":12}}}}
```

该批次的成功率为 80%，覆盖 10/12。另两个可选汇总指标是 `external.wer@1` 和 `external.response_ms@1`。第三方服务负责任务执行与裁决，FDG 接收获准交付的结果。外部方法或裁决规范变化时更新 `method_profile`。

### 注册数据适配器

部署方可在启动前加载受信任的 Python 代码注册新的结果格式。以下适配器接收已判定通过数、已判定数和计划数，展示为端到端任务层指标。它只提供汇总，返回的任务级计分为空对象。

```python
from fdg.assessment_runs import Adapter, Metric, register_adapter

metric = Metric(
    id="delivery.success@1", label="交付成功率", layer="task", unit="%",
    method="delivery.binary-receipt@1", factor=100,
)


def measure_delivery(payload, metrics):
    keys = {"passed", "reviewed", "planned"}
    if set(payload) != keys or any(type(payload[key]) is not int for key in keys):
        raise ValueError("请填写成功、已判和计划数。")
    passed, reviewed, planned = (payload[key] for key in ("passed", "reviewed", "planned"))
    if not 0 <= passed <= reviewed <= planned:
        raise ValueError("请核对交付结果和覆盖数。")
    return {
        metric.id: {
            "numerator": passed, "denominator": reviewed,
            "known": reviewed, "total": planned,
        }
        for metric in metrics
    }, {}


register_adapter(Adapter(
    id="delivery@1", label="交付评测", description="读取交付服务的汇总。",
    kind="external", input_kind="json", metrics=lambda: [metric],
    measure=measure_delivery,
))
```

注册后可在界面选择该适配器并导入如 `{"passed":9,"reviewed":10,"planned":12}` 的对象。可配对的比例指标还可返回每个稳定任务 ID 的分子和分母。修改评测定义时使用新版本，已保存配置保留注册时的定义。[适配器和对比实现](../fdg/assessment_runs.py)

## 自动评测编排

在完整接入的语音项目打开「TTS 与 Agent 评测 → 评测配置与对比 → 自动评测编排」。一份配置依次执行**选数、计分、比较、保存报告**。每侧独立选择数据源及评测配置，可手动运行或启用固定间隔。定时任务由 FDG 服务执行，运行记录可在对应合同版本中回看。

### 配置与选数

- **项目内样本。** 选一份内部评测配置，再指定场景、数据集及版本、模型及版本。可加语言和近几小时条件。导入与模型无关的任务键时，在「归档到评测数据集」填写版本和任务标识。对同一任务与模型的多次观测，抽取最近一次。已存样本可参与独立选数，未编目样本须显式勾选，且不参与共同任务配对。
- **已保存的批次。** 按评测配置、数据集及版本、模型及版本选最新已保存批次，适用于外部任务回执、第三方汇总及 τ-Voice。外部评测先按对应适配器导入并保存批次。自动生成的批次仍可手动查看和比较。此来源只查询已保存的手动批次，避免把同一编排的产物回流为下一次输入。
- **仅取共同任务**要求两侧从相同场景取样。两侧使用同一个数据集版本，或显式填写相同的任务命名空间。抽取时先按任务键求交集，再应用每侧数量上限。**两侧独立抽取**按各侧范围计分，并在口径一致且有明确对齐任务时展示配对差值。同口径、分母与覆盖率等展示沿用批次对比。
- **预览与定时。** 「预览选数」显示可用数、入选数及共同任务数。每侧最多 500 条。定时最多每 15 分钟一次，暂停后仍可手动运行。服务停机跨过多个周期时补跑最近一个到期时点。定时创建者授权失效时暂停定时。每次用运行截止时点前的样本与标注计分，后续新数据留给以后的运行。样本或有效对侧不足时，运行标记「待补证」。

### API 与示例

以下接口接在合同评测前缀后。编排保存为固定配置，改变选数或计分规则时使用新编号。相同运行编号的重试返回原记录。

| 请求 | 用途 |
|---|---|
| `GET /evaluations/workflows` · `POST /evaluations/workflows` | 列出或保存编排 |
| `GET /evaluations/workflows/{id}/preview` | 按当前时点预览选数 |
| `POST /evaluations/workflows/{id}/toggle` | 用 `{"enabled":false}` 暂停或用 `{"enabled":true}` 启用定时 |
| `POST /evaluations/workflows/{id}/runs` | 用 `{"id":"manual-01"}` 提交一次运行 |
| `GET /evaluations/workflows/{id}/runs` · `GET /evaluations/workflows/{id}/runs/{run_id}` | 查看运行状态、分步结果、来源计数和对比报告 |

以下是 `POST /samples` 的完整样本示例。第二个模型可用另一条样本 ID 并保留同一个任务键。已有导入格式中的 `collection` 字段可选。

```json
{"id":"booking-left-01","scenario":"service","title":"合成预约任务","model":"demo-agent","version":"v1","locale":"zh-CN","collection":{"dataset":{"name":"售前改约","version":"1","case_namespace":"booking-v1"},"case_id":"booking-01"},"evidence":{"expected_final_state":"BOOKED","observed_final_state":"BOOKED","outcome_reference":"receipt-demo-01"}}
```

先保存内部评测配置 `booking-plan`，选 `service.task_success@1`。然后提交以下编排。候选模型的样本用 `v2` 和 `售后改约 · 2`，任务命名空间仍为 `booking-v1`。

```json
{
  "id":"booking-workflow", "name":"预约成功率定时回归", "policy":"common",
  "limit":100, "interval_minutes":60,
  "left":{
    "kind":"samples", "plan_id":"booking-plan", "scenario":"service",
    "dataset":{"name":"售前改约","version":"1","case_namespace":"booking-v1"},
    "model":{"name":"demo-agent","version":"v1"}, "locale":"zh-CN", "window_hours":168
  },
  "right":{
    "kind":"samples", "plan_id":"booking-plan", "scenario":"service",
    "dataset":{"name":"售后改约","version":"2","case_namespace":"booking-v1"},
    "model":{"name":"demo-agent","version":"v2"}, "locale":"zh-CN", "window_hours":168
  }
}
```

两侧独立抽取可把某侧设为 `{"kind":"latest_run","plan_id":"vendor-plan","dataset":{"name":"预约外部评测","version":"1"},"model":{"name":"demo-agent","version":"v1"}}`。设置 `interval_minutes` 后从一个完整周期之后开始定时，省略时只接受手动触发。每次对比中的两份批次及逐条明细可由有权的工作区成员查看，导出按钮下载聚合摘要。

## 报告交付

「导出报告」下载当前场景的详细 JSON，包含样本编号、生成时间、项目和合同版本、量表版本、来源与分母统计，以及模型、版本、语种切片。音频、逐句原文、工具参数和个人标注留在原工作区。发给工作区之外的读者前，按获准范围核对模型标识、合同标识和小样本切片。下载操作在当前浏览器生成文件，投递由获准的渠道完成。

「导出外发摘要」只保留场景、量表版本、总样本数、已标注数、指标与标签统计，省略项目、合同版本、模型标识与分组。小样本的统计值仍可能暴露个体情况，请先审查分发范围。

τ-Voice 导入前先去除凭据及无关敏感内容。服务端接收并解析上传文件，评测表仅保存批次元数据、内容指纹和计算汇总，不留原始轨迹。可从「历史评测」回看批次。「导出汇总 JSON」只下载报告内容，保留语种、领域与计数，文件名含批次编号。

常规回放任务可通过同租户限时看板或已配置渠道交付摘要。独立问卷邀请面向有指派的受邀账号。两者分别作用于回放任务和问卷活动，访问权限由各自的用途与范围决定。[回放报告与分享](../manual/10-replay.md#定时订阅与分享) · [问卷分发](../manual/02-reviews.md)

### 日期筛选与差异读法

- 样本库的「入库日期」和「今天」「近 7 天」「近 30 天」都按 UTC 计算。选择后点「应用日期」才刷新列表和待标队列，从第一页重新开始。按 Esc 或取消可放弃修改。统计分析、对比和导出保留原有范围。
- 场景与批次对比中，空心圆代表基线，实心菱形代表候选。每行刻度独立，向右表示数值增大。差值为候选减基线，百分率用百分点。「有变化」「持平」「不可比」只筛选页面上的指标行，导出仍含完整结果。
- 场景对比只画双方均可判的一对一输入。批次有配对时只画共同任务，两侧汇总列仍是全量。未配对的同口径批次只显示汇总升降。口径不兼容、缺失和不可配对均不补零。
- [指标方向](../frontend/lib/metric-direction.ts)按版本化标识配置，批次还核对方法和阈值方向。未知方向、评测器版本或参考音色无法核对的预测分只显示升降。改善或回落仅描述单项观测，不表示整体优劣、统计显著性或达到验收条件。
- 复测按合同核对指标和证据门槛。修订冲突按评分项及标签顺序逐行对照，备注只提示有无差异。


## API

前缀为 `/api/voice/projects/{project_id}/contracts/{version}/assessments`。`{version}` 为合同版本，样本体的 `version` 为模型版本。请求携带 FDG 登录会话和 `X-Tenant`，写入同时携带 `X-CSRF-Token`。

| 请求 | 用途 |
|---|---|
| `GET /catalog` | 获取场景、证据字段、标注维度、标签字典和算子目录（含 `scope`：sample/cohort） |
| `GET /samples?scenario=tts&offset=0&limit=25` | 浏览场景样本。可选 `q`（编号/名称子串，通配符已转义）、`model`（精确）、`mine=true`（本人已标注）或 `pending=true`（本人待标注）。两种状态互斥。可叠加 `created_from` 和 `created_to`（UTC 入库日，`YYYY-MM-DD`，包含首尾整日，可仅传一端）。无效日期或逆序返回 422。先筛选再分页，每条返回 `my_revision` |
| `POST /samples` | 导入样本。必填 `id`、`scenario`、`title`、`model`、`version` 和 `locale`。`evidence` 缺省为空。可选 `duration_ms`。上传音频时提交 `audio_b64` 和 `audio_authorized: true`；或改用 `source_call_id` 复用一通已授权的通话录音（二者互斥，同样须 `audio_authorized: true`） |
| `POST /samples/batch` | 批量导入。`operation` 为幂等键，`samples` 为 1–200 条样本数组，同批编号唯一，每批最多一条音频，上传与复用通话录音合并计数。先全量校验，任一条无效返回 422 并附逐条 `errors`（index/id/detail），整批不落库；相同操作号与内容重试复用原回执 |
| `GET /samples/{id}` | 查看样本、`interruptions` 片段、本人标注与单样本评测。完整时间轴上未发生重叠时，`interruptions` 为空数组，缺少完整时间轴时为 `null`。可用 `?revision=1` 读取本人的历史标注，此时指标仍反映当前标注 |
| `GET /samples/{id}/audio` | 读取已授权的 WAV |
| `POST /samples/{id}/annotations` | 按 `previous` 提交本人新修订。首版的 `previous` 为 `0`，后续用最近一版 `revision`。提交评分、标签或备注中的至少一项 |
| `GET /report?scenario=tts` | 获取稳定的场景汇总、组级指标及模型、版本、语种切片。仅在请求带有 `include_manifest=true` 时返回样本编号、量表版本清单与生成时间 |
| `GET /compare?scenario=tts&left_model=A&left_version=v1&right_model=B&right_version=v2` | 基线与候选并排对照。可选 `locale` 限定语种。按 `input_key`（缺省样本编号）配对共同输入，`overlap` 单列共同、仅基线、仅候选。两侧的全量结果保留在 `left` 和 `right` 中。`paired` 按指标提供配对后的 `left`、`right` 和 `count`，无有效配对时省略该指标 |
| `POST /benchmarks/tau-voice` | 完整接入下保存评测批次。必填 `id` 和 `name`，`results` 与 `trajectories` 至少提供一项。相同编号和内容重试返回原报告，内容冲突返回 409 |
| `GET /benchmarks/tau-voice` | 列出当前合同版本的 τ-Voice 评测批次 |
| `GET /benchmarks/tau-voice/{run_id}` | 读取批次汇总。未导入的部分在 `report.task` 或 `report.interaction` 中为 `null` |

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
