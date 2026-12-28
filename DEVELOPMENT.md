# FDG 实现约定

按[贡献指南](CONTRIBUTING.md)准备 Python 3.12、Node.js 22.14 以上的 22.x 版本、npm 和 Make。请在项目根目录运行下列命令。首次使用请确认演练目录尚未使用、两个端口均空闲。命令仅对本次进程关闭正式回放通知。

```sh
FDG_DATA_DIR="$PWD/var/contributor" FDG_PORT=8418 PORT=3001 FDG_REPLAY_CHANNELS_FILE="" make dev
```

等终端显示开发地址后，打开 [Next.js 开发入口](http://127.0.0.1:3001/)。在本机查看 `var/contributor/initial-accounts.txt`，使用 `fde` 登录。重用目录会接续上次进度。若启动失败，先核对终端错误、目录与端口，修正后重新运行原命令。不要把开发进程连到工作库。

用 `make verify` 完整检查，或在另一个终端运行 `make watch` 自动重测。监听范围包含源码、根目录与 `docs/`、`manual/` 直属的 Markdown 文档、工作流配置和 `.gitignore`。验收还会读取流程设计样例、[示例交付定义](examples/delivery.json)和飞书离线模拟模块。修改、移除或恢复这些文件会触发重测，生成的报告与巡检日志则不会。单端口运行、测试隔离和验收条件见[工程手册](manual/06-engineering.md)。

## 离线核对业务建模

在项目根目录用 Node.js 22.14 或更高的 22.x 版本运行 `node --test frontend/scripts/test-model-draft.mjs`。测试以合成目录核对同名澄清、跨区调整、个人草稿和保存回读，无需安装前端依赖、启动后端或准备录音。运行 `npm --prefix frontend run test:planner` 可一并验证规划逻辑。页面、授权和数据库行为仍需按上文进行完整验证。

## 后端

运行测试前，在独立临时目录设置 `FDG_DATA_DIR`，再导入 `fdg.main`。默认应用在导入时绑定目录，启动时若配置已变化或为空，会在数据库初始化和后台任务启动前拒绝运行。要切换目录，请重启进程。测试夹具可用 `create_app(path, testing=True)` 明确传入临时 SQLite 文件。模拟启动器时应拦截 `uvicorn.Server.run`，并在临时子进程中测试真实启动与退出。

Python 3.12、FastAPI 和 SQLite。主服务为 `fdg.main:app`。响应直接返回对象或数组。Python 统一从 fdg.core import get_db, actor, require, audit, now, uid, dump, load。各模块 router=APIRouter(prefix="/api/reviews" 或 "/api/capabilities" 或 "/api/optimization")，init(db) 只初始化自有表，可用 CREATE TABLE IF NOT EXISTS，主表和出厂数据已存在。不要依赖其他模块私有表。全局 API 将使用当前会话的租户，禁止信任 body 里的 tenant 和角色，所有 FK 引用也要限定租户。
    
    @router.get('/x')
    def x(u:dict=Depends(actor), db:sqlite3.Connection=Depends(get_db)):
        require(u,'fde','admin') # 角色任选，失败 HTTPException 403
        audit(db,u,'campaign.create','obj-id',{'count':2})
        return {'items':[]}

get_db 自动事务，行 sqlite3.Row，写事务会串行化，成功提交异常回滚。now() 返回 UTC ISO8601 字串含 +00:00，uid() 或 uid('prefix') 随机文本，dump(object) JSON 字串，load(json_text, default=None) 返回 Python 对象，audit(db,u,action,resource,detail=None)。如用 executescript 仅限 init，别手动 commit。u 是 dict，至少含 id (全局字符串),name,username,role,tenant (租户 id 字串),tenant_name，mode ('full'/'io'),is_agent (bool)。角色 admin,fde,expert,arbiter,owner,approver,auditor。角色独立：admin 租户管理兼接入配置，fde 有问卷发起和业务调优权，expert 只做被指派的独立盲标/评，arbiter 仲裁，owner 金标复核，approver 业务审批，auditor 审计。admin 不自动继承业务读取和发起权限。外部 AI 是限权代理，将由主服务只放行显式开放路由。
    
    tenants(id TEXT PRIMARY KEY,name TEXT,mode TEXT,industry TEXT,created_at TEXT)
    users(id TEXT PRIMARY KEY,username TEXT UNIQUE,name TEXT,password_hash TEXT,active INTEGER)
    memberships(tenant TEXT,user_id TEXT,role TEXT,PRIMARY KEY(tenant,user_id))
    samples(tenant TEXT,id TEXT,title TEXT,turns INTEGER,score REAL,uncertainty REAL,tags TEXT,chat TEXT,outputs TEXT,trace TEXT,meta TEXT,revision INTEGER,created_at TEXT,PRIMARY KEY(tenant,id))
    gold(id TEXT PRIMARY KEY,tenant TEXT,sample_id TEXT,revision INTEGER,expectation TEXT,evidence TEXT,source TEXT,created_at TEXT,UNIQUE(tenant,sample_id,revision))
    targets(tenant TEXT,id TEXT,name TEXT,kind TEXT,mode TEXT,config TEXT,created_at TEXT,PRIMARY KEY(tenant,id))

tags JSON 字串列表。chat JSON 数组，每项 {"turn":1,"role":"user"或"assistant"或"event","text":"..."}。outputs 为 JSON 数组，两个候选字符串。trace JSON 对象，如 {"state":{"date":"周六","time":"09:00"},"checkpoints":[{"turn":2,"field":"date","actual":"周六","expected":"周日","visible":false}]}，io 租户为空对象，绝不返回隐藏信息。meta JSON 对象 {"cutoff":2,"question":"用户希望改到何时？","fields":["日期","时刻"],"complete":true,"family":"MC-01","status":"PENDING","response":"已预约成功","holdout":false}，cutoff 表示允许盲标看到的最后一个 user 轮次（包含当轮 user，排除当轮 assistant 与后文），complete=false 表示缺证，status 为实际业务状态。非全量接入 status 设为 UNKNOWN。请在所有检索/派送中排除 meta.holdout=true。gold 由 reviews 模块冻结写入，expectation 是 JSON 对象，evidence 是 JSON，source 为活动 id。targets 的 mode 也是 full/io，config JSON。主表由我创建。每租户默认有目标 service、booking（io 仅 service），样本 MC-01、LC-07、MC-02、MC-03（io 仅 MC-01）。后端我提供 fdg.core.sample_dict(row) 将样本 JSON 列解码为 dict。各模块根据身份裁剪后再返回。租户 id jc、hl。用户 id 与 username 都是 fde、admin、expert1 到 expert6、arbiter、owner、approver、auditor，正常启动会随机生成本机初始密码，测试夹具使用独立临时库。测试用 tests/support.py 中 from tests.support import client_for, fresh_app，app=fresh_app() 独立临时库，c=client_for(app,'fde',tenant='jc') 取得已登录 TestClient，自动带 CSRF 和当前租户头。不要在导入阶段做真实 I/O。db 需要直接查询用 with app.state.connect() as db:。各自执行 python3 -m pytest tests/test_自己.py。若有测试依赖请告知。
    
## 指标契约、任务与进度

[项目交付](manual/11-delivery.md)沿用主应用的 FastAPI 模块装配、租户身份、单写事务和 SQLite。入口为 `fdg/delivery.py` 与 `/api/delivery`。`delivery_store` 集中管理操作号、事件和待办。新版本和写入修订号分开，写请求须携带原修订及独立操作号。相同账号、租户和操作号只能重读相同请求的回执，当前权限在读取时重新核实。

- [交付 DSL](docs/delivery-dsl.md) 的入口是 `POST /api/delivery/preview`。预览与启用共用 `_validate_plan`，只读预览不创建项目或回执。`delivery_dsl` 定义封闭的模块集合、来源绑定和动作投影。前端 `web/delivery-modules.js` 复用同一组渲染器生成预览与实际提交表单，`web/delivery-evaluate.js` 调用已有样本评测和通用调试。扩展模块时请同步修改模型、页面、凭据校验和双前端用例，保留旧定义与操作号的兼容性。
- `delivery_tasks` 校验任务图，按权重和实时凭据核算进度。`delivery_evidence` 复用实际提交时的权限与版本检查，为执行人筛选最近可用的内部凭据。语音来源绑定 `voice_contracts` 的项目与版本，复用原全期统计。修订时保留原版，启用后冻结归档进度，新版本不继承验收。
- `MetricDefinition` 用 `north_star` 和 `guards` 表达指标，`tasks[].metrics` 绑定任务。旧版 `signatory` 和 `clauses` 由原模型解析，不能改变旧版回执摘要。默认五项任务汇入独立复测，演练完成与正式验收单列。
- `web/delivery-metrics.js` 处理回执导入、逐笔编辑、预览和定位。`POST /api/delivery/contracts/{id}/{version}/outcomes/preview` 只读，登记 `assess` 时复算并核对摘要。原始行不入库。回执更新后重新检查复测，不增加表或字段。同步维护 [DSL](examples/delivery.json)、[回执](examples/outcomes.json) 与 [FDE 操作示例](docs/delivery-dsl.md)。
- 详情和任务评测按版本请求 `/workspace`，列表用游标翻页。`delivery_recent` 和 `delivery_open_work` 支持目录与未结待办查询。`make benchmark-delivery` 可复测[请求、页面与存储开销](manual/05-performance.md#指标契约列表与详情)。
- `delivery_hooks` 从调优、语音工作流和通用复调的原事务登记待办。首次升级记录各来源的历史上界，按批次回读旧记录。`delivery_imports` 可查处理位置和跳过数量。回读不会重提任务。`delivery_work` 验证授权、后继快照、独立核准和原问题单版本。快照仅使用开发集可见的来源。
- `delivery_site` 依据现有授权绑定确认字段及状态。`delivery_promotion` 将外部处置记录与隔离实验分开。`delivery_dates` 先调用只接收用户轮次和时间参数的 `date_rules`，再对照原检查点。专用的 `date_acceptance` 只返回汇总验收回执。
- 服务开启后台工作时，启动和每 15 秒先核对活动实验，再独立核对历史待办、失效审批、到期观察窗、日期修订和指标依据。禁用工作线程的测试应显式调用 `optimization.sweep(db)` 和 `delivery.reconcile(db)`。读操作也会实时核算有效进度。
- `frontend/components/Delivery.tsx` 提供独立的 React 路由、导航和可筛选的交付日程。详情、编辑器和待办与原生入口共用 `web/delivery*.js`，按当前路由绑定同源 API 和对话框。相关用例见 `tests/test_delivery_*.py`、`tests/browser/test_delivery.py` 和 `tests/next/test_delivery_workspace.py`。

## Next.js 前端

入口为 `frontend/app/page.tsx`。新页面使用严格 TypeScript 和 React 组件，在 `frontend/lib/navigation.ts` 声明角色入口，并在 `frontend/components/Workbench.tsx` 按需引入。通过 `frontend/lib/api.ts` 访问同源 API。写操作使用服务端校验的版本或幂等键。样式优先使用 CSS Modules，新增主流程同步补充 `tests/next` 的桌面和移动端用例。导航只控制可见性，权限必须在后端复查。

## 原生模块兼容接口

`web/` 中既有模块通过 `frontend/components/ModulePage.tsx` 挂载。模块导出 `export async function render(ctx)`，由主程序按 hash 第一个路径段加载并提供独立容器。ctx = {root:HTMLElement 独立路由容器, user:{id,username,name,role,tenant,tenant_name,mode}, view:'reviews'等,hash:'invite/xxx' 无前导#, api:async(path,options={})=>json, toast:(message,type='info')=>void, go:hash=>void, esc:安全转义函数, refresh:重新渲染}。api 用完整 /api/...，例 await api('/api/reviews',{method:'POST',body:{name:'...'}})，body 是普通 JS 对象自动转 JSON，错误 throw Error 中文 detail，非 JSON 可用 FormData。子路由可取 ctx.hash.split('/')。独立 #invite/<id> 登录后无遮罩，不提供租户/角色切换。模块放真实样本预览、选择、凭证等，勿用浏览器弹窗 alert/prompt。CSS 需按模块命名空间限制在 .rev- / .cap- / .opt- 等，不污染主应用。
    
主框架侧栏 216，浅灰背景 #f5f7fb，白色顶栏，正文 padding 26px，自适应。全局 CSS .page-head (flex 两端对齐) 包 h1 24px 与 p 灰色说明，.panel (白底 1px 线、12圆角、20内边距)，.row (flex center wrap gap10)，.stack (grid gap16)，.grid2、.grid3，.muted，.badge、.badge.good/warn/bad，.btn、.btn.primary/.danger/.ghost，.field (label + input/select)，.table-wrap 包 table，自适应。按钮和 input 直接写标签默认带基本样式。变量 --brand:#2359ce，--ink:#192d48，--muted:#62748e，--line:#dfe6ef，--bg:#f5f7fb。中文面向业务使用者，明确本地隔离环境，不许伪造通知/审批/统计。
