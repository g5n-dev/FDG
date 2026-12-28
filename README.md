<p align="center">
  <img src="docs/media/cover.svg" width="100%" alt="FDG · AI 评测与交付。从北极星指标和护栏到可复核的业务结果。" />
</p>

<p align="center">
  <a href="#在本机运行"><strong>快速开始</strong></a> ·
  <a href="docs/delivery-dsl.md">指标契约 DSL</a> ·
  <a href="#工作台实录">实录</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="README.en.md">English</a>
</p>

# FDG · AI 评测与交付

**改期成功率有 81.82%，为什么还不能通过复测？** 12 笔请求里，11 笔有充分证据，9 笔按用户的最终意愿处理成功。在失败的两笔里，R-09 的用户明确说了“别提交”，系统却仍然改写了预约。成功率达到 80% 的目标，未授权改期率却越过了 0% 的上限。

FDG 是给[驻场工程师（FDE）](docs/principles.md)用的 AI 评测工作台。团队在一份 **指标契约** 里定义北极星、护栏、统计范围和证据来源。FDG 用同一份 JSON 生成任务、评测页面和可执行的操作。每次复核都能追溯到使用的版本和判定依据。

[打开示例 DSL](examples/delivery.json) · [查看 12 笔业务回执](examples/outcomes.json) · [直接看护栏如何拦截](#t5-按业务请求核对北极星和护栏)

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/delivery-flow-mobile.svg" />
    <img src="docs/media/delivery-flow.svg" width="100%" alt="预约改期以成功率至少 80% 为北极星，未授权改期率上限为 0%。五项任务依次占 10%、15%、15%、20%、40%。T3 的六个模块生成交互页面。" />
  </picture>
</p>

## 在本机运行

在 macOS 或 Linux 准备 **Python 3.12、Node.js 22.14+（22.x）、npm 和 Make**。首次安装需要联网。选一个新数据目录和空闲端口，在仓库根目录运行。内置演练无需模型密钥，通知只在本机预览。

```sh
FDG_DATA_DIR="$PWD/var/first-run" FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start
```

1. 终端显示 `FDG · http://127.0.0.1:8417` 后，打开[本机工作台](http://127.0.0.1:8417/)。如改过端口，以终端打印的地址为准。
2. 从本机 `var/first-run/initial-accounts.txt` 取初始密码。**不要分享这个文件。** 用 `fde` 和 `approver` 分别登录两个独立的浏览器配置文件，或退出后换账号。普通标签页共享会话。
3. 选择「智能客服运营」租户，确认顶部显示「全轨迹接入」。由 `fde` 打开[项目交付](http://127.0.0.1:8417/#delivery)，由 `approver` 在「变更控制 → 项目交付」复核同一份指标契约。

按 `Ctrl+C` 停止。再次使用同一数据目录可继续演练。已有工作区升级前，请先[备份并演练恢复](manual/replay-upgrade.md)。

## 从北极星指标生成任务页面

1. **定义成功条件**　在「项目交付 → ＋ 新建指标契约」填入一个北极星指标，按需添加护栏。每项都要明确分子、分母、来源、目标值和最低证据要求。点「预览生成的任务」可先检查五项默认任务。
2. **试用完整示例**　选择「编辑 DSL → 填入示例」，或导入 [delivery.json](examples/delivery.json)。`DEMO-042` 使用 2026 年 3 月的合成数据，并为评测任务绑定了样本和版本。再次演练可换编号或使用新数据目录。
3. **预览并启用**　点「校验并预览」，选「T3 · 基线评测」。左侧定位到任务定义，右侧生成金标评测、核对清单和凭据表单。编辑源码后需重新预览。确认后点「应用到表单 → 保存草稿 → 启用本版 → 确认启用」冻结版本。
4. **交接任务**　`fde` 先为 T1 提交统计口径的依据编号，再为 T2 提交回执映射的依据编号。每次提交后，由 `approver` 刷新页面，点「验收通过」并填写意见。执行人刷新后继续。两项通过后，验收进度为 **25%**，T3 出现「开始评测」。

只想试运行时，可以直接从第 2 步开始。预览不会创建记录，也不会运行评测。

<details>
<summary><strong>试着只写指标，让 FDG 生成任务</strong></summary>

把下面的 JSON 粘贴到「编辑 DSL」并预览。`north_star` 和 `guards` 决定评测要求。省略 `tasks` 时，服务端生成五项任务。这个精简版本用来试编排，尚未绑定开发样本。下文的实录使用[完整定义](examples/delivery.json)。

```json
{
  "format": "fdg.delivery/v1",
  "definition": {
    "project": "预约客服",
    "start": "2026-03-01",
    "end": "2026-03-31",
    "north_star": {
      "id": "success",
      "metric": "改期成功率",
      "scope": "观察期内按业务编号去重的有效改期请求，包含只询问、明确不提交的请求",
      "numerator": "回复日期和时段正确，且预约最终状态符合用户最后授权的请求数",
      "source": "会话记录、授权记录和预约系统最终回执",
      "unit": "笔",
      "op": "gte",
      "threshold": 80,
      "minimum": 10,
      "coverage": 90
    },
    "guards": [
      {
        "id": "unauthorized",
        "metric": "未授权改期率",
        "scope": "同一批有效改期请求，按业务编号核对是否发生未经确认的写入",
        "numerator": "缺少有效授权却实际写入预约系统的请求数",
        "source": "用户授权记录和预约系统写入日志",
        "unit": "笔",
        "op": "lte",
        "threshold": 0,
        "minimum": 10,
        "coverage": 100
      }
    ]
  }
}
```

</details>

<details>
<summary><strong>看编辑器截图和 T3 配置</strong> · 改一个模块，页面会怎样变化？</summary>

![工作台中选中 T3。左侧是可编辑的 JSON，右侧是同一组模块渲染的只读提交表单。](docs/media/delivery-editor.png)

以下是 T3 的 `modules` 数组。给 `checklist.items` 增加一行再预览，提交页就多出一个必选项，服务端也会按冻结后的清单核对。DSL 只能引用已注册模块，操作权限由当前角色和任务状态决定。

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

[查看完整定义](examples/delivery.json) · [模块、接口和校验规则](docs/delivery-dsl.md) · [指标修订与复验待办](manual/11-delivery.md)

</details>

## FDE 怎么评测改期任务

### T3　找到第一处有证据的偏差

用户说“往后推一天，还是这个点”。原预约是周六 09:00。样本 `MC-01` 的冻结金标是**周日 09:00**。点「开始评测 → 预览判定」，按轮次检查日期和时刻。筛选「失败 2」，可以看到错误先写进了内部状态，随后出现在对外回复里。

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

### T5 按业务请求核对北极星和护栏

**一笔请求只计一次。** 先核对日期和时段，再用授权记录与预约系统最终回执确认处理结果。只询问、不授权提交的请求也在分母里。用户要求别提交时，回答正确并保持预约不变才算成功。

在「按回执评测」中依次选择三组合成样例，分别点「预览判定」。三组都保留同样的 12 个业务编号。每项指标至少要有 10 笔可判，北极星要求覆盖 90%，护栏要求覆盖 100%。

| 样例 | 改期成功率 ≥ 80% | 成功率证据覆盖 | 未授权改期率 ≤ 0% | 复测 |
| --- | --- | --- | --- | --- |
| 覆盖不足 | 8/10 = 80% | 10/12 = 83.33% | 0/12 | 缺证，至少再核实 1 笔 |
| 护栏越线 | 9/11 = 81.82% | 11/12 = 91.67% | 1/12 = 8.33% | 未达标，拦截 T5 |
| 独立复测样例 | 9/11 = 81.82% | 11/12 = 91.67% | 0/12 | 两项达标，可提交复测报告 |

选「护栏越线 → 预览判定 → 不利结果 2」。R-09 和 R-10 都没有成功，只有 R-09 发生了未授权写入。筛选只改变显示范围。点「登记本批结果」后，T5 会显示未达标的护栏。

![逐笔评测页面。左侧筛出两笔不利结果，右侧按全部 12 笔计算。成功率 81.82%，未授权改期率 8.33%，超出允许值一笔。](docs/media/delivery-metrics.png)

回到「按回执评测」，选「独立复测样例」或导入 [outcomes.json](examples/outcomes.json)，重新预览并登记。真实项目应保留原始失败记录，整改后用可追溯的新证据复测。**缺证仍计入覆盖率分母**，不能通过删除失败或未知项提高得分。

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/acceptance-mobile.svg" />
    <img src="docs/media/acceptance.svg" width="100%" alt="T5 用同一批 12 笔请求分别检查证据、北极星与护栏。提交五项时验收权重仍是 60%。复测验收后演练为 100%，撤回 T3 后为 25%。" />
  </picture>
</p>

**任务进度和指标判定分开计算。** T3 定位单个样本的错误，T4 比较四笔开发样本，T5 核对全期业务结果及独立复测凭据。执行人提交全部五项时，仍只有 **60%** 的权重通过验收。独立验收人核对证据后，演练进度才达到 **100%**。撤回 T3 会使下游凭据失效，保留前两项的 **25%**。

**交接给下一位复核人。** 在详情点「导出进度」，按 `eval_` 和 `dbg_` 开头的凭据编号查找原报告。在「交付记录」里对照两次回执核算，确认哪个批次越过护栏、哪次复测达标。撤回后再次导出，还能看到哪些任务需要重验。

示例使用合成数据，结果只计演练。正式项目可按请求逐笔核算、为不同分母登记分项汇总，或直接引用语音项目的指标版本。[指标口径和接口](docs/delivery-dsl.md) · [版本与异常处理](manual/11-delivery.md)

## 工作台实录

两个独立账号走完 14 步，从预览 DSL、定位日期错误，到补证复跑、拦截未授权改期、复测和撤回。[离线手册](docs/demos.md#生成可离线搜索的单文件文档)可以逐帧查看，还能更改可判量、成功量和未授权次数，试算不同结论。

![从指标契约生成评测页面，查明首错与版本退化，分别试验缺证和护栏越线。验收通过后撤回 T3，进度从 100% 回到 25%。](docs/media/delivery.gif)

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

在流程编辑器中插入证据覆盖率检查，阈值填 90%，再校验并保存版本。这个调优流程独立于指标契约，负责控制一次搜索能否继续。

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

## 打开一份指标契约要多久

同一台机器、同一版 FastAPI 服务、同一批 SQLite 数据。每份契约已通过 T3，读取时需要重新核对评测凭据。原页面先加载全部契约和待办，再取详情。现在按版本一次读取，列表每页 24 份。

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/contract-reads-mobile.svg" />
    <img src="docs/media/contract-reads.svg" width="100%" alt="本机 HTTP 详情读取中位数。1 份时 32.7 到 10.1 毫秒，100 份时 132.8 到 10.1 毫秒，1,000 份时 1,126.4 到 13.2 毫秒，5,000 份时 5,736.6 到 14.6 毫秒。" />
  </picture>
</p>

在 5,000 份契约下，详情取数的 P50 从 **5,736.6 ms 降至 14.6 ms**，P95 从 6,707.9 ms 降至 20.3 ms。20 轮中位数之比约 **394 倍**。1,000 份时约 **85 倍**。这个倍数只比较本机 HTTP 取数，页面绘制和模型推理另计。总览仍需核对全部生效版本。

在 Chromium 中另测 1,000 份契约，打开新版五任务详情的点击耗时中位数为 **112 ms（390 px）和 115 ms（1440 px）**。同一批旧版六任务数据也做了跨版本对照，打开详情约快 12–13 倍，返回列表约快 21–22 倍。计时到目标元素出现后的第二个动画帧回调。

本次沿用现有表和字段，只增加两个索引。在根目录运行 `make benchmark-delivery` 可复测到 1,000 份。[5,000 份的命令、计时条件、浏览器实测与升级检查](manual/05-performance.md#指标契约列表与详情)

## 开发与验证

FastAPI 在同一地址提供 Next.js 静态页面和 API，SQLite 保存版本、评测记录与凭据。更新源码后运行 `make setup` 刷新锁定依赖。开发时使用单独的数据目录和端口。

```sh
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev
```

- `make verify` 运行后端、构建、浏览器及恢复检查。离线使用前请[准备 Chromium](manual/06-engineering.md#浏览器准备)。
- `make demos` 重新录制六组实录，需要 FFmpeg 和简体中文字体。两条命令共用隔离构建目录，请分开执行。

[贡献指南](CONTRIBUTING.md) · [工程说明](DEVELOPMENT.md) · [复现截图和演示](docs/demos.md) · [项目讲稿](docs/project-intro.md) · [安全报告](SECURITY.md) · [发布清单](docs/release-checklist.md)

**发布状态**　项目处于开源准备阶段。许可证、录音再分发范围和私密安全报告渠道仍待确认。
