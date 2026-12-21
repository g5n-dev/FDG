# 核对 Next 静态导出中的第三方材料

[依赖清单](distribution-audit.md)列出安装位置。Next 还会内嵌代码，浏览器使用的 React DOM 版本可能与顶层锁定版本不同。对每份准备核对的导出分别运行以下命令，报告留在本机。

按 [README](../README.md) 安装依赖并构建。在项目根目录核对已有的验收导出时运行

```sh
mkdir -p artifacts
.venv/bin/python -B scripts/dependency_inventory.py --export out-verify > artifacts/frontend-attribution.json
```

如需核对本地运行版，将参数改为 `--export out`，报告也另取文件名。命令仅检查选定目录，不构建、不切换到另一份导出。省略参数时只盘点安装树。两种模式都不执行导出脚本、不访问网络、不读取许可声明正文。

| 退出码 | 下一步 |
| --- | --- |
| 2 | 采集未完成。核对安装目录、静态导出、首页脚本、页面样式表和文件类型。不要沿用上次结果。 |
| 1 | 查看 `discrepancies`、`unresolved`、`frontend_export.unmatched_versions` 和 `frontend_export.top_level_mismatches`。追溯差异，保留内嵌版本线索。 |
| 0 | 元数据核对未发现上述差异。仍需按 `review_required` 人工核实产物和归属。 |

## 顺着页面定位材料

1. 从 `frontend_export.script_references` 读取每个脚本被哪些 HTML 页面直接引用。空数组只说明未见直接引用。再查 `homepage_script_candidates`。该列表只把启用脚本的现代浏览器可能直接加载的首页脚本列为候选，排除模板、无脚本备选、数据块及仅面向旧浏览器的经典脚本。再查 `stylesheet_references`，它按非空 CSS 文件列出直接引用该文件的页面，包含 `rel="stylesheet"` 和以 `as="style"` 预加载的资源。同页重复引用只列一次。空数组可能是按需加载的样式。动态加载、CSS 中的 `@import` 和 `url()`、内联代码及实际执行情况仍需另查。
2. 对照 `renderer_markers` 中每个文件的版本、`referenced_by` 和两类同版本路径。`matching_installations` 列出锁表与本机元数据匹配的 React DOM 安装位置。`matching_compiled_files` 单列 Next 内嵌的 React DOM 生产客户端文件。二者可以同时有值或同时为空。版本字符串相同只提供线索，不会回填内嵌清单缺失的版本或许可。
3. 在全部导出脚本中，未匹配任何已核对 React DOM 安装位置的版本列入 `unmatched_versions`。同时将每个版本与根目录 `node_modules/react-dom` 核对。已匹配锁表的顶层版本列在 `top_level_version`，缺失时为 `null`。与顶层不一致或缺少顶层对照的版本列入 `top_level_mismatches`。即使嵌套依赖恰好安装了同一预览版，也须追溯首页脚本与顶层正式版的差异。不能据此直接改锁文件。
4. 按 `resources` 核对输出路径和字节数。用 `notice_candidates` 和 `resource_notice_candidates` 定位非空声明文件及同名配套材料。没有独立字体或图标文件时，仍需核对脚本里的矢量图标、样式里的内联字体等。回到确切来源核实创作者、版权、适用版本和所需声明，按[发布清单](release-checklist.md)记录。

此检查面向当前 FDG 的 Next 静态布局。只扫描 HTML、导出中的 `.js`、`.mjs` 文件和已匹配 Next 内的 `dist/compiled/react-dom/cjs/react-dom-client.production.js`，按当前渲染器相邻的版本与包名字段提取线索。页面直接引用外部脚本或样式表、所引文件缺失或为空、资源基址非默认、目录含符号链接或首页候选脚本没有识别出标记时，检查会终止。图标等通过工作台静态路径另行提供的资源不纳入这两张引用表。候选限于模块脚本、无显式类型的经典脚本及常用 JavaScript 或 ECMAScript 类型。升级后如打包形式变化，需要另外验证识别规则。清单不证明所有依赖已找到，也不代表可分发。

合成夹具回归命令为

```sh
.venv/bin/python -B -m pytest -q tests/test_dependency_inventory_closure.py tests/test_export_attribution_closure.py
```
