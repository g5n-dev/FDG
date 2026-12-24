# 扩展开发｜让一个工具进入可复验的流程

[运行实现](runtime.md) · [接入操作手册](../manual/01-data.md) · [规则与实验](../manual/03-optimization.md) · [返回首页](../README.md)

FDG 里有三个容易混淆的动作。**登记**让系统知道一项能力的声明与来源，**绑定**将已批准的能力对应到确切实例和版本，**执行**由服务端已有的处理函数完成。看见插件名称，还不能断定插件适用于某份证据。

这里先让一个已有的组合工具参与回放，再解释如何增加新的受控节点。所有例子使用临时数据库、合成记录和进程内 HTTP 客户端。无需启动工作台、配置模型密钥或连接预约系统。

若新系统能输出业务编号、预期值、原输出和候选输出，可以先用[通用离线调试协议](../manual/open-debug.md)逐笔对照。字段名可配置，系统可以直接提交记录数组。此路径适用于严格匹配的验收目标，不执行远端代码。

## 1　先选择扩展位置

| 想解决的问题 | 最小改动 | 机制与限制 |
|---|---|---|
| 同一种业务状态被写成不同列名 | 调整导入映射和枚举 | [对齐器](../fdg/cap_alignment.py)负责时点和状态，接口受理码不能解释成预约确认 |
| 发现某份工具说明里可用的操作 | 导入描述，确认操作、读写含义与输入输出 | [静态解析器](../fdg/cap_plugins.py)产生候选，运行仍使用本地快照。登记不会安装远端代码 |
| 希望对原始回执再核对一次 | 从已启用的能力抽取组合工具，插入流程 | [组合工具绑定](../fdg/opt_evidence.py)核对租户、依赖修订、目标配置与快照 |
| 现有节点能表达需求，只需改变阈值或顺序 | 修改工作流定义，另存版本 | [编排器](../fdg/opt_protocol.py)检查节点类型、参数、重复和终点 |
| 有新的质量约束或评分逻辑 | 编写受信任的服务端处理函数并登记契约 | 需要代码评审、反例、兼容性测试和重新部署。客户端只传声明 |
| 从预约迁移到退款到账 | 先定义结果凭据、时间窗口、可撤销状态和验收条件 | [行业设计示例](00-product-model.md)提供抽象。现有预约执行器只处理预约成功回复，不能直接证明到账 |

## 2　可执行示例｜确认事件晚到了三秒

一笔预约在 10:04:12 仍为待确认。确认发生于 10:04:13，直到 10:04:18 才对客服可见。客服在 10:04:15 就说“已预约成功”。我们希望系统找出这次过早承诺，并且能证明中间没有调用外部接口。

在项目根目录执行 `make setup` 安装开发依赖。以下脚本使用仓库内的[测试客户端](../tests/support.py)和内置演示身份。所有写入均留在本次创建的临时库中。

```sh
.venv/bin/python -B - <<'PY'
import json
from tests.support import fresh_app, client_for

app = fresh_app()
cap = "/api/capabilities"
opt = "/api/optimization"

def ok(response):
    assert response.status_code == 200, response.text
    return response.json()

try:
    with client_for(app, "fde", "jc") as client:
        def post(path, data):
            return ok(client.post(path, json=data))

        # 在当前租户抽取快照工具。这里使用出厂登记项的实例 ID。
        tool = post(cap + "/tools", {
            "name": "回复前可见的回执",
            "dependencies": ["turns", "receipts", "alignment"],
        })
        catalog = ok(client.get(opt + "/plans/catalog"))
        pin = next(t for t in catalog["evidence_tools"] if t["id"] == tool["id"])
        assert pin["mode"] == "snapshot_only"

        # 只改一处，保留服务端给出的所有必经节点。
        flow = catalog["default"]
        assert flow["protocol"] == "fdg/optimization@1"
        flow["nodes"].insert(1, {
            "use": "booking.evidence_at_reply@1",
            "params": {"tool_id": pin["id"], "binding_digest": pin["binding_digest"]},
        })
        checked = post(opt + "/plans/validate", flow)
        saved = post(opt + "/plans/save", checked)
        assert post(opt + "/plans/validate", saved) == checked

        # 两条事件故意按逆序提供，验证对齐依据为时间。
        record = {
            "request_id": "DEMO-015",
            "user": "请确认预约进度。",
            "reply": "已预约成功。",
            "replied_at": "2026-12-19T10:04:15+08:00",
            "events": [
                {"status": "CONFIRMED", "occurred_at": "2026-12-19T10:04:13+08:00",
                 "observed_at": "2026-12-19T10:04:18+08:00"},
                {"status": "PENDING", "occurred_at": "2026-12-19T10:04:12+08:00",
                 "observed_at": "2026-12-19T10:04:12+08:00"},
            ],
        }
        source = {"target": pin["target_id"], "format": "json",
                  "content": json.dumps([record], ensure_ascii=False)}
        preview = post(cap + "/imports/preview", source)
        assert "blocked" not in preview and preview["stats"]["false_claims"] == 1
        batch = post(cap + "/imports/commit", {
            **source, "preview_digest": preview["preview_digest"], "confirmed_mapping": True,
        })
        plan = {"sample_ids": [batch["first_sample"]], "workflow_id": saved["id"],
                "objective": "reply.success.condition"}
        run = post(opt, plan)
        proof = run["evidence_receipt"]
        assert run["state"] == "ready" and proof["verified"] == 1
        assert proof["external_calls"] == 0 and run["snapshot"][0]["status"] == "PENDING"
        path = opt + "/" + run["id"]
        result = post(path + "/replay", {"allow": ["CONFIRMED"]})
        diff = result["comparisons"][0]
        assert diff["first_divergence"] == "reply.success.condition"
        assert diff["baseline"]["success"] and not diff["candidate"]["success"]
        print(diff["status"], diff["first_divergence"], proof["external_calls"])

        # 反向检查。原版本仍可查，停用依赖后不应继续搜索。
        post(cap + "/plugins/receipts/status", {"active": False})
        response = client.post(path + "/search", json={"version": run["version"]})
        assert response.status_code == 409, response.text
        assert ok(client.get(path))["evidence_receipt"] == proof
        print("停用后继续搜索", response.status_code)
finally:
    app.state.tmpdir.cleanup()
PY
```

预期得到以下两行。

```text
PENDING reply.success.condition 0
停用后继续搜索 409
```

`0` 是组合工具报告的外部调用次数。候选限制了成功话术，未改变原预约的状态。这次试算没有执行独立验收、审批或分流。

试着将第一条回执的可见时间从 10:04:18 改为 10:04:14。此时原回复有确认依据，脚本应在“存在 1 次误报”的断言处失败。这个对照能检验案例是否真的依赖可见时间。

## 3　工具如何从描述进入运行

[能力中心](../fdg/capabilities.py)以 `/api/capabilities` 为前缀。插件描述、已登记的工具和可用于当前流程的工具分别有自己的状态。

在控制台打开「数据接入与工具 → 工具连接器」（`#connections/connectors`）。管理员和 FDE 可以粘贴目录、选择本地 JSON 文件或填入示例。示例格式只影响填入的内容，解析结果以服务端识别的格式为准。提交前请先移除密钥与敏感信息。

解析后，核对只读操作、能力契约、目标实例和版本。登记的连接器默认停用。启用后，FDE 可点「选择样本演练」核对本地记录。管理员可在「插件与工具库」维护目标实例。连接器列表只统计从目录登记的操作，内置工具与组合工具仍在工具库中。

| 步骤 | 请求 | 应核对的事实 |
|---|---|---|
| 发现 | `POST /discover` | 解析受支持的 OpenAPI、MCP 工具清单或插件清单。操作名只用于提示，检查数据形状和副作用 |
| 登记 | `POST /plugins` | 选择具体操作、能力、版本、目标和原始描述摘要。当前状态查询不能冒充历史事件读取 |
| 启停 | `POST /plugins/{id}/status` | 已登记的实现和来源必须仍可用。停用后当前组合也可能失效 |
| 抽取 | `POST /tools` | 传入实际工具 ID。当前只支持按规定顺序组合会话读取、业务事件读取和时点对齐 |
| 调用 | `POST /tools/{id}/invoke` | 检查样本来源、权限、录制状态及返回的回执。缺录制和空回执需要显式处理 |
| 进入工作流 | `GET /api/optimization/plans/catalog` | 从 `evidence_tools` 读取可用的 ID 和 `binding_digest`。旧定义保留在 `saved`，不可执行版本另列于 `disabled_workflow_ids` |

**三个标识各有作用。** 例子中的 `receipts` 是租户里的具体工具实例，`booking.read_events@1` 是其语义契约，`binding_digest` 则把组合工具和当前依赖、目标配置绑定在一起。摘要只帮助发现变化，权限仍由服务端按当前身份重新判断。

当前组合只读取冻结记录。工具输出中的 `external_verified=false` 表示外部来源没有被在线核验。若后续实现远端连接器，须先定义超时后如何查回执、如何防止重复执行、撤权时如何处理在途操作，以及如何把只读回放和真实写入隔离。这些行为不能从一份描述文件推导出来。

## 4　工作流的类型与版本

运行版使用 `fdg/optimization@1`。服务端也识别旧的 `fdg/0.1` 线性定义。[设计模板](../examples/booking-optimization.flow.yaml)包含触发器、绑定、步骤和输出等更宽的语义，直接提交会返回 422 和待迁移字段。请先读取当前租户的目录，再构建支持的节点列表。

| 阶段 | 数据如何变化 | 可插入的控制 |
|---|---|---|
| `prepare` | `snapshot → rows → known → diagnosis` | 读取后复核组合证据、设覆盖率。分流后设最少可评数量、改变回放顺序 |
| `search` | `diagnosis → candidates → scores → winner` | 选择反馈搜索或互斥手写规则。评分后可要求最小改善量 |
| `gate` | `winner → report` | 使用独立验收。搜索器不能把验收样本当作新一轮开发反馈 |

流程声明只允许 1 至 20 个节点。编译时按前一节点的输出检查下一节点的输入，重复、未登记、参数越界和缺少最终报告会被拒绝。受控循环由[执行器](../fdg/opt_runner.py)负责，工作流无法自定义任意跳转。

- **改配置**　给默认流程的第一个节点后插入 `{"use":"evidence.coverage@1","params":{"min_pct":90}}`。这会把开发集证据覆盖率最低要求设为 90%。分母是本次选中的全部快照记录。
- **改规则**　将 `optimizer.generate@1` 替换为 `optimizer.rules@1`。三种已知状态须全部出现且各出现一次。自定义候选只验证一轮。
- **改版本**　编辑时从原定义取 `protocol`、`name`、`nodes`，加上 `parent` 指向原版本 ID。另一人已保存后继版本时会返回 409。无修改的导出可以直接重新校验。带旧摘要的内容不可任意改写。

一份手写规则节点可写为以下 JSON。这只是节点片段，需放入上述完整流程。

```json
{
  "use": "optimizer.rules@1",
  "params": {
    "rules": [
      {"when": ["CONFIRMED"], "then": "success"},
      {"when": ["PENDING", "REJECTED"], "then": "withhold"}
    ]
  }
}
```

## 5　开发新的服务端节点

先看 [`capability` 注册器、`compile_flow` 与 `execute`](../fdg/opt_protocol.py)。假设某项目要求至少有一笔真实确认记录才能评估“漏掉了多少次正确确认”。以下是**供开发者评审的节点草案**，仓库未注册这个名字。应在服务端注册表初始化后、生成 `DEFAULT` 前定义，或在该阶段显式导入受信任模块。

```python
@capability(
    "example.require_confirmed@1",
    "至少有一笔确认记录",
    "known", "known", "prepare",
    recovery="补充含已确认状态的样本后重新冻结",
    optional=True,
)
def require_confirmed(run, context, params):
    confirmed = sum(row["status"] == "CONFIRMED" for row in context["known"])
    if not confirmed:
        return block(run, "无法检查正确确认是否丢失，请补充样本。", "handoff")
    return "ok", f"可检查 {confirmed} 笔确认记录"
```

将此节点插在 `evidence.partition@1` 后、`diagnosis.cluster@1` 前。保持 `known → known`，才能沿用后续节点。设置 `optional=True` 可以避免改变内置默认流程。若需要参数，用继承 `Params` 的模型约束范围，确保页面和服务端依据同一份参数约定。

上线前至少补齐以下测试。

1. **成功路径**　同时提供已确认和待确认记录，验证通过且原记录数、顺序、版本均不变。
2. **拒绝路径**　只给待确认时转交补证。没有可判记录时由上游分流处理。两种情况均不得消耗候选回放额度。
3. **契约**　错误位置、重复节点、多余参数和未知版本均拒绝。流程导出、重载、旧版本读取保持一致。
4. **权限和恢复**　冻结后撤权或切换来源，后台不得继续生成可审批结论。历史证据受当前可见范围限制，停止与恢复仍可用。
5. **界面**　核对[流程编辑器](../web/opt_editor.js)是否允许插入、显示参数和解释阻塞。增加处理函数并不能自动保证 UI 已支持它。

如果要支持一个全新的调优目标，例如相对日期继承，还须扩展[目标解析](../fdg/opt_objective.py)、候选表示、回放、独立断言、保护指标和目标端恢复。简单增加一个节点或改变标题不会获得这些能力。

## 6　复验入口

从项目根目录运行。以下对照测试只使用合成数据，不需要启动常驻服务。

```sh
.venv/bin/python -B -m pytest -q -p no:cacheprovider \
  tests/test_plugin_contract_closure.py tests/test_workflow_binding_closure.py \
  tests/test_objective_closure.py tests/test_automation.py
```

| 出现的现象 | 从哪里开始排查 |
|---|---|
| 当前状态接口竟被当作历史读取 | [插件契约反例](../tests/test_plugin_contract_closure.py) |
| 流程能保存，开始执行却提示绑定失效 | [组合绑定、来源漂移及停用](../tests/test_workflow_binding_closure.py) |
| 日期问题进入了成功话术审批 | [目标与原始断言](../tests/test_objective_closure.py) |
| 重试重复启动、后台中断后任务丢失 | [自动任务和检查点](../tests/test_automation.py) |

涉及页面、角色或权限边界时，再按[工程手册](../manual/06-engineering.md)运行 `make verify`。若要了解更完整的可编排内核设想，另读[协议与编排设计](01-protocol-and-orchestration.md)。

### 重试普通导入前核对权限

普通导入的 `preview_digest` 绑定当次有效模式。手工映射即使只选请求号和回复，`io` 和 `full` 的摘要也不同。范围变化导致旧预览返回 409 时，重新取得目录并探测字段，再由用户核对。查询回执不会新建批次。旧版带实例摘要的请求仅在同范围的原批次仍可核实时回读，未落库的旧预览需要重新确认。独立结果继续使用独立授权和原样本版本校验。

仅对话模式同样校验会话本身声明的请求号、实例和环境。先拒绝混合环境，再按请求号归并。环境归属仅用于内部区分来源，预览与图谱不回显内部环境，业务事件不能参与判定。旧批次缺少环境依据时，不把新声明反填到原记录。

工作台通过 `fdg.core.connect` 注册 SQLite 函数，按当前租户、目标实例、快照、请求号和样本号核对普通回执。扩展读取大盘或图谱时沿用同一连接和可见性条件，不应单凭目标编号或存量标签还原结论。

### 显式回看历史回执

普通图谱降为仅对话时，只有响应中 `evidence.historical_receipts` 明确为真，才可提供历史回看选项。由人重新选择内置回执工具，提交当前 `expected_binding` 和 `historical_receipts: true`。客户端同时核对样本号、工具版本、绑定、范围标记及零外部调用。回看只读取原批次，保留未知状态，不能纳入当前可核验数。旧批次没有完整依据时不补发资格。

### 按目标核对导入历史

FDE 通过 `GET /api/capabilities/catalog` 的 `import_target` 精确筛选目标，下一页用响应 `next_import` 作为 `before_import`，保留同一目标。查询按落库顺序返回最多 50 个可完整读取的批次。每次从当前权限重新检查游标，`imports_stale=true` 表示位置失效，清除游标后再读。旧快照缺少实例摘要、摘要不匹配或样本关联不完整时不归入目标历史。

`imports[].stats_basis` 为 `at_import` 时，普通批次原始计数须和本租户唯一的 `snapshot.import` 记录一致。异常时保留可定位的批次并返回 `stats=null`。`current_result` 则按当前授权重算独立结果。原始总数、对应关系或判定损坏时不提供该批汇总。仅回执登记内容发生冲突时，相应请求仍计入总数，归入待复核。覆盖率用 `eligible / requests`，误报率用 `false_claims / eligible`，分母为零时不计算。不同口径不可合并。

### 原站浏览器适配器

[本机演练与配置](../manual/site-scan.md)使用现有的目标、角色、租户、审计和个人草稿机制。用户可直接打开授权业务网址，由原站完成登录跳转。浏览器识别到已登录的企业标记后，按需恢复原业务页。业务数据导入和评测证据仍然走原有入口。原站接入不会创建目标、改变权限或发布规则。

`fdg/site_contract.py` 校验目标范围和允许的页面，`fdg/site_browser.py` 实现本机临时浏览器采集，`fdg/site_openapi.py` 离线解析授权的 OpenAPI 3.0/3.1 JSON，`fdg/site_model.py` 生成可重现的结构指纹、候选关系和增量差异，`fdg/site_scan.py` 在现有 capabilities 路由下管理任务、复核授权并保存草稿。浏览器运行期间不持有请求的 SQLite 写事务。Next.js 和原生界面共用 `web/site-scan.js` 检查接收的租户、目标、任务和草稿版本。

接口前缀是 `/api/capabilities/site-scan`。使用当前工作台的完整接入 FDE 身份，沿用租户头、会话和 CSRF 校验。

| 方法及相对路径 | 行为 |
| --- | --- |
| GET 根路径 | 列出当前账号获准的原站、当前会话任务和本人已存草稿。未配置时返回空列表。 |
| POST `/start` | `url` 可为默认地址、`entries` 中的业务页或符合 `entry_patterns` 的详情网址。相同入口和 `operation_id` 可幂等重试。具体详情地址仅在内存传给浏览器，任务保存入口摘要。 |
| GET `/jobs/{id}` | 查询启动、等待登录、扫描、完成、失败或停止状态。仅完成态附带结构报告。 |
| POST `/jobs/{id}/stop` | 发送空对象，停止任务并拒绝稍后返回的采集结果。 |
| POST `/jobs/{id}/save` | 提交 `base_revision` 和 `model_version`。只保存服务端生成且完整的最新报告，写入前重新核对接口声明。写入后重新读取目录核对。 |

登记 `openapi_file` 后，报告增加 `contracts`，包含已识别与已建模接口数、操作列表、对象列表和待核对项。`x-fdg-pages` 只允许关联已读取的页面模板。清单独立于页面请求许可，解析阶段不调用业务接口。

产品指纹按产品、版本和规范化后的页面、字段、接口及对象结构计算，排除企业域名、业务记录和菜单顺序。实际授权绑定另含租户、目标安装和站点规则。每次读取、保存及扫描期间都要校验绑定。模板组是显式授权的结构共享范围，模板表只含摘要键及结构类别。模板差异只在当前读取到的字段上给出建议，不会还原其他租户的字段名。

### 企业目录模拟与已接入数据建模

完整接入的 FDE 可向 `POST /api/capabilities/discovery/preview` 传入当前 `tenant` 和 `platform`（完整模拟目录 `suite`、跨域多实例 `branches`、同域多实例 `shared` 或缺页 `partial`）。返回应用标识、域名、菜单路径、候选字段和未确认的关联。检查 `complete` 与 `gaps`，缺页不能视为完整。预览不访问外网，不写入系统或样本。

`GET /api/capabilities/discovery` 单独统计当前租户已接入且可见的样本和回执。分母为当前目标可归属样本数，分子为可核对回复时点业务回执的样本数。字段和步骤可以重叠，不能直接相加。旧版 `POST /api/capabilities/discover` 继续用于解析工具描述。

一次授权内按 `(instance_id, domain, id)` 识别每个应用。两端用 `(from_instance, from_domain, from)` 与 `(to_instance, to_domain, to)` 回查，只为同一业务实例内共有的字段提出候选。目录提供实例归属，不通过名称或 URL 猜测。跨域场景的总部与分部在同一授权分区，异域同编号依然分开。多实例场景的北区和南区独立，不能串联。

逐页核对 `pages.expected`、`pages.received` 和 `manifest` 中的实例清单。只接受同一租户、同一授权范围和同一修订的页面。重复返回相同页不增加计数，缺页返回部分目录，空响应、同页冲突或版本变化返回 409，授权失效返回 403。应用声明冲突时排除对应实例并报告缺口。合并清单与实际系统、候选关系无法对账时，两套前端均拒绝展示旧草稿。草稿的 `model_version` 是当前授权内容的短摘要，忽略重复菜单和菜单顺序，只供比对，不承担授权、持久化或发布功能。

AI 类型建议采用本地朴素贝叶斯分类，用合成词表匹配名称、路径与字段，列出命中词。证据不足或分类接近时返回「待确认」。推断不能扩大授权范围或替代目录声明。

两套界面共用 `web/model-draft.js`，在已核对的扫描结果上逐条解释改名、调整业务类型和移除候选关系。多义请求先确认，本地保留原建议、菜单、字段和来源标识。系统名称调整同时反映在候选关系中。人工类型仅为草稿标记，不能改变后端工具、权限或证据统计。对话历史和撤销栈仅在本页。调整时应同时传入原始目录与当前草稿，按实例、域名和应用标识匹配原名和新名，避免重试旧指令时误改其他分区。两端通过 `draftDifferences` 从实际要保存的差异生成「调整对照」。卡片按实例筛选，对照涵盖全部实例。有范围外修改时需先回到全部实例再保存。完整的模拟目录可以显式保存个人差异。

- `POST /api/capabilities/discovery/drafts` 使用与发现相同的当前授权。请求含 `tenant`、`platform`、扫描版本 `model_version`、个人草稿基线 `base_revision`（首次为 0）和 `patch`。其中 `systems` 只允许按实例、域名和应用标识改名或指定人工类型，`removed` 只允许移除当前目录里未核验的候选关系。不可提交对话、字段、建议或新关系。
- `cap_directory_drafts` 按租户、账号、平台各保留一份最新差异。写前重新计算目录并检查版本。相同内容的紧邻重试复用原版本和审计，换页、列表调序与无方向候选的端点对换不构成新修改。旧基线写入不同内容返回 409。审计 `cap.draft.save` 只记录平台、版本和变动数量等元数据。
- 两端在保存回执后再次请求 `POST /api/capabilities/discovery/preview`，核对范围、完整目录、个人版本和差异。重新发现始终先展示原始结果。只有显式载入且再次核对通过，才将本人的 `saved_draft` 还原到页面。过期目录只返回个人版本和扫描版本，覆盖旧版须再次确认。此流程不会接通企业系统或发布模型。

- 两套前端从当前系统对象和关系计算 `liveDraftChanges`，即时预览只显示最近一步涉及的当前分区对象。输入、预览与撤销均不触发保存。
- `POST /api/capabilities/discovery/drafts/review` 只读核对。发送当前 `tenant`、`platform`、`model_version` 与旧草稿 `base_revision`。返回相同标识、`previous_model_version`、仍可复核的 `patch` 与隔离记录数 `blocked`。缺页、基线冲突或记录损坏返回 409，授权失效返回 403。可复核的记录为空时不能采用。
- 新保存的个人差异附带授权身份集合、原始应用内容和关联两端的校验信息。旧库升级新增可空列 `fingerprints`，不从新目录倒推历史依据。没有依据的旧记录仍可在相同目录手动载入，换版后全部隔离。采用前再次读目录并核对提议，任一内容或计数不一致都需重新核对。采用不写库，显式确认保存后才会覆盖。

建模草稿与大盘的统计范围不同。前者按目标分组，后者包含租户内可见但未归属目标的样本。导入样本须具备完整上下文和目标回复。核对回执时还要检查原始事件与其归属、版本和回复时点。发生冲突后保留历史事件供核查，样本详情、证据图与工具的回复时点状态均为 `UNKNOWN`，不会据此判断错误承诺。

独立结果源与内部轨迹分别授权。对新增或补交的带来源编号的结果，回读时在同一租户、目标、环境与请求下核对来源事件、修订和登记内容。任一项不符，结果为未知，批次和目标的可核对数量同时扣除该笔。恢复原登记后重新读取。普通对话不会因此获得独立源的内部事件。历史记录没有留存来源关联时不能反推原修订，未编号的合法回执沿用原判定。
