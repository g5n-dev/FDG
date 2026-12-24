# 五组交互看懂企业 FDE 治理

[项目首页](../README.md) · [为什么这样设计](principles.md) · [分角色上手](first-run.md) · [90 秒讲稿](project-intro.md)

以下动图用浏览器实际操作本机编译版生成。各组使用独立的临时数据库、通用模板和合成身份。录制时叠加步骤、光标和证据框，省略等待时间。每组都附有文字结论。

## 1　租户和目标系统为什么要分开

管理员在通用模板下新建租户，再绑定推理网关的验证实例。一个租户可以管理多个目标，实例保留独立标识与接入范围。切换租户后，测试还会确认新实例不可见。这里验证本地绑定，外部连通性需要另行核对。

![创建租户并绑定验证实例](media/tenant.gif)

## 2　调优流程为什么能独立编排

目标项目负责运行任务，FDE 可以单独定义在什么条件下允许继续调优。将证据覆盖率节点加入流程，最低覆盖率设为 90%，执行校验并保存版本 1。测试核对了保存结果中的节点类型、版本和阈值。

![设置证据覆盖率门槛、校验并保存流程](media/workflow.gif)

## 3　为什么要记录工具的依赖

从三项已登记的本机能力组装一个工具。停用其中一项依赖后，已保存的组合工具显示“依赖停用”。这次没有连接外部工具服务。

![组合工具及依赖失效](media/tools.gif)

## 4　为什么一次搜索要有成本边界

在 5 次请求的本机额度方案下，8 条样本未通过预检。将样本数调整到 4，重新预检并预留。实际结算 2 次，未使用的预留额度释放，剩余 3 次。该流程使用本机台账，未产生供应商账单。

![预算预检、预留及用量结算](media/budget.gif)

## 5　为什么要区分受治理的 Agent 与受委托的 AI

为受委托的 AI 开放 2 小时的汇总读取。签发后验证工具目录只包含 `summary.read`，撤回后使用同一委托再次查询，返回 HTTP 401。最后在审计记录中核对签发和撤回指向同一对象。一次性密钥从未进入录制画面。

![限时委托、撤回与对象级审计](media/delegation.gif)

## 从当前源码重新录制

需要[开发环境](../CONTRIBUTING.md)、带简体中文字形的系统字体及路径中可调用的 `ffmpeg`。无需真实账号、语音识别模型或正在运行的工作台。

```sh
make demos
```

命令单独构建 `frontend/out-verify`，使用 Playwright 启动无头 Chromium。在临时回环端口登录测试工作区，依次对真实交互做断言，再生成循环 GIF。录制会覆盖 [docs/media](media/) 中的五个同名文件。不要与使用同一隔离构建目录的 `make verify` 同时执行。

只重录一项时，先完成上述准备。在隔离构建仍与源码一致时，可用以下命令。

```sh
FDG_VERIFY_BUILD=1 FDG_TEST_FRONTEND=next .venv/bin/python -B -m pytest -q scripts/demos/record.py -k test_workflow
```

[录制脚本](../scripts/demos/record.py)与[额度及委托场景](../scripts/demos/governance.py)负责操作与断言，[录制画框](../scripts/demos/stage.html)只绘制字幕和点击标记。`FDG_DEMO_PROOFS` 可以指向本机临时目录，额外保存各步骤的无光标截图。时间戳和一次性测试回执号会随运行变化。检查时应比较业务结果、可见范围与画面，避免用文件散列判断语义一致性。

## 更新中英文首页的四张截图

在上面的隔离构建完成后运行[控制台截图脚本](../scripts/demos/console.py)。脚本在临时租户中复现 FDE 大盘、MCP 目录登记、TTS 版本对比和客服打断标注，不使用真实录音、业务账号或外部工具。

```sh
FDG_VERIFY_BUILD=1 FDG_TEST_FRONTEND=next .venv/bin/python -B -m pytest -q scripts/demos/console.py
```

运行成功后会覆盖 `docs/media/` 下的 `dashboard.png`、`connectors.png`、`tts-comparison.png` 和 `agent-annotation.png`。发布前核对两版各 8 条输入、拟人度增加 1.25 分、发音准确性减少 0.5 分、首段音频延迟减少 160 ms，以及预约更正时的 300 ms 让话时延。评分和时序均为演示数据。

## 生成可离线搜索的单文件文档

要带着演示做技术分享，可以把首页、手册、设计书、架构图和分步画面合并成一个 HTML 文件。请在仓库根目录运行。下面的示例将文档构建工具安装到独立目录，不改变应用的 Python 或前端依赖。

```sh
FDG_DEMO_PROOFS=artifacts/open-source/steps make demos
python3 -m venv artifacts/open-source/reader-env
artifacts/open-source/reader-env/bin/python -m pip install markdown-it-py==4.0.0 playwright==1.57.0
npm install --prefix artifacts/open-source/tools --ignore-scripts --no-fund --no-audit mermaid@11.16.1
artifacts/open-source/reader-env/bin/python scripts/demos/guide.py \
  --proofs artifacts/open-source/steps \
  --mermaid artifacts/open-source/tools/node_modules/mermaid/dist/mermaid.min.js
```

在浏览器中打开 `artifacts/open-source/FDG-Guide.html`。从首页打开「切换项目类型与权限」，可以对照四类 AI 项目在不同观测与回放条件下的验收依据。搜索“盲标”或“A2UI”可跳到相应章节。动图下方可切换为单步查看，系统设置为减少动态效果时默认展示首步。中英文首页的截图、正文、图表和演示已嵌入文件。源码、样例、历史原型链接需要保留仓库目录，本机应用链接需要先启动服务。

[构建脚本](../scripts/demos/guide.py)只应处理可信的项目文档和本机脚本，生成的文件保留 Markdown 中的 HTML。分享前按[发布检查清单](release-checklist.md)核对内容和素材许可。

执行 `.venv/bin/python scripts/demos/check_guide.py` 可[自动复验离线文档](../scripts/demos/check_guide.py)。检查覆盖 390 和 1440 像素宽度、减少动态效果、动图切换、键盘搜索、讲稿跳转、32 种项目与权限组合及设计与实现两章中的四张图。
