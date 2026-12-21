<p align="center">
  <img src="docs/media/cover.svg" width="100%" alt="FDG 企业级 FDE 治理工具。模型应用、RAG 和多智能体系统可以复用调优流程，各自保留不同的评测依据和可调对象。" />
</p>

<p align="center">
  <a href="docs/principles.md"><strong>为什么这样设计</strong></a>　·　
  <a href="docs/architecture.md">架构设计</a>　·　
  <a href="docs/demos.md">交互演示</a>　·　
  <a href="docs/first-run.md">上手体验</a>　·　
  <a href="docs/README.md">完整文档</a>　·　
  <a href="README.en.md">English</a>
</p>

# FDG · 企业级 FDE 治理工具

**同一个任务，今天由一个模型完成，明天可能需要检索、工具调用和多个 Agent 协作。项目的执行方式变了，团队怎样判断它有没有变好？**

FDG 面向驻场工程师（Forward-Deployed Engineer，FDE）团队，帮助他们在多个租户和目标系统之间治理 AI 项目的接入、评测、调优与交付。每次变更都要说清楚依据、权限、影响范围、验收标准和恢复方式。

## 为什么同一套架构能用于不同的 AI 项目

**按任务验收，按运行诊断，按权限变更。** 一项任务可以运行多次，一次运行可以包含多步。用任务衡量结果，用步骤定位偏差，再把改动限制在可以单独验证和恢复的对象上。

| 项目形态 | 可能的调优对象 | 验证改善要看什么 |
|---|---|---|
| 单模型应用 | 提示词、字段约束、模型版本 | 相同输入下的字段正确性与稳定性 |
| RAG | 过滤条件、召回数量、重排阈值 | 目标证据是否进入候选、是否被正确引用 |
| 工具型 Agent | 工具选择、参数、前置检查、重试 | 实际执行回执，越权与重复操作是否增加 |
| 多智能体协作 | 路由、任务分解、状态交接、停止条件 | 交接是否完整、最终任务是否完成、成本是否可控 |

项目接入时，适配器解释原始数据、工具和可调参数。治理层复用租户隔离、版本、评测、预算、审批和审计。只有输入输出也能先做端到端评测。内部归因需要轨迹，实际效果需要结果证据，改变线上行为还需要单独授权。

[阅读设计理念](docs/principles.md)　·　[看两套编排如何协作](docs/architecture.md)　·　[对照当前实现与接入边界](docs/runtime.md)

## 一次调优，先定义什么时候应该停

FDE 可以把调优过程本身编排成版本化流程。下面在规则搜索前加入证据覆盖率检查。最低覆盖率设为 90%，证据不足时暂停，保留待补证项。演示停在保存流程版本，未执行变更。

![在流程编辑器选择覆盖率节点，检查输入输出，设置百分之九十的最低覆盖率，校验并保存 v1](docs/media/workflow.gif)

**为什么先检查覆盖率？** 当系统丢失了最难判断的样本，剩余样本的通过率可能上升。FDG 的比较原则是先核对双方共同可判的任务，再单列新增、缺失和未知项。评测口径的变化也要写进报告。

## 企业交付中，还有四件事需要管住

### 01　复用项目方法，分别绑定租户和系统

租户决定数据和责任边界，目标系统决定实际接入点。模板可以复用，实例、身份、凭据和预算分别配置。下面在通用租户中绑定一个验证环境。

![创建通用租户，核对接入范围并绑定新的推理网关验证实例](docs/media/tenant.gif)

### 02　工具可以组合，依赖失效必须可见

FDE 把已授权能力组合成工具。停用一项依赖后，组合工具随即标记为不可用。相同原则适用于连接器、评测器和执行节点的设计。

![从三项本地能力创建组合工具，再停用依赖并核对状态](docs/media/tools.gif)

### 03　调优要有预算和停止条件

本地额度方案只有 5 次请求。8 条样本的计划未通过预检。将范围改为 4 条后预留额度，实际结算 2 次，剩余 3 次可用。

![额度不足触发重新预检，预留后按实结算并释放余额](docs/media/budget.gif)

### 04　受治理的 Agent 与协助 FDE 的 AI 分开授权

外部 AI 可以通过受限工具参与工作。这里仅授权读取汇总，随后撤销委托，核对原凭据失效及同一对象的审计记录。

![创建限时只读委托，撤销后复查工具目录和审计记录](docs/media/delegation.gif)

[逐步查看五组演示与录制方法](docs/demos.md)　·　[按角色完成第一次交付演练](docs/first-run.md)

## 接入一套新系统并复用调试经验

从「业务建模 → 调试此系统」进入，用自己的字段对齐业务编号、预期值和两版输出。逐笔查看修复、退化与缺证，沿用同一批基准继续调试。FDE 可把判断依据、方法和不适用条件保留为租户经验，其他系统引用时独立复验。这里执行离线对照，不调用生产系统。

[仓储系统示例、接入接口与经验复用](manual/open-debug.md)

## 在本机试用模型配置

管理员进入「模型与额度 → 添加方案」，可以手填、解析中文或 JSON，或让已登记的配置助手提出草稿。文本生成、图文理解和语音转写分别校验输入与协议。Token Plan 按方案独立记账。用[本机模拟网关和试判步骤](manual/01-data.md#本机演练模型配置)可以在没有供应商密钥的环境中走完整条流程。

## 在本机运行

准备 Python 3.12、Node.js 22.14+（22.x）、npm 和 Make。首次构建需要联网下载依赖。合成工作区无需模型密钥。请先确认演练目录尚未使用，端口空闲。命令仅对本次进程关闭正式回放通知，重用目录会接续上次进度。

```sh
FDG_DATA_DIR="$PWD/var/first-run" FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start
```

等终端显示 `FDG · http://127.0.0.1:8417` 后，打开[本机工作台](http://127.0.0.1:8417/)。若端口被占用，换用空闲的 `FDG_PORT` 后重新运行上面的命令，按终端显示的新地址访问。请在本机查看 `var/first-run/initial-accounts.txt` 中生成的初始密码。修改演练目录后，请到对应目录查找。使用 `admin` 管理租户和目标，`fde` 编排流程，`auditor` 核对审计记录。账号文件请勿共享。

按 Ctrl+C 停止。更新源码后，运行 `make setup` 按 `requirements-dev.lock` 和 `frontend/package-lock.json` 刷新依赖。离线运行需提前备齐依赖。本机 `make verify` 每次都会试启动 Chromium，缓存缺失时需联网安装。离线验证前请按[工程手册](manual/06-engineering.md#浏览器准备)准备同一份缓存。复用旧库前先备份，并按[升级与恢复演练](manual/replay-upgrade.md)验证合成样本。

| 想进一步了解 | 阅读入口 |
|---|---|
| 为什么这样拆分企业交付 | [产品理念](docs/principles.md) · [治理模型](docs/00-product-model.md) · [架构设计](docs/architecture.md) |
| 如何接入另一类项目 | [协议和微核](docs/01-protocol-and-orchestration.md) · [本体与图谱](docs/03-ontology-and-tools.md) · [扩展开发](docs/extensions.md) |
| 如何评测复杂 Agent | [变异点对比](docs/11-trajectory-diff.md) · [盲标与选样](docs/14-selection-and-blind-review.md) · [标注驱动评测](docs/13-annotation-evaluation.md) |
| 如何安全委托与交付 | [A2UI](docs/12-a2ui.md) · [角色与租户](docs/15-tenant-roles.md) · [分层验收](docs/07-acceptance.md) |
| 如何参与开源准备 | [贡献指南](CONTRIBUTING.md) · [安全报告](SECURITY.md) · [介绍与讲稿](docs/project-intro.md) · [发布清单](docs/release-checklist.md) |

```sh
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev  # 本机开发
make verify     # 运行工程验证
make demos      # 重新录制五组 GIF，需安装 FFmpeg 和简体中文字体
```

**当前范围**　本机版已提供租户与角色、工具依赖、流程版本、标注评测、受限规则搜索、隔离回放、AI 委托和审计。上表展示跨项目适配的设计方法。接入具体框架、自动修改模型或 Agent、生产执行和真实效果仍需逐项适配验证。项目处于开源准备阶段，许可证、录音分发范围与私密安全报告渠道待确认。
