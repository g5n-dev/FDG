# FDG 文档导航

[项目首页](../README.md) · [六组交互演示](demos.md) · [项目介绍与分享讲稿](project-intro.md)

**先读[产品设计理念](principles.md)**，了解为什么单模型、RAG、工具型 Agent 与多智能体项目能复用一套调优方法。接着看[治理架构](architecture.md)中的两条流程，区分项目如何运行和 FDE 如何验证变更。想动手可以直接进入[第一次交付演练](first-run.md)。

| 设计问题 | 建议阅读 |
|---|---|
| 怎样用北极星和护栏生成任务页面，核对业务结果 | [交付 DSL](delivery-dsl.md) · [示例定义](../examples/delivery.json) · [逐笔回执](../examples/outcomes.json) · [分角色操作](../manual/11-delivery.md) |
| 如何从任务结果追到一次运行的具体偏差 | [项目模型](00-product-model.md) · [轨迹对比](11-trajectory-diff.md) |
| 换掉智能体框架时哪些约束应当保留 | [协议与微核](01-protocol-and-orchestration.md) · [工具与本体](03-ontology-and-tools.md) |
| 如何用独立标注驱动评测和候选验收 | [选样](14-selection-and-blind-review.md) · [标注](13-annotation-evaluation.md) · [验收](07-acceptance.md) |
| 现有版本实际可以做什么 | [运行实现](runtime.md) · [可执行扩展示例](extensions.md) · [六组实录](demos.md) |

## 运行手册

以下路径使用本机运行版。新建数据库会准备合成工作区。每个演示项目在首次载入时创建数据。

| 我想… | 入口 | 需要核对的结果 |
|---|---|---|
| 从指标契约运行一轮评测 | [指标契约 DSL 与 FDE 评测](delivery-dsl.md) | 预览 T3，查首错和退化，核对全期分母，再独立验收 |
| 启动、换端口或保留已有工作区 | [安装、开发与连续验证](../manual/06-engineering.md) | 访问同源页面和 API，确认数据目录 |
| 接入新的业务系统 | [原站扫描与建模](../manual/site-scan.md) · [通用调试](../manual/open-debug.md) | 核对目标和授权范围，在同一批任务上检查逐笔修复与退化 |
| 核对运行当时可见的证据 | [导入、字段映射、图谱与工具](../manual/01-data.md) | 逐笔核对去重、可判分母与时点 |
| 为只读租户补充执行回执 | [独立结果授权](../manual/result-access.md) | 绑定、撤权与补证，不扩展内部轨迹权限 |
| 让多位专家独立判断 | [问卷、盲标、盲评及仲裁](../manual/02-reviews.md) | 核对发起范围、独立题面与冻结版本 |
| 将一项规则修改送去复验 | [规则、回放、审批与恢复](../manual/03-optimization.md) | 确认可改字段、候选分母、独立验收和恢复目标 |
| 找到自动任务为何停止 | [自动迭代与恢复](../manual/04-automation.md) | 从运行记录查到停止原因和未通过条件 |
| 排查一通电话中的异常 | [智能客服与质检](../manual/08-voice.md) · [语音意图和后续流程](../manual/09-voice-procedures.md) · [标注订阅与沙盒评测](../manual/10-replay.md) | 分清首响、逐轮响应、标注状态与业务回执 |
| 自己准备音频和转写 | [本机离线 ASR](../manual/voice-asr.md) · [双轮通话样例](../examples/voice-call.json) | 可选模型单独安装，人工核实说话人和文本 |
| 评测合成语音和行业 Agent | [语音与 Agent 评测](voice-agent-assessments.md) | 听评、证据标注、自动算子与分组统计 |
| 使用受限外部 AI | [现场操作与代理委托](../manual/07-operation.md) | 只执行明确授权的工具，界面可见范围服从后端权限 |
| 参与建设 | [贡献指南](../CONTRIBUTING.md) · [实现约定](../DEVELOPMENT.md) · [安全报告](../SECURITY.md) · [发布准备](release-checklist.md) | 准备可复现的合成数据，核对隐私和发布边界 |

## 设计书

下列 18 章记录模型、目标交互及评审条件。它们也包括尚待联调的方案。查实现时以[运行实现](runtime.md)、源码与同版本测试为准。

| 主题 | 章节 | 适合讨论的问题 |
|---|---|---|
| 业务抽象 | [00 AI 项目模型](00-product-model.md) · [09 服务旅程](09-service-journey.md) · [10 效率](10-efficiency.md) | 一笔服务、一个问题、一项调优，分别在什么条件下完成 |
| 调优过程 | [02 产品交互](02-product-and-interaction.md) · [06 流程指引](06-guided-operations.md) · [11 变异点](11-trajectory-diff.md) | 从业务异常进入证据、分歧点、改动与复验 |
| 扩展架构 | [01 协议与编排](01-protocol-and-orchestration.md) · [03 本体与图谱](03-ontology-and-tools.md) · [04 智能配置](04-smart-configuration.md) · [05 运行与验证](05-runtime-and-validation.md) | 哪些能力可替换，哪些权限与版本约束应由内核执行 |
| AI 交互与人工判断 | [12 A2UI](12-a2ui.md) · [13 标注驱动评测](13-annotation-evaluation.md) · [14 选样与盲评](14-selection-and-blind-review.md) | 面对不同数据和授权，界面如何变化，专家判断怎样被复用 |
| 身份与分发 | [15 租户和角色](15-tenant-roles.md) · [16 问卷分发](16-questionnaire-delivery.md) | 发起、领取、提交、裁决和冻结如何分权 |
| 验收与评审 | [07 分层验收](07-acceptance.md) · [08 设计评审](08-design-review.md) · [17 专项清单](17-review-coverage.md) | 原型演练、本地复验、外部集成和真实收益分别需要哪些证据 |

## 接口、样例和原型

- **交付定义**　将 [delivery.json](../examples/delivery.json) 导入「项目交付 → 新建指标契约 → 编辑 DSL」，校验后可预览每项任务的表单。启用演练后，在「按回执评测」中核对覆盖不足、护栏越线和独立复测三种判定。
- **可运行示例**　从[扩展开发](extensions.md)复制测试客户端示例，或按[语音操作手册](../manual/08-voice.md)使用 [voice-call.json](../examples/voice-call.json)。本机服务启动后可读取 [OpenAPI 定义](http://127.0.0.1:8417/api/openapi.json)。
- **设计用契约**　[服务契约](../examples/service-contract.yaml)、[业务本体](../examples/booking-ontology.yaml)、[工具集](../examples/booking-tools.yaml)、[优化流程](../examples/booking-optimization.flow.yaml)用于讨论跨行业抽象。运行版流程编辑器接受自己的版本化 JSON，完整 YAML 设计稿不能直接执行。
- **人工评测协议**　[角色](../examples/role-policy.yaml)、[选样](../examples/selection-policy.yaml)、[问卷](../examples/questionnaire-campaign.yaml)、[标注](../examples/annotation-contract.yaml)及 [A2UI 消息](../examples/a2ui-annotation.jsonl)展示预期的数据关系。可用界面组件及动作见[运行实现](runtime.md)。
- **历史原型**　[设计总览](../FDG-Design.html)、[流程演练](../prototype/index.html)、[选样](../prototype/annotation.html)、[独立盲标](../prototype/label.html)、[独立盲评](../prototype/review.html)、[终端预览](../prototype/preview.html)。下载后在本机打开 HTML。它们各自模拟数据，不连接运行版工作库。

## 验证记录怎样读

先查[验收口径](07-acceptance.md)，再对照[工程验证入口](../scripts/verify.py)与[专项复验器](../manual/intent-audit/verify_iteration.py)。工程测试数量、反例消除数、独立规则向量数和真实业务指标各有分母。性能数字也需携带测试环境，见[性能基准](../manual/05-performance.md)。

[历史验收记录](../manual/ACCEPTANCE.md)、[专项覆盖表](../manual/ac-map.md)、[可筛选审计](../manual/intent-audit/index.html)与[设计差距](../manual/intent-audit/README.md)只说明记录当时的版本。维护者还可以查看[逐模块清单](../manual/intent-audit/module-coverage.md)、[迭代记录](../manual/intent-audit/iteration-log.md)和[深度检测](../manual/intent-audit/depth.html)。后面三份材料中的运行日志与截图保存在本机 `artifacts/`，不随源代码分发。
