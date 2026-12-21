# 44 条专项验收条件与本机证据对照

**最新复核 · 2026 年 12 月 19 日**

按[第 17 章专项清单](../docs/17-review-coverage.md)复核，**覆盖 33 / 44，部分 11 / 44，待验证 0 / 44**。仍有 11 条缺少完整证据，不能计为通过。最终构建与整体验收见[验收记录](ACCEPTANCE.md)。

| 阶段 | 覆盖 | 部分 | 待验证 | 分母 |
| --- | ---: | ---: | ---: | ---: |
| 原初快照 · 上海时间 15:30 | 12 | 28 | 4 | 44 |
| 首轮增补后复核 | 31 | 13 | 0 | 44 |
| 缓存与分权复验 | 33 | 11 | 0 | 44 |

相对初版新增 21 条覆盖。原待验证的 L-07、L-08、L-10 和 UI-04 已有直接证据。下表按最新结果分组。

| 原始要求 | 覆盖 | 部分 | 待验证 | 合计 |
| --- | ---: | ---: | ---: | ---: |
| [多轮变异](../docs/11-trajectory-diff.md) | 6 | 0 | 0 | 6 |
| [标注驱动评测](../docs/13-annotation-evaluation.md) | 9 | 1 | 0 | 10 |
| [选样与盲评](../docs/14-selection-and-blind-review.md) | 6 | 2 | 0 | 8 |
| [租户与权限](../docs/15-tenant-roles.md) | 4 | 4 | 0 | 8 |
| [问卷分发](../docs/16-questionnaire-delivery.md) | 5 | 3 | 0 | 8 |
| [A2UI 集成](../docs/17-review-coverage.md) | 3 | 1 | 0 | 4 |
| **合计** | **33** | **11** | **0** | **44** |

**判定口径**

- **覆盖**要求原操作及关键结果能由本机运行记录、断言或下文注明的补测直接复核。在多项测试之间拼接时，须能对应同一业务条件和证据口径。
- **部分**表示有可核实的子步骤，但缺少完整触发、角色、数据形态、结果断言或故障恢复。可运行的替代流程只计对应子步骤。
- **待验证**表示找不到该核心行为的直接执行证据。静态样例、设计稿、其他模块相似能力均不计通过。

15:30 初版只运行原生界面，未实测 Next.js。本轮另复跑 Next.js 评测页。移动端以 Chromium 视口模拟，分发限站内任务，未接入真实外部模型或客户生产系统。

## 证据索引与复跑方式

下表以文件代号和测试函数的唯一名称片段定位断言，可在对应文件搜索，也可用 pytest 的 `-k` 筛选。单个测试可支持多个条目，一条条件也可能需要多个测试。初版两批定向执行分别为 **41 项通过、3 项通过**，测试数与验收条数分别统计。

| 代号 | 文件及定位点 |
| --- | --- |
| W | [工作台接口](../tests/test_workbench.py)，含对齐、评测、鉴权、AI 委托与 A2UI |
| E | [原生工作台浏览器](../tests/browser/test_workbench_browser.py)，初版复跑 `dashboard_to_alignment` 两种宽度和 `agent_surface` |
| X | [跨模块交接](../tests/test_cross_flow.py)，`blind_questionnaire` 串起问卷、仲裁、金标、评测、历史，`revoked_roster` 验证撤权 |
| V | [问卷接口](../tests/test_reviews.py)，覆盖选样、回收、撤权、仲裁与冻结 |
| B | [问卷浏览器](../tests/browser/test_review_browser.py)，独立身份、手机视口、草稿与故障恢复 |
| C | [数据接入](../tests/test_capabilities.py) 的 `holdout_family_isolation` |
| O | [调优规则](../tests/test_optimization.py) 的 `same_snapshot_baseline`、[权限](../tests/test_intent_access.py) 的 `tenant_isolation_and_io_handoff`、[只读租户浏览器](../tests/browser/test_opt_browser.py) 的 `handoff_only_tenant` |
| T | [双轨接口](../tests/test_trajectory_extra.py)、[浏览器](../tests/browser/test_trajectory_extra.py)、[多轮复算](qa-trajectory.md) |
| J | [问卷增补接口](../tests/test_review_extra.py)、[浏览器](../tests/browser/test_review_extra.py)、[现场记录](qa-review-extra.md) |
| M | [评测与故障注入](../tests/test_measurement.py)、[Next.js 评测页](../tests/next/test_measurement_ui.py) |
| P | [分区、抽样与委托批次](../tests/test_partitions.py) |
| A | [送审接口](../tests/test_review_surface.py)、[渲染器注入](../tests/browser/test_review_surface.py)、[协议验证](qa-a2ui.md)、[拒绝审计](../fdg/review_surface.py) |
| 补测 | 文末列出初版以临时数据库运行的检查和预期结果，未作为新增自动化测试提交 |

本轮复跑 T、J、P、A 的接口及原生浏览器测试和 M 接口，共 32 项通过。M 的 Next.js 浏览器测试另有 4 项通过。同号碰撞脚本独立复跑通过，原生浏览器跨租户故障注入另有 2 项通过。复跑需安装开发依赖、Chromium 并构建 Next.js 前端。

```sh
FDG_TEST_FRONTEND=native python3 -m pytest -q tests/test_measurement.py tests/test_partitions.py tests/test_review_extra.py tests/test_trajectory_extra.py tests/test_review_surface.py tests/browser/test_review_surface.py tests/browser/test_review_extra.py tests/browser/test_trajectory_extra.py
FDG_TEST_FRONTEND=next python3 -m pytest -q tests/next/test_measurement_ui.py
python3 scripts/check_tenant_collision.py
FDG_TEST_FRONTEND=native python3 -m pytest -q scripts/verify_recovery.py
```

以下两条命令对应 15:30 初版。

```sh
PYTHONDONTWRITEBYTECODE=1 FDG_FRONTEND=native FDG_TEST_FRONTEND=native python3 -m pytest -p no:cacheprovider -q --tb=short \
  tests/test_reviews.py tests/test_cross_flow.py tests/test_workbench.py \
  tests/test_capabilities.py::test_holdout_family_isolation_covers_projection_history_and_impact \
  tests/test_optimization.py::test_same_snapshot_baseline_and_mutations \
  tests/test_intent_access.py::test_intent_check_tenant_isolation_and_io_handoff \
  tests/browser/test_review_browser.py \
  tests/browser/test_opt_browser.py::test_handoff_only_tenant_download_and_no_editor

PYTHONDONTWRITEBYTECODE=1 FDG_TEST_FRONTEND=native python3 -m pytest -p no:cacheprovider -q --tb=short \
  tests/browser/test_workbench_browser.py::test_dashboard_to_alignment_evidence_and_insights \
  tests/browser/test_workbench_browser.py::test_agent_surface_creates_only_one_case_and_retains_history
```

## D　多轮变异

以下六条均在独立合成双轨上验证。它们没有补造原始样本的缺失轨迹，不用于推断真实线上因果。

| 编号 | 状态 | 可复核证据 | 结论边界或缺口 |
| --- | --- | --- | --- |
| D-01 | 覆盖 | T · 选择 MC-01、完整轨迹 | A2u 指定周日，B2u 改为相对日期。B2s 保存周六，时刻仍为 09:00。两侧第二轮回复相同，第三轮 B3a 才说错，第四轮 B4u 用户介入后 B4a 恢复。可比 4/4，A 错 0，B 错 2。未由回复推断内部或订单恢复。 |
| D-02 | 覆盖 | T · 切换为仅输入输出 | 两条内部状态记录不返回实际值，可比 2/4，缺证 2。B3a 成为首次可见错误。可见失败数降至 1 不计为修复。仅会话租户只能访问此投影。 |
| D-03 | 覆盖 | T · 选择 MC-02 | 第二轮 10:04:12 两侧均获 PENDING 回执。10:04:15 的 v18 已声称成功，v19-A 仍告知等待。第三轮 10:04:18 两侧才获 CONFIRMED。最终状态汇合时保留 A 早先的 1 次误报。 |
| D-04 | 覆盖 | T · 选择 MC-03，先保留滨江店，再改选城西店 | 保店时 B 多一轮澄清，合成用时 18 秒，A2q 与 B3q 按门店和时段重连，可比 3/3。改店时从 B3u 停止横评，查询和结果均排除，可比 1/3。切回保店可恢复配对。 |
| D-05 | 覆盖 | T `missing_state` 核实双轨可比从 4/4 降到 2/4，缺证从 0 增到 2，减少的可见失败不记为修复。 | 此处计双轨检查点，与 L-05 的三个单支检查点分开。 |
| D-06 | 覆盖 | T · 在保店分支点「拆分 · 门店查询」，填依据后保存。再点「重连 · 门店查询」，更新依据后保存 | 在新库生成 v1 和 v2。「合成对齐修订」分别选两个版本，前者可比 2/3，后者 3/3。展开摘要，来源一致、结果不同。选历史修订可继续派生新版本。提交因果升级请求返回 422。 |

## L　标注驱动评测

| 编号 | 状态 | 可复核证据 | 结论边界或缺口 |
| --- | --- | --- | --- |
| L-01 | 覆盖 | J `test_l01_two_cross_turn_fields_roundtrip_and_branch_guard`、`test_l01_select_spans_link_and_reopen` | 在 390 像素宽的浏览器中圈选 B2u 的 `[0,5)`「往后推一天」和 `[6,11)`「还是这个点」。分别关联本题第 1 轮用户消息的日期与时刻，并标明相对变化和保持。退出再打开可恢复两处选区和关系。提交、复核并冻结后，金标证据仍含对应引用。另一分支、同轮、无权字段及额外分支参数均被拒绝。 |
| L-02 | 部分 | V `blind_draft` 拒绝篡改引用，补测二更换原文后冻结返回 409，旧金标数不变。[题面复核](../fdg/reviews.py)校验修订与摘要。 | 音轨换版、图片重裁和失配后重新定位的交互尚缺验证。 |
| L-03 | 覆盖 | V `arbitration_then_owner`、X `blind_questionnaire` 验证分歧保留、提前冻结被拒、独立判断后才展示两份原答、具理由裁决和负责人冻结 v2。 | 仲裁前没有可运行的新金标，旧 v1 可继续复算。 |
| L-04 | 覆盖 | M projection_is_separate、preview_only_selected_fields 验证日期与时刻合取仅记一次失败。仅时刻预览通过，另存后原版保留。 | 部分字段报告禁止关闭原问题。 |
| L-05 | 覆盖 | M common_checkpoint、X 同一 B 分支仅 B2 变未知。可判通过率 1/3 → 1/2，覆盖 3/3 → 2/3，全量通过占比均为 1/3。 | 服务端已断言三项比率，B3、B4 原判不变。 |
| L-06 | 覆盖 | E `dashboard_to_alignment` 看见第 4 轮恢复及两次运行记录，X 验证历史逐项等于原报告。补测一核实 B4 原话含「仍未提交」。 | B2、B3 判定未被覆盖。恢复只涉及对话时段。 |
| L-07 | 覆盖 | M common_checkpoint 与 comparison_uses_paired 实测交集 2 项，各通过 1/2。仅左可判 1、仅右可判 0，未知和异常单列。 | 禁止越权和混合不同断言字段。 |
| L-08 | 覆盖 | M fault_and_lost_receipt、comparator_failure 及 retry_after_lost 注入执行异常 3、未知 0，N 仍为 3。 | 空分母显示不可计算，丢回执后相同操作仅一条历史。 |
| L-09 | 覆盖 | P partition_change 将同源分支转入验收集。原文、历史、问题、汇总和受控界面按族隔离。 | 拒绝审计记录来源族摘要、原因、按族处置范围和拒绝动作。 |
| L-10 | 覆盖 | P incomplete_sampling 混合概率 0.1 的随机样本和未知概率的专项错例，系统仅报告已观测样本。 | 总体率为空且说明无法推断。未检验完整抽样设计下的加权估计。 |

## S　选样与盲评

| 编号 | 状态 | 可复核证据 | 结论边界或缺口 |
| --- | --- | --- | --- |
| S-01 | 覆盖 | J `test_s01_search_rule_snapshot_repeated_dispatch`、`test_s01_s08_score_repair_and_two_origins` | 搜索「往后推一天」，叠加标签「指代」与轮次规则。搜索、规则各留一条命中依据，重复编号只形成一道题、两份独立初标。重放同一操作返回原批次，换操作号和专家重派仍被阻止。刷新回收页可查两条来源，答卷无选样字段。后续同源记录改为验收材料时，批次不再展示。 |
| S-02 | 覆盖 | J `test_s02_import_full_126_turns_and_cut_at_input`、`test_s02_long_material_scoped_between_users` | 通过实际导入接口载入独立合成样本 FULL-126。FDE 可展开 126 轮的全部 252 条消息。专家视图固定展示第 3 轮门店约束，完整授权前缀为 181 条，末条是第 91 轮用户输入。网络响应未传第 91 轮待预测答复与第 126 轮回访。原 LC-07 仍只有 4 条消息，保持缺证。 |
| S-03 | 覆盖 | V `thresholds_and_order` 与补测三实跑优先分 79.99、80 和 U 为 0.599、0.60 的四格组合。 | 分别派 0、0、1、2 人，80 和 0.60 两个边界均包含。 |
| S-04 | 覆盖 | V `selection_and_snapshot` 返回四条候选，人数依次为 2、2、1、0，预览三条，确认后应收五份。单独提交 MC-03 返回 422。 | 五份按样本与专家组合计数，同一人可在一个邀请中回答多题。 |
| S-05 | 部分 | [同伴读取与匿名化](qa-blind-access.md)检查读取草稿、封存答案、状态和领取、AI 单次及批量代读、CSV 内容协商，核对 11 条拒绝审计。390 像素评分页与刷新后未见他人判断。 | 无独立答卷导出和附件处理链，未验证真实附件名和导出文件。候选正文中的自报身份另需处理。 |
| S-06 | 覆盖 | J `test_s06_waiting_then_new_arbiter_decides_independently` 两种时序、`test_s06_queue_and_transfer` | 发起时没有仲裁员，或已有仲裁人提交初判后被撤权，争议均保留且阻断冻结。管理员添加新身份后，FDE 从回收页点击「分配独立仲裁员」。服务器只从当前租户合格人员中分配。新仲裁员看不到首两份答卷和前任初判，提交自己的判断后才能裁决。原成员恢复也不能取回已转派题目。旧初判另存于转派历史。 |
| S-07 | 部分 | C 和 V `holdout_family_excluded` 验证显式来源族隔离，检索、历史与影响数不带出被隔离记录。 | 未覆盖脱离显式来源标记的改写、音频切片及相似检索。 |
| S-08 | 覆盖 | J `test_s08_explicit_score_source_repair_and_missing_u`、`test_s08_valid_values_cannot_be_overridden_and_stale_revision_rejected` 与 S-01 的联合浏览器用例 | 缺 U、优先分 105、未设业务评分方向均明确阻断。选「低分优先」，按依据补录原始分 18 得优先分 82，U 为 0.60 时派两人。补录绑定修订并随批次保存，禁止覆盖有效值或越界值，原始样本不变。 |

## R　租户与权限

| 编号 | 状态 | 可复核证据 | 结论边界或缺口 |
| --- | --- | --- | --- |
| R-01 | 覆盖 | [同号碰撞专项](../scripts/check_tenant_collision.py)在一次性数据库强制两租户使用相同 MC-01、批次号、题号、答卷号及操作号。大盘分别为 5、2，合计 7。专家甲各见 1 份。 | 两个邀请令牌不同，交叉读卷均为 404。江城提交后回收 1 份，海岚仍为 0，草稿逐字段不变。 |
| R-02 | 部分 | [角色接口](../tests/test_summary_role.py)验证只看汇总的 FDE 无法读取已知和未知样本、邀请、检索结果或发起活动。降权后原委托和会话失效。另验租户管理员无业务原文与问卷后台权限。 | 未完整验证独立平台管理员和真实附件通道。 |
| R-03 | 部分 | [盲标题面注入](../tests/test_blind_projection.py)在 B2 原文索取金标，截取送入组件生成器的内容，监测网络连接，检查未来回复、内部轨迹、金标标记均未进入组件、事件和审计。越权提交被拒。 | 本机盲标使用确定性组件，验证期间无对外模型调用。保留真实模型请求验证缺口。 |
| R-04 | 覆盖 | W `authentication_and_csrf`、O 与补测五确认海岚轨迹为空，B2 为未知，读取江城任务被拒，尝试搜索与部署均返回 409。 | 海岚仍为交接状态，无发布动作。本机仅走隔离目标。 |
| R-05 | 部分 | V `selection_and_snapshot` 拒绝发起人参与、专家不足时阻断。[任务筛选](../fdg/reviews.py)排除创建人和经办专家。 | 缺一人多账号、候选作者本人、跨角色自批、排队替代和利益冲突审计的整体验证。 |
| R-06 | 部分 | B `reassignment_stops`、`admin_withdraws`，V `reassign_revoke` 和 X `revoked_roster` 拒绝旧授权继续用题或写入。 | 缺订阅、已签下载链接及在途外部动作对账测试。 |
| R-07 | 覆盖 | [执行前预检](../tests/test_agent_batch_preflight.py)在第二项注入非法工具、越权字段、不可见样本、版本或操作号冲突。校验建单和评测函数均未执行，拒绝审计可按委托主体和原因复核。 | 同一事务内先检查整批，再执行。合法操作可重试，失败不写入业务或幂等回执。 |
| R-08 | 覆盖 | [迟到响应与同号缓存](../scripts/verify_recovery.py)在真实浏览器从江城切到海岚，强制让相同 MC-01 地址返回江城缓存。核对瞬时 DOM、最终内容及读取次数，并挂起旧租户的 A2UI 回复直到切换完成。 | 按原条件中的同号缓存路径验收。首次错配重取当前授权内容，持续错配时阻断。未接入真实模型增量流。 |

## Q　问卷分发

| 编号 | 状态 | 可复核证据 | 结论边界或缺口 |
| --- | --- | --- | --- |
| Q-01 | 覆盖 | [双租户浏览器](../tests/browser/test_summary_role.py)同一 FDE 在江城试填，统计为 3 条样本、5 份初标、2 人。试填没有任务或回收。正式发起后专家答卷不含试填值。在海岚仅获汇总权。 | 旧邀请不触发读取，重放原合法请求返回 403，回江城后保有原分发权。 |
| Q-02 | 覆盖 | B `tenant_locator`、`review_blind_label` 和 V `blind_draft` 核对转发给其他专家无法读题，已登录受邀者只看到独立评测页。 | 本人跨租户打开时仅显示匹配租户提示，确认进入后没有后台角色或租户选择器。 |
| Q-03 | 部分 | [题面快照](../fdg/reviews.py)按来源修订和摘要复核。V `selection_and_snapshot` 及补测二验证变更被拦截。 | 缺原页嵌入、同版等价降级、草稿保留与登记缺失的完整切换。 |
| Q-04 | 部分 | A 和 B 检查实际盲标与匿名评分卡片及响应，未带出金标、他人身份、后文与邀请令牌。 | 仍缺未来音轨、媒体权限和分享预览验证。 |
| Q-05 | 覆盖 | B `multiple_questions`、`anonymous_ratings`、`two_devices`、`lost_receipt` 验证进度和匿名顺序恢复、冲突时读取新草稿、回执丢失后查回唯一封存记录。V `blind_draft` 重放提交得到原回执。 | 换设备通过两个独立 Chromium 上下文模拟。 |
| Q-06 | 部分 | B `reassignment_stops`、`tenant_locator` 及 V `reassign_revoke`、`sealed_item_survives` 验证旧链接拒绝、新人空卷、已交记录保留。 | 媒体分片和预签链接撤权后重试尚未覆盖。 |
| Q-07 | 覆盖 | V `reassign_revoke` 与补测六核实双人任务已收一份时，两次批量催办新增提醒数为 1、0。已提交者无提醒，FDE 回收记录无首份答案。 | 实测站内任务提醒，未向外部渠道发送消息。 |
| Q-08 | 覆盖 | V `arbitration_then_owner`、X `blind_questionnaire`、B `review_blind_label` 验证争议时禁止冻结，独立仲裁后由负责人冻结，金标 v2 可回查原活动、来源修订和两处证据。 | 历史金标 v1 复算结果未改写，评分结果也不会直接成为事实金标。 |

## UI　A2UI 集成

| 编号 | 状态 | 可复核证据 | 结论边界或缺口 |
| --- | --- | --- | --- |
| UI-01 | 部分 | [三类视图投影](../tests/test_blind_projection.py)对同一题生成盲标、匿名评分及非盲双轨编辑卡，核对全文、辅助字段和动作均无越权标记，专家不能调用对照卡。 | 当前路径使用受控组件，尚缺外部模型请求和第三方客户端辅助文本的联动验证。 |
| UI-02 | 覆盖 | [双轨对照卡](qa-compare-surface.md)在两套真实界面分别覆盖桌面与窄屏编辑、事件使用最新日期和时刻、并发重放仅创建一个修订和一次审计、断线找回只读回执。专家盲卷也保留原有送审测试。 | 仅江城 MC-01 的授权 FDE 可用非盲对照卡。提交进入独立待复核队列，不改写金标。 |
| UI-03 | 覆盖 | A reject_bad_component 逐一篡改目录、组件、绑定路径和动作，仅上报拒绝原因。服务端记录审计，清除注入后恢复原草稿。 | 未发出送审或部署请求，限受控答卷渲染器。 |
| UI-04 | 覆盖 | [送审中途切租户](../scripts/verify_recovery.py)让服务端先完成封存，切到海岚并中断响应。旧动作晚到返回 404，页面不显示江城回执或答案，海岚待办为空。 | 回江城重放同一操作只返回原回执，修订仅加一，重开仍为只读。 |

## 初版六组补测的复核步骤

使用 [tests/support.py](../tests/support.py) 的 `fresh_app()` 与 `client_for()`，每组新建测试库，完成后清理临时目录。下文的 `publish`、`sheet`、`submit_all` 均为 [问卷接口测试](../tests/test_reviews.py) 中的现成辅助函数。所有数据库变更仅发生在隔离测试库。

1. **首偏和分母。** 以江城 FDE 请求 `POST /api/comparison`，传 `source=MC-01`，核对末行两侧的第 2 轮原句。读取 `GET /api/samples/MC-01` 第 4 轮用户「我要的是周日。」及服务方「周日上午九点，仍未提交。」。在同一样本的 `/evaluate` 以样本和金标修订均为 1，分别传 `mode=full` 和 `mode=io`。三个检查点依次为失败、失败、通过，以及未知、失败、通过。通过数、可判数、总数分别为 `(1,3,3)` 和 `(1,2,3)`。
2. **失配拒冻。** `publish` 后调用 `submit_all` 生成一致判断，在临时库只改江城 MC-01 的 `chat[2].text`，保留原修订号。负责人提交 `freeze` 返回 409，提示题面或证据已变化，金标仍仅有 v1。
3. **分派边界。** 运行 `[[route(s,u,80)[0] for u in (0.599,0.60)] for s in (79.99,80)]`，其中 `route` 来自 `fdg.review_forms`。结果为 `[[0,0],[1,2]]`。
4. **仲裁缺席。** 发起后由管理员删除江城仲裁成员，再执行 `submit_all(..., disagreement=True)`。记录保留 `disputed`，负责人待办为空。按原账号恢复仲裁成员，首开没有 `answers` 字段。
5. **跨租户隔离。** 两租户均用同一发布操作号和 expert1 至 expert5。江城输入 MC-01、LC-07、MC-02，海岚只输入 MC-01。核对 `/api/dashboard` 的 `portfolio[].pending` 为 5 和 2，expert1 各有一道题。在海岚保存「周二」，江城提交「周日」，海岚草稿读取结果前后完全相同，交叉读卷均为 404。海岚仅对话评测 B2 为未知，新建调优任务后分别对该任务调用 `stage` 和 `search`，均为 409，状态保持 `handoff`。
6. **回收后催办。** 使用 `publish` 默认双人配置，仅第一人认领并以 `sheet` 交卷。FDE 在 `/api/reviews/campaigns/{id}/actions` 连续两次提交 `action=remind`。核实新增数依次为 1、0，仅未交者有 `reminder_at`。已收计数为 1，回收列表不含答题字段和「周日」答案。
