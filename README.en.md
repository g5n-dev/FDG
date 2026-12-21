# FDG · Enterprise Governance for FDE Teams

[中文首页](README.md) · [Design principles](docs/principles.md) · [Architecture](docs/architecture.md) · [Walkthrough](docs/first-run.md) · [Contributing](CONTRIBUTING.md)

**What should stay the same when a single model becomes a retrieval pipeline and then a team of agents?**

The task, the acceptance criteria, and the responsibility for the outcome can stay the same. The execution path, available evidence, and safe changes can all differ. FDG helps forward-deployed engineers (FDEs) manage those differences across tenants and target systems.

## One task, multiple runs, different ways to improve

A task is the unit of acceptance. A run is the unit of diagnosis. A change should be small enough to verify and reverse independently.

| Project | Evidence to collect | A possible change |
|---|---|---|
| Model application | Input, field-level labels, output, model version | One prompt clause or schema constraint |
| Retrieval-augmented generation | Index snapshot, candidates, ranking, citations | Retrieval filter or ranking threshold |
| Tool-using agent | Arguments, permission checks, receipts, resulting state | Call precondition or retry policy |
| Multi-agent system | Delegation, shared state, handoffs, final artifact | Routing rule or handoff contract |

The architecture separates how the project runs from how the FDE team evaluates and approves changes. Project adapters describe observations, evaluators, and permitted actions. Common controls cover identity, tenant isolation, versions, cost, approval, and audit history. Input and output alone can support end-to-end evaluation. Internal attribution needs additional evidence. Live changes require explicit authorization from the target system.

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

[Implementation guide](docs/runtime.md) · [Extension guide](docs/extensions.md) · [Security](SECURITY.md) · [Release checklist](docs/release-checklist.md)
