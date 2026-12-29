# 参与 FDG

FDG 的一项改动，最好能用一笔业务请求说明白。比如客户说“往后推一天，还是这个点”，系统应该把周六改成周日，保留上午九点，并遵守后面那句“别提交”。如果只能看到对话，就把内部状态记为未知。

欢迎用合成数据补充这类反例、改进交互、修正文档或实现新的能力。涉及权限、凭据、盲评泄露和越权写入的问题，请按[安全报告指引](SECURITY.md)私下反馈。

## 第一次运行

在项目根目录准备 Python 3.12、Node.js 22.14 或更新的 22.x 版本、npm 和 Make。以下命令使用 POSIX shell。首次安装需要下载依赖。

```sh
make setup PYTHON=python3.12
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev
```

请先确认目录未被占用，端口空闲。命令仅对开发进程关闭正式回放通知。离线演练需事先备齐依赖。升级前先备份，再用[临时库验证升级与恢复](manual/replay-upgrade.md)。

`make setup` 根据 `requirements-dev.lock` 安装 Python 依赖，按 `frontend/package-lock.json` 安装 TypeScript、类型声明和 ESLint。即使终端设置了 `NODE_ENV=production` 或 npm 默认省略开发依赖，构建源码仍需要这些工具。安装规则更新后，先停止开发进程，再运行一次 `make setup`，等待依赖刷新后启动。

启动器先检查目录和两个端口，再等待 API 健康检查通过。若 30 秒内仍未就绪，启动器停止服务并退出。请先查看 API 日志，核对目录类型、读写权限和端口，修正后原样重跑。不要删除已有数据目录。

等终端显示开发地址后打开[开发界面](http://127.0.0.1:3001/)。在本机私下查看 `var/contributor/initial-accounts.txt`，使用 `fde` 登录。API 在 [8418 端口](http://127.0.0.1:8418/api/health)，返回 `status=ok` 表示服务能访问数据库。按 Ctrl+C 停止两个进程。若只想运行编译版，见[启动手册](manual/06-engineering.md)。

**隔离开发数据。** 保持独立的 `FDG_DATA_DIR`，不要把开发服务器指向日常工作库。开发界面与运行界面都用浏览器 Cookie，建议使用不同浏览器配置文件，以免同主机的会话相互影响。

## 从哪里改起

| 想验证的事情 | 代码入口 | 可复用的测试 |
|---|---|---|
| 回复当时是否有证据 | [数据对齐](fdg/cap_alignment.py)、[来源与能力](fdg/capabilities.py) | [隔离实例与事件](tests/test_source_scope_closure.py) |
| 选中的是哪道题，谁能看到答案 | [问卷与仲裁](fdg/reviews.py)、[发起页](web/reviews.js) | [选样边界](tests/browser/test_review_selection.py)、[留出隔离](tests/test_review_partition.py) |
| 候选是否解决原始问题 | [快照与回放](fdg/opt_runner.py)、[隔离目标](fdg/opt_target.py) | [目标绑定](tests/test_objective_closure.py)、[实验结论](tests/test_experiment_closure.py) |
| 一通电话的第二个诉求是否被漏掉 | [通话导入](fdg/voice_calls.py)、[质检](fdg/voice_quality.py) | [多诉求回归](tests/test_voice_requests_closure.py) |
| 外部 AI 重试后还能读哪些数据 | [代理接口](fdg/assistant_api.py)、[身份校验](fdg/core.py) | [委托回放](tests/test_agent_replay_closure.py) |

页面由 [React 工作区](frontend/components/Workbench.tsx)组织，部分模块通过 [ModulePage](frontend/components/ModulePage.tsx)加载 `web/` 中的界面。改动共享模块时检查主界面与兼容界面。提议修改协议时，附一份能被当前运行版接受的输入，以及旧版本遇到新字段时的行为。

## 验证一笔改动

只修改对话建模时，可先在项目根目录用 Node.js 运行 `node --test frontend/scripts/test-model-draft.mjs`。该入口只需要测试脚本和 `web/model-draft.js`，不需要录音、企业连接或前端依赖。它覆盖本地调整与模拟回读，页面和真实存储仍需另行验证。

1. **先复现。** 用[临时应用和测试客户端](tests/support.py)创建最小样本。写清角色、租户、来源、事件顺序、原始失败和预期断言。不要导入客户数据库。
2. **加对照。** 例如“迟到回执不能支持当时的成功承诺”，还应验证“及时且获授权的回执可以支持该承诺”。涉及写入时检查重试只产生一次副作用，涉及撤权时检查旧页面、旧链接和重放。
3. **验证用户看到的结果。** 从入口走到最终回执。对照预览、数据库记录和重新打开后的状态。界面变更建议覆盖 390 和 1440 像素宽度，保留键盘可达性与失败提示。
4. **说明局限。** 标注运行环境与证据类型。演示通过、离线评测和客户现场收益需要分开记录。已知反例消失后，还要验证正确请求仍能完成。

快速迭代可单独运行相关测试。以下示例在子 Shell 内清空投递配置，并为后端与浏览器分别指定临时数据目录。整段执行，任一步失败即停止。退出时只清理空目录，发现意外写入时保留现场供本机排查。

```sh
(
  set -eu
  checks=$(mktemp -d "${TMPDIR:-/tmp}/fdg-check.XXXXXXXX")
  trap 'rmdir "$checks" || echo "临时目录未清空，请核查 $checks" >&2' EXIT
  export FDG_REPLAY_CHANNELS_FILE=""
  FDG_DATA_DIR="$checks/backend" .venv/bin/python -m pytest -q tests/test_objective_closure.py tests/test_review_partition.py
  .venv/bin/python -m playwright install chromium --only-shell
  FDG_VERIFY_BUILD=1 npm --prefix frontend run build
  FDG_DATA_DIR="$checks/browser" FDG_VERIFY_BUILD=1 FDG_TEST_FRONTEND=next .venv/bin/python -m pytest -q tests/browser/test_review_selection.py
)
```

准备提交时运行 `make verify`。本机会复用当前浏览器缓存并试启动 Chromium，缺失时需要下载。更换用户或迁移缓存后，请先核对[浏览器准备步骤](manual/06-engineering.md#浏览器准备)。验证会单独构建 `frontend/out-verify`，运行静态检查、后端用例、浏览器测试、恢复演练与压测。查看 `artifacts/verify/summary.json` 中的状态和失败步骤。后端覆盖率门槛为 90%，未执行的业务验收仍需单独列出。若启用[本机离线转写](manual/voice-asr.md)，另跑 `make verify-voice-asr`。默认回归不要求安装语音模型。

[持续集成](.github/workflows/fdg-verify.yml)在 Ubuntu 上使用 Python 3.12 和 Node.js 22，运行 `make verify VERIFY_SETUP=ci`。验收从 `make setup` 开始，随后通过 Playwright 的 `--with-deps` 准备 Chromium 和系统依赖。本机运行 `make verify` 时，浏览器准备步骤仅安装浏览器，Linux 若缺少系统库，请按环境管理要求提前准备。安装失败也会在本轮摘要中标明失败步骤。CI 使用运行器的独立报告目录，本机查看上述摘要。

## 描述变更

请从最新的 `origin/main` 新建工作分支，推送该分支后向 `main` 发起 PR。合并前需与主线同步，并通过 GitHub Actions 的 `verify` 检查。该规则也适用于管理员。`main` 禁止直接推送、强制推送和删除。

建议在合并请求中填写下列内容。小修只需说明改动与核对方法。

| 项目 | 示例 |
|---|---|
| 用户任务 | FDE 从某条低分样本发起问卷，想明确知道它为何未入选 |
| 原行为与复现 | 两个编号具有相同前缀，原样本低于阈值，预览却替换了题目 |
| 预期与边界 | 保留精确 ID 并提示未达标，刚好达标时可继续，切换租户后清除选择 |
| 验证 | 列出命令、实际结果、未运行项，以及脱敏后可核对的界面证据 |
| 兼容与恢复 | 说明旧草稿、历史报告、存量数据和接口版本受何影响，如何恢复 |

提交前检查新增素材来源和公开范围。不要附账号文件、数据库、授权链接、模型权重或客户录音。项目根目录尚未声明分发许可，涉及第三方素材或对外分发时先核对[发布清单](docs/release-checklist.md)。
