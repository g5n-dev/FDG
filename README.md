<p align="center">
  <img src="docs/media/cover.svg" width="100%" alt="FDG · AI 评测与交付。合同、任务与验收凭据逐层关联。" />
</p>

<p align="center">
  <a href="#在本机运行"><strong>快速开始</strong></a> ·
  <a href="docs/delivery-dsl.md">交付 DSL</a> ·
  <a href="#工作台实录">实录</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="README.en.md">English</a>
</p>

# FDG · AI 评测与交付

FDG 是给[驻场工程师（FDE）](docs/principles.md)用的 AI 评测工作台。把客户的验收条款写进一份 JSON，拆成有依赖和权重的任务。每项任务用模块定义页面，执行人可以直接跑评测、查退化、提交凭据，验收人独立复核。

**“往后推一天，还是这个点。”** 客服最后答对了周日九点，能算改期成功吗？要查它哪一轮听错、哪一版修好，还要看预约系统有没有真的改期。下面用一份[可导入的合成合同](examples/delivery.json)走完这个过程。

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/delivery-flow-mobile.svg" />
    <img src="docs/media/delivery-flow.svg" width="100%" alt="预约改期合同要求成功率至少 80%、可判至少 10 笔、覆盖率至少 90%。六项任务依次占 10%、15%、15%、20%、25%、15%。T3 由操作指引、验收条款、金标评测、核对清单、交付凭据和独立验收组成。" />
  </picture>
</p>

## 在本机运行

在 macOS 或 Linux 准备 **Python 3.12、Node.js 22.14+（22.x）、npm 和 Make**。首次安装需要联网。选一个新数据目录和空闲端口，在仓库根目录运行。内置演练无需模型密钥，通知只在本机预览。

```sh
FDG_DATA_DIR="$PWD/var/first-run" FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start
```

1. 终端显示 `FDG · http://127.0.0.1:8417` 后，打开[本机工作台](http://127.0.0.1:8417/)。如改过端口，以终端打印的地址为准。
2. 从本机 `var/first-run/initial-accounts.txt` 取初始密码。**不要分享这个文件。** 用 `fde` 和 `approver` 分别登录两个独立的浏览器配置文件，或退出后换账号。普通标签页共享会话。
3. 选择「智能客服运营」租户，确认顶部显示「全轨迹接入」。由 `fde` 打开[项目交付](http://127.0.0.1:8417/#delivery)，由 `approver` 在「变更控制 → 项目交付」复核同一合同。

按 `Ctrl+C` 停止。再次使用同一数据目录可继续演练。已有工作区升级前，请先[备份并演练恢复](manual/replay-upgrade.md)。

## 从合同生成任务页面

1. **定义合同**　在「项目交付 → ＋ 新建合同 → 编辑 DSL」点「填入示例」，或导入 [delivery.json](examples/delivery.json)。示例编号为 `DEMO-042`，考核期为 2026 年 3 月。重复演练时请使用新编号或新数据目录。
2. **预览交互**　点「校验并预览」，切到「T3 · 基线评测」。左侧定位到任务定义，右侧显示条款、金标版本、核对清单和凭据字段。改动源码会使预览失效。此时还没有创建合同或执行评测。
3. **冻结版本**　依次点「应用到表单 → 保存草稿 → 启用本版 → 确认启用」。只用表单也可以建合同，省略任务时系统会生成六项可编辑的任务。
4. **交接任务**　`fde` 先给 T1 提交双方确认的统计口径编号，再给 T2 提交业务回执映射编号。每项提交后，由 `approver` 刷新合同、填写意见并点「验收通过」。执行人刷新后再办下一项。两项通过后，验收进度为 **25%**，T3 出现「开始评测」。

<details>
<summary><strong>看编辑器截图和 T3 配置</strong> · 改一个模块，页面会怎样变化？</summary>

![工作台中选中 T3。左侧是可编辑的 JSON，右侧是同一组模块渲染的只读提交表单。](docs/media/delivery-editor.png)

以下是 T3 的 `modules` 数组。给 `checklist.items` 增加一行再预览，提交页就多出一个必选项，服务端也会按冻结后的清单核对。合同里只能选已注册模块，操作权限由当前角色和任务状态决定。

```json
[
  {"type": "guide", "stage": "baseline"},
  {"type": "criteria"},
  {"type": "evaluation", "sample": "MC-01", "sample_revision": 1, "gold_version": 1, "mode": "full"},
  {"type": "checklist", "items": ["已核对日期与时段", "缺少回执的请求已单列"]},
  {"type": "evidence"},
  {"type": "approval"}
]
```

[查看完整定义](examples/delivery.json) · [模块、接口和校验规则](docs/delivery-dsl.md) · [合同修订与复验待办](manual/11-delivery.md)

</details>

## FDE 怎么评测改期任务

### T3　找到第一处有证据的偏差

原预约是周六 09:00。样本 `MC-01` 的冻结金标是**周日 09:00**。点「开始评测 → 预览判定」，按轮次检查日期和时刻。筛选「失败 2」，可以看到错误先写进了内部状态，随后出现在对外回复里。

| 检查点 | 实际观测 | 判定 |
| --- | --- | --- |
| 第 2 轮 · 保存状态 | 周六 09:00 | 日期未顺延，时刻保留 |
| 第 3 轮 · 对外回复 | 周六 09:00 | 仍报错日期 |
| 第 4 轮 · 用户纠正后 | 周日 09:00 | 通过，保留前两次失败 |

展开「查看判定依据与字段变化」，切换「跟踪字段」。**日期**依次是周六、周六、周日，**时刻**始终是 09:00。这样可以把整改范围缩小到日期顺延。只看一个字段时，系统仍按全部字段判定和保存。

![基线预览显示 1/3 个可判检查点通过，3/3 有证据。逐轮并排显示冻结期望、实际观测和判定，展开后可追踪每个字段。](docs/media/delivery-baseline.png)

完整轨迹下，**检查点通过率为 1/3，证据覆盖率为 3/3**。若改用仅输入输出的 `io` 模式，内部状态不可见，第 2 轮记为未知。此时通过率为 1/2，覆盖率为 2/3。两个结果都不能证明这笔预约已提交，用户在第 3 轮明确说了“别提交”。

执行人点「保存评测报告 → 用此报告提交」，逐项核对后提交独立验收。验收人看到系统根据报告复核的计数和执行人的说明。**T3 验收的是基线报告是否可信，报告可以包含失败。** 真实项目需要先[选样、独立盲标、仲裁并冻结金标](manual/02-reviews.md)。

### T4　同样的正确率，哪些请求变差了

T3 通过后，进入「版本对照 → 运行示例对照」。这里用另一批四笔合成回执按业务编号配对。v1 和 v2 都答对 2 笔，但 R-01 的修复抵消了 R-03 的退化。R-04 缺少候选回执，只有 3 笔可比。

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/paired-results-mobile.svg" />
    <img src="docs/media/paired-results.svg" width="100%" alt="v1 和 v2 都在三个共同可判请求里答对两个。R-01 修复，R-02 保持正确，R-03 退化，R-04 缺证。v3 修复 R-03，并补齐 R-04。" />
  </picture>
</p>

点「退化 1」看 R-03，再点「缺证 1」看 R-04。这份报告暂不能提交。点「用补证样例复跑 v3」，保留业务编号、预期和原版。切换对照基准，检查同一份 v3 报告。

- **与原版 v1 比**　4 笔可比。点「修复 1」看到 R-01。
- **与上轮 v2 比**　只有 3 笔共同可判。点「修复 1」看到 R-03，点「新增可比 1」看到 R-04。补回证据后才能判断这笔请求，不能把它计作修复。

用新报告提交并独立验收，进度到 **60%**。

v3 使用预置的修正输出，演练不会调用或发布模型。接入真实项目时，在[通用调试](manual/open-debug.md)导入脱敏回执，把模块来源改为 `local`，可用 `baseline_run` 指定必须沿用的基线报告。

### T5 和 T6　按全期业务结果验收

在「全期指标与证据 → 登记统计」中，按合同条款 C1 录入截至 3 月 31 日的累计口径。**检查点、调试批次和全期台账各有自己的分母。**

| 核对项 | 初次登记 | 核实去重后 |
| --- | --- | --- |
| 有效请求 | 12 笔 | 11 笔 |
| 可判量 ≥ 10 | 10 笔 | 10 笔 |
| 成功率 ≥ 80% | 8/10 = 80% | 8/10 = 80% |
| 覆盖率 ≥ 90% | 10/12 = 83.33% | 10/11 = 90.91% |
| 独立复测 | 待补证 | 可以提交 |

更正总量前，先核实同一业务编号确实重复入账，并保留原始凭据。**不能为了达标删掉未知项。** 期末后，提交独立样本的复测报告和全期核对依据。T5 通过后，执行人登记 T6 外部签收编号、约定代表和实际日期，指定验收人核对原件后点「核实签收」。

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/acceptance-mobile.svg" />
    <img src="docs/media/acceptance.svg" width="100%" alt="提交六项时已验收 85%。核实客户签收后演练达到 100%。撤回 T3 后，T3 到 T6 重验，保留 T1 与 T2 的 25%。" />
  </picture>
</p>

示例合同只计演练进度。FDG 记录外部凭据编号和核验意见，客户签章、付款和生产变更仍在相应系统办理。[逐步操作与异常处理](docs/delivery-dsl.md)

## 工作台实录

这段实录用两个独立账号走完 14 步，从预览 DSL、追踪日期错误，到补证复跑、独立复测、签收和撤回。[离线手册](docs/demos.md#生成可离线搜索的单文件文档)可以逐步查看画面，还能改动总量、可判量和成功量，试算验收进度。

![十四步实录。合同定义生成评测页面，逐轮定位日期错误，复跑补证，核对全期覆盖率，签收后演练进度从 100% 随 T3 撤回降至 25%。](docs/media/delivery.gif)

<details>
<summary><strong>选样与标注</strong> · 在获准的租户里找下一批复核样本</summary>

大盘按租户展示样本、金标与优先级。选择分组查看明细，再向指定账号派发[独立问卷](manual/02-reviews.md)。评审人只能看到分配给自己的范围。

![FDE 大盘对比授权租户的样本和金标，并按优先级展示待复核样本。](docs/media/dashboard.png)

</details>

<details>
<summary><strong>语音合成</strong> · 首段音频快了 160 毫秒，值得换吗？</summary>

在 8 条合成中文输入上，首段音频延迟从 480 ms 降到 320 ms，拟人度从 3 分升到 4.25 分，**发音准确性从 4.75 分降到 4.25 分**。在 26 项指标中选择「有变化」，查看每项共同可判的输入。[听评与配对口径](docs/voice-agent-assessments.md#指标口径)

![TTS 版本对比。圆点表示基线，菱形表示候选，发音准确性回落。](docs/media/tts-comparison.png)

</details>

<details>
<summary><strong>客服打断</strong> · 让话够快，客服听懂更正了吗？</summary>

用户在 4.850 秒开口，客服在 5.150 秒停下，让话时延为 **300 ms**。把打断意图标为「纠正信息」，关联第 3 轮和第 2 轮，再查第 4 轮有没有改口。预约是否办成要另查系统回执。

![连续标注工作区定位重叠语音与打断意图，旁边显示五项评分、说明和进度。](docs/media/agent-annotation.png)

在[连续标注](docs/voice-agent-assessments.md#连续标注)的评分区按 `1–5` 评分、`0` 跳过、`Ctrl/⌘ + Enter` 保存并进入下一条。

</details>

<details>
<summary><strong>接入与调优</strong> · 先确定可用工具，再设覆盖率门槛</summary>

选择 MCP 目录，核对操作、版本、目标和授权。登记目录只保存本地快照，连通性须另行验证。[工具与连接器](docs/extensions.md)

![MCP 目录登记页面对照 JSON、目标系统和可用范围。](docs/media/connectors.png)

在流程编辑器中插入证据覆盖率检查，阈值填 90%，再校验并保存版本。这个调优流程独立于交付合同，负责控制一次搜索能否继续。

![在规则搜索前插入覆盖率检查，校验并保存调优流程。](docs/media/workflow.gif)

</details>

<details>
<summary><strong>租户与工具</strong> · 切换工作区、停用依赖</summary>

为新租户绑定推理网关的验证实例。切换到另一个租户后，原实例不可见。

![创建租户并绑定目标，核对接入范围。](docs/media/tenant.gif)

将三项能力组合成一个工具。停用其中一项，查看组合工具的依赖状态。

![创建组合工具，再停用其中一项依赖。](docs/media/tools.gif)

</details>

<details>
<summary><strong>额度与委托</strong> · 从预留额度到撤回授权</summary>

有 5 次请求额度时，8 条样本未通过预检。缩到 4 条后再预留，实际结算 2 次，释放剩余额度。

![预检、预留、结算与释放余额。](docs/media/budget.gif)

给 AI 签发限时的汇总读取权限，随后撤回，并用原授权核对访问结果和审计对象。

![签发只读委托，撤回后复查权限和审计记录。](docs/media/delegation.gif)

</details>

## 接入自己的项目

| 要解决的问题 | 入口与验证依据 |
| --- | --- |
| 业务数据怎样进入评测 | [授权建模](manual/site-scan.md) · [导入与字段映射](manual/open-debug.md) · [数据适配器](docs/voice-agent-assessments.md#注册数据适配器) |
| 哪一步造成偏差 | [运行轨迹](docs/11-trajectory-diff.md) · [标注驱动评测](docs/13-annotation-evaluation.md) · [按轮次、对话和任务分析](docs/voice-agent-assessments.md#分层评测配置与批次对比) |
| 怎样持续回归 | [自动选样与定时对比](docs/voice-agent-assessments.md#自动评测编排) · [外部回执](docs/voice-agent-assessments.md#外部数据示例) · [τ-Voice 离线复算](docs/voice-agent-assessments.md#τ-voice-端到端评测) · [注册评测算子](docs/voice-agent-assessments.md#注册评测算子) |
| 谁可以改、怎么回退 | [角色和租户](docs/15-tenant-roles.md) · [模拟模型网关与额度](manual/01-data.md#本机演练模型配置) · [自动迭代与恢复](manual/04-automation.md) · [外发摘要](docs/voice-agent-assessments.md#报告交付) |

单模型可以核对字段，RAG 可以核对召回与引用，工具型 Agent 要核对参数、回执和业务状态，多智能体还要检查交接。只有输入输出时保留未知的内部步骤。具体项目需要匹配的适配器、评测器和授权。[架构设计](docs/architecture.md) · [运行实现](docs/runtime.md) · [界面协议](docs/12-a2ui.md)

## 开发与验证

FastAPI 在同一地址提供 Next.js 静态页面和 API，SQLite 保存版本、评测记录与凭据。更新源码后运行 `make setup` 刷新锁定依赖。开发时使用单独的数据目录和端口。

```sh
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev
```

- `make verify` 运行后端、构建、浏览器及恢复检查。离线使用前请[准备 Chromium](manual/06-engineering.md#浏览器准备)。
- `make demos` 重新录制六组实录，需要 FFmpeg 和简体中文字体。两条命令共用隔离构建目录，请分开执行。

[贡献指南](CONTRIBUTING.md) · [工程说明](DEVELOPMENT.md) · [复现截图和演示](docs/demos.md) · [项目讲稿](docs/project-intro.md) · [安全报告](SECURITY.md) · [发布清单](docs/release-checklist.md)

**发布状态**　项目处于开源准备阶段。许可证、录音再分发范围和私密安全报告渠道仍待确认。
