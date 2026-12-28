# FDG · Annotation, evaluation and tuning for AI systems

**Which tasks got better after the model change? Which got worse?** FDG helps forward-deployed engineers (FDEs) compare versions on shared tasks, trace regressions to conversation turns and tool calls, and turn acceptance criteria into repeatable workflows.

[Run locally](#run-locally) · [Watch the demos](docs/demos.md) · [Schedule evaluations](docs/voice-agent-assessments.md#自动评测编排) · [Add a metric](docs/voice-agent-assessments.md#注册评测算子) · [Architecture](docs/architecture.md) · [中文首页](README.md)

## The new voice starts 160 ms sooner. Would you switch?

On eight synthetic Chinese prompts, time to first audio drops from 480 to 320 ms and human likeness rises from 3 to 4.25 out of 5. **Pronunciation accuracy falls from 4.75 to 4.25.** Filter for changed metrics to see where another listening pass would help.

![Paired TTS comparison. Circles mark the baseline and diamonds the candidate. Naturalness, human likeness and latency improve while pronunciation declines.](docs/media/tts-comparison.png)

These are illustrative ratings. Each metric uses only inputs that both versions can score. The report shows missing evidence separately. [See the scoring rules](docs/voice-agent-assessments.md#指标口径).

## “Wait, I meant Saturday afternoon.”

The agent is confirming a Friday booking when the caller interrupts. Three questions need different evidence.

- **How quickly did the agent stop?** The caller starts at 4.850 s and the agent stops at 5.150 s, a delay of 300 ms.
- **Did it understand the correction?** Link turn 3 to turn 2, label the caller’s intent, and check whether the agent confirms Saturday in turn 4.
- **Did the booking change?** Compare the expected date with the recorded outcome. A missing receipt leaves the result unknown. Compare success across all eligible tasks and the subset with interruptions.

![The annotation workspace highlights both turns, the interruption, five rating dimensions and progress through the queue.](docs/media/agent-annotation.png)

In a [review queue](docs/voice-agent-assessments.md#连续标注), focus the rating panel and use `1–5` to score, `0` to skip and `Ctrl/⌘ + Enter` to save and advance. Saved labels link back to the evidence.

## Run the comparison again on the next batch

In a fully connected voice project, configure each side independently, preview the shared tasks and [schedule the comparison](docs/voice-agent-assessments.md#自动评测编排). Saved runs retain their results and annotation revisions as reviewers make changes.

| Question | What to compare |
|---|---|
| Can an in-house model replace a vendor? | Select internal samples by model, language and time window. Pair [imported outcomes](docs/voice-agent-assessments.md#外部数据示例) by shared task namespace and ID. Summary-only sources support aggregate comparisons with matching definitions. |
| Does a voice agent finish tasks reliably? | Import [τ-Voice results and traces](docs/voice-agent-assessments.md#τ-voice-端到端评测) to compute task success, repeated-trial reliability and full-duplex timing offline. |
| Where did performance change? | [Separate turn, conversation and task metrics](docs/voice-agent-assessments.md#分层评测配置与批次对比). Check tool arguments in customer service, missed violations in quality assurance or skipped coaching objectives. Register versioned [adapters](docs/voice-agent-assessments.md#注册数据适配器) and [evaluators](docs/voice-agent-assessments.md#注册评测算子). |
| What can reviewers see? | Assign [blind questionnaires](manual/02-reviews.md) to named accounts. [Voice evaluation summaries](docs/voice-agent-assessments.md#报告交付) omit audio, transcripts and individual annotations. |

## Track a contract through acceptance

Open **工作台 → 项目交付** to register a customer, project, contract period and measurable requirements. Edit the six suggested tasks, owners, reviewers, deadlines and weights before activating the contract. Submission count, independently accepted weight and full-period metrics are tracked separately. Withdrawing a receipt reopens dependent work. The [delivery guide in Chinese](manual/11-delivery.md) covers revisions, follow-ups and external sign-off references. FDG does not sign documents or deploy policies.

## Find the next cases to review

The FDE dashboard shows four samples in the current tenant and five across both authorized tenants. Select a group to inspect its distribution and open the records. Roles and grants determine which actions and data are visible.

![FDE dashboard showing the current tenant, comparison across authorized tenants and the distribution of sample priority scores.](docs/media/dashboard.png)

## One task, multiple runs, different ways to improve

A task is the unit of acceptance. A run is the unit of diagnosis. A change should be small enough to verify and reverse independently.

| Project | Evidence to collect | A possible change |
|---|---|---|
| Model application | Input, field-level labels, output, model version | One prompt clause or schema constraint |
| Retrieval-augmented generation | Index snapshot, candidates, ranking, citations | Retrieval filter or ranking threshold |
| Tool-using agent | Arguments, permission checks, receipts, resulting state | Call precondition or retry policy |
| Multi-agent system | Delegation, shared state, handoffs, final artifact | Routing rule or handoff contract |

The architecture separates how the project runs from how the FDE team evaluates and approves changes. Project adapters describe observations, evaluators, and permitted actions. Common controls cover identity, tenant isolation, versions, cost, approval, and audit history. Input and output alone can support end-to-end evaluation. Internal attribution needs additional evidence. Live changes require explicit authorization from the target system.

## Inspect a tool before using it

Administrators and FDEs can inspect OpenAPI, MCP and FDG catalogs under **数据接入与工具 → 工具连接器**. Administrators manage target instances. [Registered connectors](docs/extensions.md) start disabled. Once enabled, FDEs can try a local snapshot. The MCP example below has yet to be verified against a live service.

![The connector screen pairs the selected catalog with its JSON. The table shows the registered operation, target and local snapshot status.](docs/media/connectors.png)

[Read-only site modeling](manual/site-scan.md) is available separately for authorized systems.

## Watch a workflow take shape

A higher score can conceal a loss of evidence. Here an FDE inserts a 90% evidence coverage requirement before a rule search, checks the workflow, and saves version 1. No run or deployment is triggered.

![Insert an evidence coverage check, configure its threshold, validate the workflow, and save a version](docs/media/workflow.gif)

Explore [tenant and target binding](docs/media/tenant.gif), [tool dependencies](docs/media/tools.gif), [budget checks and settlement](docs/media/budget.gif), and [limited AI delegation and revocation](docs/media/delegation.gif). All five recordings use disposable local workspaces. The interface and detailed design notes are currently in Simplified Chinese.

## Run locally

Use Python 3.12, Node.js 22.14 or later in the 22.x series, npm, and Make. The initial installation downloads dependencies. Start with an unused directory and a free port. Reusing this directory resumes the exercise. The command disables live replay notifications for this process only.

```sh
FDG_DATA_DIR="$PWD/var/first-run" FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start
```

Wait for `FDG · http://127.0.0.1:8417` in the terminal before opening the [local workspace](http://127.0.0.1:8417/). If the port is busy, choose a free `FDG_PORT`, rerun the command above and use the new address printed by FDG. Read the generated passwords from `var/first-run/initial-accounts.txt`. If you changed the demo directory, look for `initial-accounts.txt` there. Keep this file private. Use `admin` for tenant and target bindings, `fde` for tools and workflows, and `auditor` for independent review. No model key is required for the built-in exercises.

Stop with Ctrl+C. After pulling changes, run `make setup` to refresh dependencies from `requirements-dev.lock` and `frontend/package-lock.json`. Offline use requires cached dependencies. Back up any existing workspace and run the [synthetic upgrade and recovery exercise](manual/replay-upgrade.md) before reusing it.

Run `make verify` for engineering checks. Each local run launches a headless Chromium instance during setup. A missing browser cache requires a download. Before working offline, run `.venv/bin/python -m playwright install chromium --only-shell` after `make setup` and keep the same browser cache for verification. With FFmpeg and a Simplified Chinese font installed, `make demos` regenerates the [five browser recordings](docs/demos.md).

## Scope

The local build supports tenant and role controls, registered tools, versioned workflows, human review, bounded rule search, sandbox replay, model budgets, delegated tools, and auditing. The table describes how to adapt this design to other projects. Each target still needs compatible adapters, task-specific evaluators, and authorized execution interfaces. General-purpose autonomous optimization of arbitrary agent frameworks is a design goal.

FDG is being prepared for open-source distribution. Project licensing, redistribution rights for the included audio samples, and a private security reporting channel remain pending.

[Walkthrough](docs/first-run.md) · [Design principles](docs/principles.md) · [Contributing](CONTRIBUTING.md) · [Implementation guide](docs/runtime.md) · [Extension guide](docs/extensions.md) · [Security](SECURITY.md) · [Release checklist](docs/release-checklist.md)
