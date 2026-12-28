<p align="center">
  <img src="docs/media/cover-en.svg" width="100%" alt="FDG · AI evaluation and delivery. Trace a north star metric and its guardrails to verified outcomes." />
</p>

<p align="center">
  <a href="#run-locally"><strong>Quick start</strong></a> ·
  <a href="docs/delivery-dsl.md">Metric DSL</a> ·
  <a href="#watch-the-workflow">Demo</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="README.md">中文</a>
</p>

# FDG · AI evaluation and delivery

**Why did an agent with an 81.82% success rate fail its retest?** Of 12 rescheduling requests, 11 had enough evidence to judge success. The agent handled nine of those correctly. On one of the two failed requests, R-09, it changed a booking despite the user’s explicit instruction to stop. The success rate cleared the 80% target, but that single write breached the zero-tolerance guardrail.

FDG is an evaluation workbench for forward-deployed engineers (FDEs). A **metric contract** spells out one north star metric, its guardrails, the population and the evidence needed to judge each result. FDG uses the same JSON to generate tasks, evaluation pages and actions. Reviewers can trace each decision to the exact version and evidence.

[Example DSL](examples/delivery.json) · [12 business outcomes](examples/outcomes.json) · [See the guardrail in action](#t5-check-the-north-star-and-guardrail-per-request)

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/delivery-flow-mobile-en.svg" />
    <img src="docs/media/delivery-flow-en.svg" width="100%" alt="A success rate of at least 80% and no unauthorized writes. Five tasks carry 10, 15, 15, 20 and 40 percent. Six modules render the T3 evaluation page." />
  </picture>
</p>

## Run locally

Use macOS or Linux with **Python 3.12, Node.js 22.14 or later in the 22.x series, npm and Make**. The first installation needs internet access. Choose a fresh data directory and a free port. The demo runs locally without a model key and keeps notifications in preview mode.

```sh
FDG_DATA_DIR="$PWD/var/first-run" FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start
```

1. Once the terminal prints `FDG · http://127.0.0.1:8417`, open the [local workbench](http://127.0.0.1:8417/). If you changed the port, use the printed address.
2. Read the generated passwords in `var/first-run/initial-accounts.txt` on your machine. **Keep that file private.** Sign in as `fde` and `approver` in separate browser profiles, or sign out before switching roles. Ordinary tabs share a session.
3. Choose the customer service tenant (智能客服运营) with full trace access (全轨迹接入). Open [Project delivery](http://127.0.0.1:8417/#delivery) as `fde`. The reviewer reaches the same metric contract under 变更控制 → 项目交付. The interface is in Chinese.

Press `Ctrl+C` to stop. Reusing the directory resumes the session data. [Back up and test recovery](manual/replay-upgrade.md) before upgrading an existing workspace.

## Generate task pages from a north star metric

1. **Define success.** Open 项目交付 → ＋ 新建指标契约. Set the primary rate, then add guardrails as needed. For each, specify the numerator, population, source, target, minimum known count and required coverage. Choose 预览生成的任务 to inspect the five default tasks.
2. **Try the full example.** Choose 编辑 DSL → 填入示例 or import [delivery.json](examples/delivery.json). `DEMO-042` uses synthetic data from March 2026 and binds specific samples and versions. Change the ID or use a fresh data directory to run it again.
3. **Preview and activate.** Choose 校验并预览 and select T3. The editor locates its definition and renders the gold comparison, checklist and evidence form. Changing the source invalidates this preview. Choose 应用到表单 → 保存草稿 → 启用本版 → 确认启用 to freeze the version.
4. **Hand off the first tasks.** As `fde`, submit a reference to the agreed counting rules for T1, then the receipt mapping for T2. After each submission, have `approver` refresh, select 验收通过 and enter a review note. Refresh the assignee’s view. T3 becomes available at **25% accepted**.

For a quick tour, start at step 2. Previewing neither creates a record nor runs the evaluation.

<details>
<summary><strong>Generate tasks from just the metric definitions</strong></summary>

Paste this JSON into 编辑 DSL and preview it. The `north_star` and `guards` define the checks. Omitting `tasks` generates five tasks. This minimal example lets you inspect the plan before binding samples. The walkthrough uses the [complete definition](examples/delivery.json).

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

The user says, “Move it one day later, same time.” The original appointment was Saturday at 09:00. The frozen gold answer for `MC-01` is **Sunday at 09:00**. Click 开始评测 → 预览判定. Filter the two failures (失败 2) to see how an incorrect saved date carried into the reply.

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

### T5 Check the north star and guardrail per request

**Count each request once.** Check the date and time in the reply, then compare the user’s last authorization with the final booking record. Requests that only ask for information still count. If the user asks the agent to wait, success requires both a correct reply and an unchanged booking.

Open 按回执评测, try each synthetic scenario and choose 预览判定. All three use the same 12 request IDs. Each rate needs at least ten known outcomes. The primary metric requires 90% coverage and the guardrail requires 100%.

| Scenario | Success ≥ 80% | Success coverage | Unauthorized changes ≤ 0% | Retest |
| --- | --- | --- | --- | --- |
| Missing evidence | 8/10 = 80% | 10/12 = 83.33% | 0/12 | Inconclusive, verify one more request |
| Guardrail breach | 9/11 = 81.82% | 11/12 = 91.67% | 1/12 = 8.33% | Failed, T5 blocked |
| Independent retest | 9/11 = 81.82% | 11/12 = 91.67% | 0/12 | Both pass, submit the report |

Choose 护栏越线 → 预览判定 → 不利结果 2. R-09 and R-10 both failed, but only R-09 changed a booking without permission. Filtering leaves the population intact. Record the batch (登记本批结果) to see the failing guardrail on T5.

![Two adverse requests on the left. The assessment on the right still includes all 12 requests. One unauthorized change blocks review despite an 81.82% success rate.](docs/media/delivery-metrics.png)

Reopen 按回执评测, choose 独立复测样例 or import [outcomes.json](examples/outcomes.json), preview and record it. In a live project, keep the original failure records and retest with traceable evidence after remediation. **Unknown outcomes stay in the coverage denominator.**

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/acceptance-mobile-en.svg" />
    <img src="docs/media/acceptance-en.svg" width="100%" alt="Check coverage, the primary rate and the guardrail over 12 requests. With all five tasks submitted, accepted weight remains 60%. Independent review brings the demo to 100%. Withdrawing T3 leaves 25%." />
  </picture>
</p>

**Task progress and metric results are independent.** T3 diagnoses one trace. T4 compares four development requests. T5 checks the full observation period and evidence from a separate retest. Submitting all five tasks leaves **60%** accepted. Independent approval raises demo progress to **100%**. Withdrawing T3 invalidates its dependents and leaves the **25%** from T1 and T2.

**Hand off the evidence.** Choose 导出进度 on the contract page. Use the `eval_` and `dbg_` references to find the original reports. Under 交付记录, compare the batch that breached the guardrail with the retest that passed. After withdrawal, export again to see which tasks need a fresh review.

Synthetic results count only toward the demo. Live projects can assess one shared batch, report totals for separate populations or reuse a voice project’s metric version. [Metric rules and API](docs/delivery-dsl.md) · [Revisions and troubleshooting](manual/11-delivery.md)

## Watch the workflow

Two independent accounts take 14 steps from a DSL preview to the first date error, a regression test, an unauthorized change, retest and withdrawal. The [offline handbook](docs/demos.md#生成可离线搜索的单文件文档) lets you step through the recording and vary the known, successful and unauthorized counts.

![The DSL generates an evaluation page. The operators isolate an error, check a regression and test missing evidence and a breached guardrail. Withdrawing T3 lowers accepted weight from 100% to 25%.](docs/media/delivery.gif)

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

## How long does it take to open a metric contract?

Both request paths used the same FastAPI build and SQLite data on one machine. Each contract had passed T3, so the service rechecked its evaluation evidence on read. The original path fetched the entire directory and work queue before the detail request. The new path reads the selected version in one request. The directory loads 24 entries at a time.

<p align="center">
  <picture>
    <source media="(max-width: 640px)" srcset="docs/media/contract-reads-mobile-en.svg" />
    <img src="docs/media/contract-reads-en.svg" width="100%" alt="Median loopback HTTP times fell from 32.7 to 10.1 ms for one contract, 132.8 to 10.1 ms for 100, 1,126.4 to 13.2 ms for 1,000 and 5,736.6 to 14.6 ms for 5,000." />
  </picture>
</p>

With 5,000 contracts, detail-request P50 dropped from **5,736.6 ms to 14.6 ms** and P95 from 6,707.9 ms to 20.3 ms. Over 20 pairs, the median ratio was **394×** at 5,000 contracts and **85×** at 1,000. These ratios apply to loopback HTTP reads. Page rendering and model inference are separate. Overview totals still check every active version.

A separate Chromium run with 1,000 metric contracts measured median click latency of **112 ms at 390 px and 115 ms at 1,440 px** for the new five-task detail view. On identical legacy six-task data, the new build opened details about 12–13× faster and returned to the list about 21–22× faster. Timing ends on the second animation frame callback after the target appears.

The change adds two indexes and reuses the existing tables and columns. Run `make benchmark-delivery` for up to 1,000 contracts. [5,000-contract commands, timing, browser results and upgrade checks](manual/05-performance.md#指标契约列表与详情)

## Develop and verify

FastAPI serves a static Next.js export and the API on one origin. SQLite stores versions, evaluation records and evidence references. Refresh locked dependencies with `make setup`. Use separate data and ports for development.

```sh
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev
```

- `make verify` runs backend, build, browser and recovery checks. [Prepare Chromium](manual/06-engineering.md#浏览器准备) before working offline.
- `make demos` records all six demonstrations. It requires FFmpeg and a Chinese font. Run it separately from verification because they share a build directory.

[Contributing](CONTRIBUTING.md) · [Development](DEVELOPMENT.md) · [Reproduce the captures](docs/demos.md) · [Project introduction](docs/project-intro.md) · [Security](SECURITY.md) · [Release checklist](docs/release-checklist.md)

**Release status**　Open-source preparation is in progress. Licensing, rights to redistribute recordings and a private security reporting channel remain unresolved.
