# FDE 仅汇总权限专项验收

测试使用本机隔离的 SQLite 数据库和 Chromium。未更改演练账户的默认分配，未发送外部邀请。

## 角色和操作

租户管理员在「租户与成员」中找到本租户的 FDE，选择「设为仅汇总」并核对租户和账号。也可在添加成员时直接授予「FDE · 仅汇总」。恢复完整权限需要管理员再次明确确认。调整权限会撤销该人在当前租户的会话与 AI 委托，恢复权限也不会恢复旧密钥。其他租户的授权保持独立。

仅汇总成员进入「问卷汇总」，业务数据限活动数、待收初标、已交初标和待裁决样本数。初标按题目与专家的指派关系计数。服务端不接受任何筛选条件，涉及已隔离样本家族的整批活动不进入统计。账号操作与合法租户切换仍可用。独立的客户反馈链接使用自身令牌授权。

回到页面时会重新读取，也可点击「刷新汇总」。读取时间是浏览器收到最近一次有效结果的本地时间。超过 15 秒未收到响应、字段不全或活动数为零却有工作量时，页面清除旧数字并提供「重新读取汇总」。键盘用户可按回车重试。

待收和待裁决均为零时，仍可能存在退回补证或待复核的题。仅汇总角色看不到这些题的内容、数量和退回原因。活动发起人可在大盘核对缺证数量，再进入「回收与质检」。[跨角色复验](../tests/browser/test_review_summary_resume.py)覆盖两份相互冲突的答卷、仲裁退回、超时恢复和换租户。

## 证据

| 条目 | 结果 | 可复查的动作与断言 |
| --- | --- | --- |
| Q-01 | 覆盖 | [浏览器测试](../tests/browser/test_summary_role.py)中管理员将海岚改为仅汇总。同一 FDE 在江城看到 3 条样本、5 份初标、2 位专家。试填时活动列表和专家任务箱均为空。确认后已交为 0，发送内容和真实专家题面均无试填值。切至海岚后，样本、分发和旧邀请地址回到汇总页，没有发出定位或取题请求。使用海岚有效会话重放江城分发请求返回 403，切回江城仍可读取原活动。 |
| R-02 | 部分 | [接口测试](../tests/test_summary_role.py)验证同号样本、已知及未知邀请、检索计数、问卷发起等请求返回相同拒绝内容。未授权租户和不存在的租户无法区分。真实非空汇总只含 4 个字段，隔离后整批移出。旧会话与委托失效，江城大盘排除海岚。额外检查所有已注册 FastAPI 业务路由均默认拒绝仅汇总角色。独立平台管理员与真实附件下载尚无端到端证据。 |

## 复跑

从仓库根目录执行。Next.js 需要先完成前端构建。

```sh
python3 -m pytest -q tests/test_summary_role.py
FDG_TEST_FRONTEND=native python3 -m pytest -q tests/browser/test_summary_role.py
npm --prefix frontend run build
FDG_TEST_FRONTEND=next python3 -m pytest -q tests/browser/test_summary_role.py
```

本次专项接口 4 条通过。浏览器同一用例在原生和 Next.js 两个入口各通过 1 次。首次运行未出现失败。

## 扩大回归与兼容性说明

相关后端回归 85 条通过，包含上述 4 条。原生入口执行本专项和 [旧版工作台测试](../tests/browser/test_workbench_browser.py)共 8 条通过。类型检查、前端 lint 及修改范围内的 Ruff 检查通过。

额外将旧版工作台整文件与本专项一起强制运行在 Next.js，结果为 3 条通过、5 条失败。通过项包括本专项及标准验收指定的授权、租户管理两项。这次额外试跑暴露了以下旧界面断言与新版页面的差异，未修改代码或放宽断言。

- 旧版辅助函数 `go()` 在样本详情页查找精确标题「数据与变异点」。新版仅在列表使用此标题，详情页使用样本名称。影响桌面和手机各一次的 `test_dashboard_to_alignment_evidence_and_insights`，以及 `test_dimension_preview_is_not_counted_until_persisted` 和 `test_customer_minimal_feedback_followup_without_backoffice`。
- `test_agent_surface_creates_only_one_case_and_retains_history` 期望「找不到该问题单」。新版显示「未找到问题单，或当前工作区无权查看。」。

[标准验收脚本](../scripts/verify.py)将以上五项安排在原生入口，Next.js 使用相应的[证据页](../tests/next/test_evidence.py)、[评测](../tests/next/test_measurement_ui.py)和[问题跟进](../tests/next/test_followup.py)专项。

按标准分组重跑上述三个 Next.js 专项、两条共享管理用例及本专项，12 条全部通过。不同轮次重叠的测试不累加为独立覆盖数。
