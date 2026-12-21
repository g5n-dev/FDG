# 离线核对源码包和第三方归属

本页配合[发布前检查清单](release-checklist.md)使用。所有命令在项目根目录执行。脚本不会打包、解压、上传或作出发布决定。审查结果和候选文件名可能包含内部路径，请保留在本机。

## 核对 Git 已跟踪路径

在有 Git 索引的工作区根目录执行。即使文件后来被加入 `.gitignore` 或仅从工作树删除，只要仍在当前索引中就会被检查。命令不会添加、移除或提交文件。

```sh
python3 scripts/check_distribution.py --index .
```

- 返回 0 和 `index_paths_checked` 表示当前索引通过路径和条目类型检查。返回 1 和 `blocked` 表示存在受限路径、文件名冲突、符号链接、子模块或未合并的条目。结合 `forbidden`、`collisions`、`invalid_entries` 在本地核对。
- 返回 2 表示未完成核对，包括索引不存在、为空、无法读取或提供了工作区子目录。没有 Git 元数据的源码副本需单独核对候选包目录与独立清单。
- 索引和 ZIP 检查均会拒绝常见数据库、密钥、环境配置、模型权重与本机缓存路径。例如 `*.db-journal`、`*.p12`、`model.bin`、`.cache/huggingface/` 和 `.env.local/` 内的文件。自定义运行目录、模型与通知配置请放在源码树外，另行核对自定义文件名。
- 索引检查不会读取文件正文，也不涉及未跟踪文件或历史版本。不要仅凭路径通过就对外分发。涉及在历史版本中出现的真实凭据时，按[安全报告指引](../SECURITY.md)处理。

## 审查一个现有 ZIP

使用 Python 3.12 执行[目录检查](../scripts/check_distribution.py)。将命令中的路径换成获准审查的本地文件。先只看目录，再与独立清单核对。

```sh
python3 scripts/check_distribution.py /path/to/candidate.zip
python3 scripts/check_distribution.py /path/to/candidate.zip --manifest /path/to/reviewed.json --require-metadata
```

如果候选版本承诺提供内置的客服和质检演示，应另外核对这两套演示依赖的录音。

```sh
python3 scripts/check_distribution.py /path/to/candidate.zip --manifest /path/to/reviewed.json --require-metadata --require-voice-demos
```

ZIP 报告中的 `voice_demo_media` 分开列出客服 `service` 的 6 个录音和质检 `quality` 的 4 个录音中缺失的路径 `missing` 及零字节项 `empty`。即使独立清单与候选包一起漏掉某项，也会显示 `incomplete`。纯源码核对仍可返回 `names_match`，应明确标注演示缺口。启用 `--require-voice-demos` 后，缺失或零字节会阻止通过，必备文件、素材和来源记录也会核对零字节。该选项仅适用于 ZIP。

`paths_present` 仅说明中央目录列有全部录音且声明长度非零。仍须核对 `media_without_record`、素材分发权和实际演示。当前没有录音分发授权结论，不能为通过检查而把未确认授权的素材加入候选包。若计划提供无录音版，请按[发布前检查清单](release-checklist.md#音频需要单独核对)先验证替代路径和说明。源码健康检查通过时，缺少录音的演示仍可能返回 503。

没有独立清单的第一次盘点一定返回 `blocked`。此时 `manifest_checked` 为假，`missing` 和 `unexpected` 留空，不能据此认定文件齐全。若包内仅有一个包含 README 的项目外层目录，核对时自动去掉该层。

清单和 ZIP 可能一起漏掉入口文件。`missing_required` 会单独列出缺失的启动、开发、验证及分发核对文件，包括 `python -m fdg` 需要的 `fdg/__main__.py`、Next 静态导出配置、工作台入口和测试夹具。管理员登录后的「租户与成员」需要后端 `fdg/workbench.py`、原生页面 `web/workspace.js`、Next 组件 `frontend/components/Administration.tsx` 和共用的 `web/member-change.js`。来源登记还需要 `web/capabilities.js`、`web/target-binding.js`、`fdg/capabilities.py` 和 `fdg/target_binding.py`。目录核对还会检查原生页面和 Next 共用的 JavaScript 及其直接、间接依赖。例如，缺少 `web/session-sync.js` 会中断工作区加载，缺少 `web/case-progress.js` 会中断问题跟进。即使清单和候选包同时漏掉文件，也会列入 `missing_required`。使用 `--require-metadata` 核对时，零字节的必需模块会列入 `empty_required`。此检查只覆盖已列出的关键路径，仍需实跑安装和验证。

Next 构建依赖 `frontend/app`、`frontend/components` 和 `frontend/lib` 中的 TypeScript 源码和样式，包括延迟加载的页面及其 CSS 模块。新增或移动这些文件时，请同步更新检查脚本中的固定清单。分发回归测试从可信源码目录独立核对这些路径。离线可先运行 `npm --prefix frontend run test:planner`。例如缺少 `frontend/components/automation/planner.ts` 会直接中断这一步。该命令依次检查规划逻辑和业务建模的对话调整。只检查建模可在项目根目录运行 `node --test frontend/scripts/test-model-draft.mjs`，需要共用的 `web/model-draft.js`。两组测试均可离线运行，完整构建仍需准备锁定的依赖。

源码包还须保留 README 和贡献指南引用的离线准备、升级和语音说明，以及下方的问卷手册。CI 按目录发现浏览器测试。遗漏 `tests/next/test_administration.py` 或 `tests/browser/test_review_device_handoff.py` 可能导致相应场景根本没有执行。后者还需要 `tests/browser/test_review_browser.py` 中的辅助操作。在隔离副本按贡献指南运行这些用例，核对实际执行数和结果。

两套前端的跨租户恢复演练都需要 `tests/browser/test_review_surface.py`。缺少它会导致 `scripts/verify_recovery.py` 在收集用例时中断。核对时请在隔离副本准备好浏览器和验证构建，分别用 `FDG_TEST_FRONTEND=native` 和 `FDG_TEST_FRONTEND=next` 运行 `FDG_VERIFY_BUILD=1 .venv/bin/python -B -m pytest -q scripts/verify_recovery.py`。检查丢失回执、切换租户、重新读取和延迟响应四个环节。

业务建模页面在原生工作台和 Next 前端共用 `web/model-draft.js`。源码包还须保留 [DEVELOPMENT.md](../DEVELOPMENT.md) 中的离线测试步骤和 [docs/extensions.md](extensions.md) 中的目录授权、草稿保存与换版核对说明。候选包与独立清单同时漏掉这三个文件中的任何一个，目录检查都会将缺失路径列入 `missing_required`。严格元数据检查会将其中的空文件列入 `empty_required`。仍需在两套前端实测修改、撤销及重新读取，核对原目录和已绑定系统是否保持不变。

原生工作台的企业建模测试会在执行时从 `tests/browser/test_cap_browser.py` 导入保存操作。请保留这项依赖，运行 `tests/browser/test_workbench_browser.py` 中的建模用例，避免仅收集测试就判断依赖完整。

除共用的 `tests/support.py` 外，大盘和实验回读还需额外保留 9 个测试文件，包含页面入口、共用浏览器操作和后端夹具。比如 `tests/test_experiment_return_closure.py` 会在执行时才加载 `tests/test_automation.py`。验收时，`tests/browser/test_experiment_recovery_handoff.py` 在原生和 Next 页面各跑一次，`tests/next/test_service_dashboard.py` 在 Next 页面核对大盘。即使独立清单和源码包同时遗漏这些文件，或文件内容为空，分发检查也会阻止通过。

问卷跨设备用例还会在执行中导入补证、工作量统计和留出集夹具。只收集测试无法发现这些文件缺失。可在独立副本中执行下列命令，实际检查改派和续答。先按工程手册准备本机浏览器和前端构建，并将 `FDG_DATA_DIR` 指向空的临时目录。

```sh
python -B -m pytest -q tests/browser/test_review_device_handoff.py tests/browser/test_review_browser.py tests/next/test_administration.py
```

原生工作台和 Next 页面共用 `web/mark.svg`。检查源码包时也要核对图标文件和清单里的素材来源记录。文件齐全不能证明已获得分发授权。

完整源码包还须保留根目录的 [.gitignore](../.gitignore)、后端注册的业务模块、延迟加载的依赖和回放子进程 `fdg/replay_worker.py`。只有 `fdg/__init__.py` 和 `tests/__init__.py` 这两个必需的包标记允许为空。若丢失 `fdg/replay_protocols.py`，服务仍可能启动且 `/api/health` 返回 `ok`，但协议发现页会返回 404。请在隔离的完整副本对照 `fdg.main.MODULES` 检查健康响应中的 `modules`，再确认本机 `GET /.well-known/agent-card.json` 可读取。增加模块、内部依赖或独立工作进程时，同步更新检查脚本和独立测试清单。

后端和浏览器测试会从 `examples/booking-optimization.flow.yaml` 读取流程设计样例，用于验证编辑器能解释不支持的协议字段并保留本地草稿。严格核对会拦截清单与候选包同时漏掉该文件或该文件为空的情况。请按[贡献指南](../CONTRIBUTING.md#验证一笔改动)准备独立临时数据目录和浏览器，保持正式通知关闭。将两条测试命令中的用例路径分别改为 `tests/test_workflow_binding_closure.py` 和 `tests/browser/test_workflow_binding.py`，核对样例导入失败和纠错路径。

飞书离线演练会动态加载 `manual/intent-audit/probe_feishu_depth.py`。只复制手册里的 Markdown 文件时，前端仍能构建，飞书测试却无法收集。源码清单须包含这个模拟模块以及 `tests/` 下的 `test_feishu_recovery_closure.py`、`test_cross_flow.py` 和 `test_reviews.py`。在干净副本按[问卷手册](../manual/02-reviews.md)运行模拟演练，确认能收集并通过。无需携带本机检测产物、账号或企业配置。

核对人应根据获准分发的版本、源码与测试依赖在包外维护 JSON 清单。不要从待检查 ZIP 反向生成允许列表。下面只是格式片段，省略了必需源码和配置，刻意不能通过核对。

```json
{
  "files": [
    "README.md",
    "docs/media-rights.md",
    "fdg/assets/service-01.wav"
  ],
  "media": {
    "fdg/assets/service-01.wav": "docs/media-rights.md"
  },
  "sizes": {
    "README.md": 1234,
    "docs/media-rights.md": 567,
    "fdg/assets/service-01.wav": 89012
  },
  "crc32": {
    "README.md": "1234abcd",
    "docs/media-rights.md": "abcde123",
    "fdg/assets/service-01.wav": "0011ffaa"
  }
}
```

- `files` 逐个列出相对路径，使用正斜线。检查缺件、额外文件、符号链接和非普通条目。每一级目录都核对大小写和 Unicode 规范化后的名称。文件与目录同名也会记入 `collisions`，即使 ZIP 省略了目录条目。已知账号文件、数据库副本和嵌套的前端构建目录等仍会阻止通过。
- `sizes` 记录未压缩字节数。示例数字仅示意格式。核对人应从独立审定的源码快照记录每个文件的原始字节数，使用非负整数，路径必须与 `files` 逐项相同。检查器比对 ZIP 目录声明的未压缩字节数，差异列在 `size_mismatches`。不提供时 `sizes_checked` 为假，不能据此确认版本。相同字节数也无法证明文件内容一致。
- `crc32` 记录每个文件的 8 位十六进制 CRC32 值，包含前导零。针对获准审查的独立源码快照，可对每个已确认的普通文件取二进制原文 `raw`，用 Python 的 `len(raw)` 和 `format(zlib.crc32(raw), "08x")` 填入两张表。不要从候选包复制校验值。检查器把同长度文件的 CRC32 差异列在 `crc32_mismatches`，即使文件名与字节数均相同也会阻止通过。
- `--require-metadata` 要求两张表都覆盖清单里的全部文件。整张表缺失会列入 `missing_metadata`。提供任一表时都会检查必备文件、素材及其来源记录是否为零字节，见 `empty_required`。未提供两张表也未启用两项严格检查时，源码核对仅按路径和目录类型判定，录音缺口在报告中单列。清单仅允许 `files`、`media`、`sizes`、`crc32` 四个顶层字段，拼写错误、重复字段、表内漏项或非法值会导致退出码 2。
- `media` 把录音、图片、演示视频或字体路径映射到同包的来源记录文件。记录应能逐项定位创作者、合成工具、音色、版本、授权范围和所需声明。无记录的素材列入 `media_without_record`。未对应当前素材的旧记录列入 `unused_media_records`。两种情况都要先核实素材和文件名。项目许可与第三方声明还要单独核对，检查器识别的常用文件名见脚本。
- 返回码 0 表示 `names_match`，即目录匹配。返回码 1 表示存在待核事项。返回码 2 表示归档或清单无法解析，例如重复的 JSON 字段或不完整的字节数清单。请先修复输入后重测。检查器不读 ZIP 正文。即使 `sizes_checked` 与 `crc32_checked` 为真且无差异，也只表示中央目录声明与清单一致，不能确认版本、内容、素材权属、清单签署、脱敏、压缩包完整性或是否可安装。仍需在隔离环境核对实际文件，并按清单完成安装、启动和回归。

## 逐项核对依赖元数据

完成 [README 中的开发环境安装](../README.md) 后，在相应目标平台运行[依赖盘点](../scripts/dependency_inventory.py)。

```sh
mkdir -p artifacts
.venv/bin/python -B scripts/dependency_inventory.py > artifacts/dependency-inventory.json
.venv/bin/python -B -m pytest -q tests/test_dependency_inventory_closure.py tests/test_distribution_manifest_closure.py tests/test_distribution_tree_closure.py tests/test_distribution_revision_closure.py tests/test_release_config_closure.py
```

先核对第一条 Python 命令的退出码和 JSON 中的 `status`，再查 `next_compiled.status`。脚本离线读取本机声明、锁文件及安装元数据，不调用安装钩子，不打开许可、版权与致谢文件正文。请保留每个目标平台各自的结果。

| 退出码 | 状态 | 后续核对 |
| --- | --- | --- |
| 0 | `metadata_checked` | 声明、锁定项和安装元数据已比对。另查可选项、待人工定位的文件和 Next 内嵌清单 |
| 1 | `attention` | 检查 `unresolved` 和 `discrepancies`。核对声明变更、版本、名称、许可字段和缺项，在隔离环境按锁文件重新安装后复测 |
| 2 | `incomplete` | 输入无法完整解析。检查锁文件、重复 JSON 字段、安装路径及符号链接。未完成采集时不可沿用上次结论 |

- Python 核对运行和开发依赖、当前平台生效的锁定项及匹配版本的 `Requires-Dist`。跟踪声明、锁文件和下游依赖中显式启用的额外功能（extras）。只取同版本发行包的许可元数据。缺包、版本不同、缺少许可字段均计入 `unresolved`。未满足平台标记的项单列为 `other_platform`。
- npm 按锁文件列出每个安装位置。比对顶层声明、普通及可选依赖的锁定位置、精确版本号和本机包元数据，支持嵌套及提升到上层的依赖。必需的 `peerDependencies` 应由上层环境提供。已安装的包所需的子依赖，即使在锁表里标为可选也要核对。核对版本范围仍需按开发说明执行 `npm ci`，构建产物内嵌的包和资源须另行核实。同一个软件包可能有多个安装位置。`optional_absent` 只表示本机未安装的可选项，不能据此推断未安装原因。缺失或占位的许可字段计入 `unresolved`，锁文件字段与实装不符则列入 `discrepancies`。
- `notice_candidates` 列出名称类似 LICENSE、COPYING、NOTICE、COPYRIGHT 或 AUTHORS 的非空普通文件。Python 只看发行包清单中的 `.dist-info` 记录，npm 只看各安装位置的包根目录。没有定位到候选文件的已匹配项单列在 `missing_notice_candidates`，即使退出码为 0 也需逐项追溯。请按包名、版本、安装位置记录来源，向维护者核对原文和所需声明。不要因无同名文件就断言没有许可，也不要把找到文件名当作已完成归属核对。

### 复核 Next 内嵌的第三方材料

查看 `next_compiled.hosts` 确认安装位置和锁定版本。脚本在每处匹配的 Next 安装目录下检查 `dist/compiled`。即使顶层退出码为 0，`review_required` 也表示这部分仍要人工核实。未锁定 Next 时显示 `not_in_lock`，可选安装均缺席时显示 `not_installed`。若安装状态与锁表不符，`unverified` 提醒存在未核对的位置。已匹配的 Next 缺少该目录、未采集到子目录清单、遍历遇到符号链接、管道等非普通文件或清单解析失败时，整次盘点退出 2。升级后若目录布局改变，先确认新位置并更新检查规则。

1. 按 `records[].path` 逐份核对内嵌的 `package.json`，路径相对 `frontend`。同名的不同副本各占一行。`unlisted_names` 仅列锁表未见的不同名称。`in_lock_by_name` 为真也只说明名称出现过，不能借用同名包的版本、许可或声明。
2. 对照 `missing_name`、`missing_version`、`missing_license` 检查缺少可用字段的条数，回到对应记录核实来源。部分清单只声明加载方式，清单总数不能直接当作不同依赖的数量。
3. `missing_notice_candidates` 列出清单所在目录未找到同级声明候选的位置。`standalone_notice_candidates` 单列所在目录无清单的声明文件，避免误归到上层包。`unmanifested_roots` 列出整个子树没有清单的一级目录，需另查其中的代码与资源。
4. `resources` 逐个列出清单和上述声明候选以外的普通文件，含脚本、源码映射、字体、WebAssembly 和空文件。按 `path` 和 `bytes` 定位文件。`nearest_manifest` 仅指安装树中从所在目录向上到 `dist/compiled` 为止最近的清单，不能据此认定文件的作者或许可。优先复核 `unmanifested_resources` 中没有上级清单的文件。同一作用域下某个包有清单，仍可能有兄弟目录缺少清单。
5. `resource_notice_candidates` 从资源中另列文件名以 `.LEGAL.txt`、`.LICENSE.txt`、`.LICENCE.txt` 或 `.NOTICE.txt` 结束的非空文件。去掉该后缀后，仅匹配同目录、文件名完全相同的非空资源，找不到时 `resource` 为 `null`。例如 `fetch.js.LEGAL.txt` 只提示复核相邻的 `fetch.js`。不要把它当作整包的授权。计数时，这些文件已包含在 `resources` 里。

上述范围仅限本机 Next 安装树。请按[静态导出归属核对步骤](frontend-attribution.md)核实哪些内容实际进入候选产物，另查其他依赖的内嵌资源及未附独立清单的代码。

清单用于寻找需要补查的材料。还应逐项核对许可证和版权原文、实际发布产物中的依赖与内嵌资源，单独确认可选模型、媒体工具、音频、示例数据与图形。请勿将自动生成的元数据清单直接当作经审定的第三方声明。

导入历史用例会在运行时加载独立结果授权与浏览器夹具。分发清单须包括 `tests/test_result_grant_closure.py`、`tests/browser/test_result_access.py` 和前者调用的 `scripts/result_access.py`。在临时库运行相关测试即可，不要对现有工作区操作授权。
