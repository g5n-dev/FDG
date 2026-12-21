# 问卷专项验收补测

**2026 年 12 月 19 日 · 本机 SQLite、原生前端与 Chromium**

本轮核对五条专项要求。每条均有接口和浏览器证据，判定为本机范围内覆盖。首次新增接口测试 5 项通过，首次新增浏览器测试 4 项通过。加入仲裁中途撤权、已有效分数保护和旧批次兼容后，合并回归 **40 项通过，用时 35.24 秒**。新增接口占 8 项，新增浏览器占 4 项，原有问卷及交接接口占 18 项，轮询查询占 1 项，原有原生浏览器占 9 项。Ruff 首次报告测试中三处同行语句，格式化后复查通过，两个服务端文件也通过 mypy。未观察到测试断言失败。

| 原编号 | 接口与浏览器证据 | 现场复核结果 |
| --- | --- | --- |
| S-01 | `test_s01_search_rule_snapshot_repeated_dispatch`、`test_s01_s08_score_repair_and_two_origins` | 搜索「往后推一天」，叠加标签「指代」与轮次规则。搜索、规则各留一条命中依据，重复编号只形成一道题、两份独立初标。重放同一操作返回原批次，换操作号和专家重派仍被阻止。刷新回收页可查两条来源，答卷无选样字段。后续同源记录改为验收材料时，批次不再展示。 |
| S-02 | `test_s02_import_full_126_turns_and_cut_at_input`、`test_s02_long_material_scoped_between_users` | 通过实际导入接口载入独立合成样本 FULL-126。FDE 可展开 126 轮的全部 252 条消息。专家视图固定展示第 3 轮门店约束，完整授权前缀为 181 条，末条是第 91 轮用户输入。网络响应未传第 91 轮待预测答复与第 126 轮回访。原 LC-07 仍只有 4 条消息，保持缺证。 |
| S-06 | `test_s06_waiting_then_new_arbiter_decides_independently` 两种时序、`test_s06_queue_and_transfer` | 发起时没有仲裁员，或已有仲裁人提交初判后被撤权，争议均保留且阻断冻结。管理员添加新身份后，FDE 从回收页点击「分配独立仲裁员」。服务器只从当前租户合格人员中分配。新仲裁员看不到首两份答卷和前任初判，提交自己的判断后才能裁决。原成员恢复也不能取回已转派题目。旧初判另存于转派历史。 |
| S-08 | `test_s08_explicit_score_source_repair_and_missing_u`、`test_s08_valid_values_cannot_be_overridden_and_stale_revision_rejected` 与 S-01 的联合浏览器用例 | 缺 U、优先分 105、未设业务评分方向均明确阻断。选「低分优先」，按依据补录原始分 18 得优先分 82，U 为 0.60 时派两人。补录绑定修订并随批次保存，禁止覆盖有效值或越界值，原始样本不变。 |
| L-01 | `test_l01_two_cross_turn_fields_roundtrip_and_branch_guard`、`test_l01_select_spans_link_and_reopen` | 在 390 像素宽的浏览器中圈选 B2u 的 `[0,5)`「往后推一天」和 `[6,11)`「还是这个点」。分别关联本题第 1 轮用户消息的日期与时刻，并标明相对变化和保持。退出再打开可恢复两处选区和关系。提交、复核并冻结后，金标证据仍含对应引用。另一分支、同轮、无权字段及额外分支参数均被拒绝。 |

## 可复跑命令

在项目根目录执行。测试进程仅使用临时数据库和本机回环地址。

```sh
FDG_TEST_FRONTEND=native python3 -m pytest -q --tb=short \
  tests/test_review_extra.py tests/test_reviews.py tests/test_cross_flow.py \
  tests/test_performance.py::test_review_poll_only_loads_the_selected_sample_and_checks_siblings \
  tests/browser/test_review_extra.py tests/browser/test_review_browser.py
python3 -m ruff check fdg/review_forms.py fdg/reviews.py tests/test_review_extra.py tests/browser/test_review_extra.py
python3 -m mypy fdg/review_forms.py fdg/reviews.py --ignore-missing-imports
```

[新增接口测试](../tests/test_review_extra.py)针对真实登录会话和 SQLite 校验业务规则。[新增浏览器测试](../tests/browser/test_review_extra.py)操作原生问卷与受邀者页面。历史兼容测试使用缺少补充来源记录的已发问卷，验证仍可查阅批次、提交和进入复核。

## 适用范围

- 检索按关键词与标签、轮次规则取交集，针对同租户、同样本、同修订、同标注目标去重。不同编号指向同一现实事项时仍需上游给出一致实体标识。本轮未验证跨编号语义去重。
- 长对话检查依赖新的完整样本。没有获得原 LC-07 的缺失消息，不能将其当作完整记录。
- 业务评分缺失时可做本批次有依据的补录，重新筛选会清除尚未发布的补录。新规则使用 0 至 100 量纲，低分优先时以 100 减原始分。未连接真实业务评分接口。
- 跨轮引用限定在同一题面快照内，绑定消息、字段和语义关系。关系由专家填写，服务端验证范围与字段，不替专家断定语义正确。
- 本报告不包含 Next.js 整体回归、实体设备、外部投递或客户生产数据。主验收表由汇总人结合其他模块证据维护。

