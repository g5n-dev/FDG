<p align="center">
  <img src="docs/media/cover.svg" width="100%" alt="FDG · AI evaluation and delivery. Each task links a contract to its acceptance evidence." />
</p>

<p align="center">
  <a href="#run-locally"><strong>Quick start</strong></a> ·
  <a href="docs/delivery-dsl.md">DSL</a> ·
  <a href="#watch-the-workflow">Demo</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="README.md">中文</a>
</p>

# FDG · AI evaluation and delivery

FDG helps forward-deployed engineers (FDEs) turn a customer's acceptance criteria into tasks. A JSON definition specifies each task's dependencies, weight and page modules. The assignee runs evaluations, investigates regressions and submits evidence. A separate reviewer decides whether to accept it.

**“Move it one day later, same time.”** An agent eventually says Sunday at 9 am. When did it first get the date wrong? Did the fix introduce a regression? Did the booking actually change? Walk through those questions with [one importable contract](examples/delivery.json) and synthetic data.

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/delivery-flow-mobile-en.svg" />
    <img src="docs/media/delivery-flow-en.svg" width="100%" alt="Rescheduling requires at least 80% success, ten known outcomes and 90% coverage. Six tasks carry 10, 15, 15, 20, 25 and 15 percent. The baseline page combines guidance, criteria, evaluation, a checklist, evidence and approval." />
  </picture>
</p>

## Run locally

Use macOS or Linux with **Python 3.12, Node.js 22.14 or later in the 22.x series, npm and Make**. The first installation needs internet access. Choose a fresh data directory and a free port. The demo runs locally without a model key and keeps notifications in preview mode.

```sh
FDG_DATA_DIR="$PWD/var/first-run" FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start
```

1. Once the terminal prints `FDG · http://127.0.0.1:8417`, open the [local workbench](http://127.0.0.1:8417/). If you changed the port, use the printed address.
2. Read the generated passwords in `var/first-run/initial-accounts.txt` on your machine. **Keep that file private.** Sign in as `fde` and `approver` in separate browser profiles, or sign out before switching roles. Ordinary tabs share a session.
3. Choose the customer service tenant (智能客服运营) with full trace access (全轨迹接入). Open [Project delivery](http://127.0.0.1:8417/#delivery) as `fde`. The reviewer reaches the same contract under 变更控制 → 项目交付. The interface is in Chinese.

Press `Ctrl+C` to stop. Reusing the directory resumes the session data. [Back up and test recovery](manual/replay-upgrade.md) before upgrading an existing workspace.

## Turn a contract into task pages

1. In 项目交付, choose **＋ 新建合同 → 编辑 DSL → 填入示例** to load the example, or import [delivery.json](examples/delivery.json). It covers March 2026. Change the contract number or start in a clean directory for a second run.
2. Choose **校验并预览** and select T3. The editor locates the task definition and renders a read-only form. Editing the source invalidates the preview. Previewing creates no contract or evaluation.
3. Choose **应用到表单 → 保存草稿 → 启用本版 → 确认启用** to apply, save and freeze the version. You can also use the form alone. Omitting tasks creates a six-task plan that you can adjust before activation.
4. As `fde`, submit a reference to the agreed scope for T1 and a reference to the receipt mapping for T2, in sequence. After each submission, have `approver` refresh, enter a review note and accept (验收通过). Refresh the assignee's view. T3 becomes available at **25% accepted**.

<details>
<summary><strong>See the editor and the six baseline modules</strong></summary>

![The selected T3 definition and its generated form, including the gold revision, required checks and evidence fields.](docs/media/delivery-editor.png)

This is the `modules` array from T3. Add an entry to `checklist.items` and preview again. A new required checkbox appears. The server checks the exact list after activation. Only registered modules are available, and the current role and task state determine the actions.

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

[Definition](examples/delivery.json) · [Modules and API](docs/delivery-dsl.md) · [Revisions and follow-up work](manual/11-delivery.md)

</details>

## Evaluate the rescheduling case

### T3 · Locate the first observable error

The original appointment was Saturday at 09:00. The frozen gold answer for `MC-01` is **Sunday at 09:00**. Click 开始评测 → 预览判定. Filter the two failures (失败 2) to see how an incorrect saved date carried into the reply.

| Checkpoint | Observed | Decision |
| --- | --- | --- |
| Turn 2 · saved state | Saturday 09:00 | Wrong day, correct time |
| Turn 3 · reply | Saturday 09:00 | Repeats the error |
| Turn 4 · after correction | Sunday 09:00 | Passes, with both earlier failures retained |

![One of three known checkpoints passes. All three have evidence. Each row compares the frozen answer to the observation.](docs/media/delivery-baseline.png)

Expand 查看判定依据与字段变化 and use 跟踪字段 to follow a field through all three checkpoints. The date goes from Saturday to Saturday to Sunday. The time stays at 09:00. Filtering the view keeps every field and checkpoint in the saved report.

With full traces, **1/3 known checkpoints pass and coverage is 3/3**. In `io` mode, turn 2 is unknown, so the pass rate becomes 1/2 and coverage falls to 2/3. Neither run establishes a booking change. The customer explicitly asked the agent to wait before submitting.

Save the report (保存评测报告), attach it (用此报告提交) and complete the checklist. The reviewer sees server-verified counts separately from the author's note. **T3 accepts a faithful baseline, including failures.** For a new project, [sample cases, collect blind reviews, adjudicate disagreements and freeze the gold answer](manual/02-reviews.md).

### T4 · Find a regression behind an unchanged score

Open 版本对照 → 运行示例对照 for a separate batch of four synthetic receipts. Pair results by request ID. Both versions get two right, but the fix for R-01 hides a regression on R-03. R-04 has no candidate receipt, leaving three comparable requests.

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/paired-results-mobile-en.svg" />
    <img src="docs/media/paired-results-en.svg" width="100%" alt="Both versions score 2/3. R-01 improves, R-02 stays correct, R-03 regresses and R-04 lacks evidence. A synthetic v3 fixes R-03 and adds a receipt for R-04." />
  </picture>
</p>

Filter by regression (退化 1) and missing evidence (缺证 1). This run is ineligible for submission. Choose 用补证样例复跑 v3 to hold IDs, references and baseline outputs fixed. Switch the comparison in the same v3 report.

- **Against the original (与原版 v1 比)**　All four requests are comparable. The fix filter (修复 1) shows R-01.
- **Against the previous run (与上轮 v2 比)**　Three requests are comparable in both runs. The fix filter now shows R-03. R-04 appears under newly comparable (新增可比 1). Its missing v2 receipt prevented any judgment about whether the behavior improved.

Submit the new report and have it reviewed to reach **60% accepted**.

The v3 exercise uses preset corrected outputs. It never calls or deploys a model. For your own comparison, [import de-identified receipts](manual/open-debug.md), use source `local` and optionally pin the original batch with `baseline_run`.

### T5 and T6 · Check the full period and verify sign-off

Enter cumulative totals through March 31 under 全期指标与证据 → 登记统计. Checkpoints, development batches and contractual outcomes have different denominators.

| Gate | Initial ledger | After deduplication |
| --- | --- | --- |
| Requests | 12 | 11 |
| Known ≥ 10 | 10 | 10 |
| Success ≥ 80% | 8/10 = 80% | 8/10 = 80% |
| Coverage ≥ 90% | 10/12 = 83.33% | 10/11 = 90.91% |
| Independent retest | Blocked | Ready |

Only correct the total if the original records establish a duplicate. **Keep unresolved cases in the denominator.** Submit an independent retest and a reconciliation of the full period. After T5 passes, record the external receipt, designated representative and date. The assigned reviewer checks the original and verifies sign-off (核实签收).

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/acceptance-mobile-en.svg" />
    <img src="docs/media/acceptance-en.svg" width="100%" alt="All six tasks submitted gives 85% accepted. Verified sign-off gives 100% in the demo. Withdrawing T3 invalidates dependent work and leaves 25%." />
  </picture>
</p>

The example counts only as a rehearsal. Signing, payment and production changes stay with the external systems. [Detailed walkthrough and troubleshooting](docs/delivery-dsl.md)

## Watch the workflow

Two independent browser sessions follow one contract through 14 steps, from the DSL preview and date error to a rerun, independent retest, sign-off and withdrawal. The [offline handbook](docs/demos.md#生成可离线搜索的单文件文档) lets you step through each frame, change the counts and see how they affect acceptance.

![Fourteen steps from a contract to its evaluation page, a rerun and acceptance. After sign-off, withdrawing T3 reduces accepted work from 100% to 25%.](docs/media/delivery.gif)

<details>
<summary><strong>Choose the next samples for blind review</strong></summary>

Compare samples and gold answers across authorized tenants, inspect a group and issue [individual questionnaires](manual/02-reviews.md). Each reviewer sees their assigned scope.

![The FDE dashboard compares authorized tenants and sample priority distributions.](docs/media/dashboard.png)

</details>

<details>
<summary><strong>Speech synthesis</strong> · Would you trade pronunciation for 160 ms?</summary>

On eight synthetic Chinese prompts, time to first audio falls from 480 to 320 ms and human likeness rises from 3 to 4.25 out of 5. **Pronunciation falls from 4.75 to 4.25.** Filter for changed metrics. Each difference uses only prompts that both versions can score. [Scoring rules](docs/voice-agent-assessments.md#指标口径)

![A paired TTS comparison uses circles for the baseline and diamonds for the candidate. Pronunciation falls.](docs/media/tts-comparison.png)

</details>

<details>
<summary><strong>Voice agents</strong> · Did the agent understand the interruption?</summary>

The caller starts at 4.850 s and the agent stops at 5.150 s, a **300 ms** delay. Link turn 3 to turn 2, mark the correction and check turn 4 for acknowledgment. Check the business receipt separately for actual completion.

![The annotation panel links overlapping speech, interruption intent, five rating dimensions and reviewer progress.](docs/media/agent-annotation.png)

In the [review queue](docs/voice-agent-assessments.md#连续标注), focus the rating panel. Use `1–5` to score, `0` to skip and `Ctrl/⌘ + Enter` to save and advance.

</details>

<details>
<summary><strong>Connectors and tuning</strong> · Check scope before searching for rules</summary>

Review the MCP operation, version, target and scope. Saving a catalog stores a local snapshot. Check external connectivity separately. [Extensions](docs/extensions.md)

![The connector screen pairs JSON with the operation, target and scope.](docs/media/connectors.png)

In the tuning workflow editor, insert an evidence coverage check at 90%, validate and save the version. This separate workflow governs whether a rule search can proceed.

![Configure an evidence coverage threshold and save the tuning workflow.](docs/media/workflow.gif)

</details>

<details>
<summary><strong>Tenants and tools</strong> · Switch workspaces and disable a dependency</summary>

Bind a test gateway and switch tenants. The original instance disappears.

![Create a tenant and verify the scope of a bound instance.](docs/media/tenant.gif)

Combine three capabilities, then disable one to verify the dependent tool's status.

![Disable a dependency of a composite tool.](docs/media/tools.gif)

</details>

<details>
<summary><strong>Budgets and delegated access</strong> · Reserve, settle and revoke</summary>

A budget of five requests rejects a plan for eight. Reserve four, settle two and release the remainder.

![Preflight, reservation, settlement and release of capacity.](docs/media/budget.gif)

Grant temporary access to summary reads, revoke the grant and check the original access and audit trail.

![Grant summary-only access and confirm revocation.](docs/media/delegation.gif)

</details>

## Bring your own project

| Question | Starting points |
| --- | --- |
| Where do the observations come from? | [Authorized modeling](manual/site-scan.md) · [Field mapping](manual/open-debug.md) · [Data adapters](docs/voice-agent-assessments.md#注册数据适配器) |
| Where did the error occur? | [Trace comparison](docs/11-trajectory-diff.md) · [Label-driven evaluation](docs/13-annotation-evaluation.md) · [Turn, conversation and task analysis](docs/voice-agent-assessments.md#分层评测配置与批次对比) |
| How do I repeat the run? | [Scheduled comparisons](docs/voice-agent-assessments.md#自动评测编排) · [External results](docs/voice-agent-assessments.md#外部数据示例) · [τ-Voice replay](docs/voice-agent-assessments.md#τ-voice-端到端评测) · [Metric operators](docs/voice-agent-assessments.md#注册评测算子) |
| Who can change the system? | [Roles and tenants](docs/15-tenant-roles.md) · [Local model gateway](manual/01-data.md#本机演练模型配置) · [Recovery](manual/04-automation.md) · [Exported summaries](docs/voice-agent-assessments.md#报告交付) |

Check extracted fields for a single model, retrieved evidence and citations for RAG, tool arguments and receipts for agents, and handoffs for multi-agent systems. Leave hidden steps unknown when access is limited to inputs and outputs. Each system needs suitable adapters, evaluators and permissions. [Architecture](docs/architecture.md) · [Runtime](docs/runtime.md) · [UI protocol](docs/12-a2ui.md)

## Develop and verify

FastAPI serves a static Next.js export and the API on one origin. SQLite stores versions, evaluation records and evidence references. Refresh locked dependencies with `make setup`. Use separate data and ports for development.

```sh
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev
```

- `make verify` runs backend, build, browser and recovery checks. [Prepare Chromium](manual/06-engineering.md#浏览器准备) before working offline.
- `make demos` records all six demonstrations. It requires FFmpeg and a Chinese font. Run it separately from verification because they share a build directory.

[Contributing](CONTRIBUTING.md) · [Development](DEVELOPMENT.md) · [Reproduce the captures](docs/demos.md) · [Project introduction](docs/project-intro.md) · [Security](SECURITY.md) · [Release checklist](docs/release-checklist.md)

**Release status**　Open-source preparation is in progress. Licensing, rights to redistribute recordings and a private security reporting channel remain unresolved.
