# 05　后端性能与并发验证

在项目根目录运行以下命令。每次都会创建独立的临时 SQLite 库，结束后清理。HTTP 模式只监听本机随机端口，不会连接正在使用的工作区。

```sh
python3 -m pytest -q tests/test_performance.py
python3 scripts/benchmark.py --samples 1000 --requests 40 --concurrency 4 --max-p95-ms 400
python3 scripts/benchmark.py --transport http --scenario mixed --samples 10000 --requests 150 --concurrency 12 --max-p95-ms 400
python3 scripts/benchmark.py --transport http --scenario mixed --samples 10000 --requests 500 --concurrency 40 --max-p95-ms 400
python3 scripts/benchmark.py --transport http --scenario mixed --samples 10000 --requests 500 --concurrency 40 --distinct-users --attempts 3 --max-p95-ms 400
```

第二条命令通过 HTTPX 在进程内调用 ASGI 接口，适合快速回归。后三条命令启动 Uvicorn，经过本机 TCP 和 HTTP 协议栈，测量不同压力下的并发读写。可用 `--min-rps` 设置每秒请求数下限。任一响应非 200、会话视图错配、样本隔离计数错误、写入条数不符、实测吞吐低于下限或 P95 超过上限，脚本都以非零状态退出。默认的 400 毫秒用于发现明显退化。部署时需按目标机器、数据规模和流量形态制定预算。

## 测量口径

脚本以 FDE 登录，先预热一次工作台。建库、登录与预热排除在计时外。每 20 条新增样本中有一条独立留出样本及同族一条记录，工作台须排除两者。新增 1,000 条时，智能客服运营应可见 904 条，新增 10,000 条时应可见 9,004 条。工作台响应还包含智能质检中心的独立汇总。

- `dashboard` 持续读取 `GET /api/dashboard`，包含会话校验、权限核实、数据库查询和响应序列化。
- `mixed` 每 5 次请求执行 1 次 `POST /api/samples/MC-01/evaluate`，其余读取工作台。结束后核对已提交的评测记录数。
- 默认各客户端共用一个 FDE 会话。`--distinct-users` 为每个并发客户端创建一个独立的演练账号，逐个登录同一租户。两种方式都逐条核对大盘响应的 `X-FDG-View`。输出中的 `users` 是账号数，`read_p95_ms`、`write_p95_ms` 分别统计选中轮次的读、写请求。没有对应请求时显示 `null`。
- P95 和 P99 采用最近秩法。计时从客户端发出请求到收完响应。各并发客户端收到响应后才发下一次请求。
- `--attempts` 指定独立重复测量次数，每次使用全新的临时库。干扰只会让延时变长，不会让请求快于代码本身，因此延时取最快一次的 P95；正确性要求每次都成立，任一次出现非 200、计数不符或错误即失败。输出中的 `p95_ms_all` 保留全部次数，偶发变慢仍可在证据中看到。验收闸门固定使用 3 次：同一提交在共享 runner 上两次实测 P95 为 324.32 与 412.57 毫秒，单次测量不足以区分代码退化与机器抖动。

## 本机实测记录

2026 年 12 月 19 日，Python 3.12.6，SQLite 3.45.3。下表为指定条件下的单次运行，均无错误响应。

| 场景 | 新增样本 | 并发数 / 请求数 | 吞吐（请求/秒） | P50（毫秒） | P95（毫秒） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 改动前，ASGI 工作台 | 1,000 | 4 / 40 | 0.45 | 8,761.41 | 9,996.33 |
| 改动后，ASGI 工作台 | 1,000 | 4 / 40 | 506.66 | 7.77 | 9.16 |
| 改动后，本机 HTTP 工作台 | 1,000 | 4 / 40 | 427.26 | 8.97 | 13.17 |
| 改动后，本机 HTTP 混合读写 | 10,000 | 12 / 150 | 421.12 | 30.27 | 45.55 |
| 限制并发读之前，本机 HTTP 混合读写 | 10,000 | 40 / 500 | 274.63 | 70.59 | 517.86 |
| 限制并发读之后，本机 HTTP 混合读写 | 10,000 | 40 / 500 | 371.00 | 125.37 | 142.09 |

40 并发时，未限制并发读的两次混合测试 P95 为 517.86 和 618.54 毫秒。限制并发读后，部分短请求会排队，中位延迟上升。尾延迟和总吞吐均有改善。可在最后一条命令前添加 `FDG_READ_CONCURRENCY=40`，对照同一版程序在不同并发读上限下的表现。

另做一次较长的混合读写检查，运行期间同机还在执行后端回归。40 并发发送 5,000 次请求，其中 4,000 次读取大盘、1,000 次写入评测。所有响应均为 HTTP 200，入库记录数核对通过。吞吐量为 292.09 请求/秒，P50 为 161.83 毫秒，P95 为 189.93 毫秒，P99 为 211.37 毫秒。该轮存在额外负载，不能用来单独推断请求总量对速度的影响。复现命令如下。

```sh
.venv/bin/python scripts/benchmark.py --transport http --scenario mixed --samples 10000 --requests 5000 --concurrency 40 --max-p95-ms 400
```

这些数据只描述本机合成负载。压测客户端与服务端共享机器，未覆盖公网延时、浏览器渲染、大批导入、外部模型调用及持续高写入。生产容量需单独验证。

## 工作台并发读写复测

2026 年 12 月 24 日，同一台双核配额的共享环境，Python 3.12.14，SQLite 3.53.1。基线为 `a4eb640` 的文件树，与 `fc8d920` 一致。两版使用相同的压测脚本、临时库和本机 HTTP，新增 10,000 条样本，三轮独立测量。表中为各轮 P95，单位为毫秒。500 次请求包含 400 次读取和 100 次写入。

| 账号 / 并发 / 请求 | 基线三轮 | 优化后三轮 |
| --- | --- | --- |
| 1 / 12 / 150 | 232.43、219.41、331.46 | 94.42、270.90、91.88 |
| 1 / 40 / 500 | 1,186.78、879.78、841.80 | 318.43、215.45、365.26 |
| 40 / 40 / 500 | 874.27、902.94、921.32 | 258.70、450.06、436.86 |
| 1 / 40 / 5,000 | 未测 | 307.46、311.22、281.79 |

每轮均核对会话视图、可见样本数和评测落库数。40 个账号独立登录时，有两轮超过 400 毫秒。按最快一轮通过检查，不能保证每一轮都达标。上表没有计入登录、冷启动和浏览器渲染，也不能据此推断语音模型的推理速度。

### 单独复核样本汇总

下面的测试在同一读事务内交替执行原始汇总和带版本检查的复用路径，逐轮校验所有计数与分布。复测的 100 轮中位数分别为 5.251 和 0.012 毫秒。版本变化后的第一次读取仍需重新汇总。这项局部测试不包含登录校验、实时统计和 HTTP 传输。

```sh
python3 - <<'PY'
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from fdg import workbench
from scripts.benchmark import create_app, generate

with TemporaryDirectory() as root:
    app = create_app(Path(root) / "counts.sqlite3", testing=True, workers=False)
    generate(app, 10000)
    with app.state.connect() as db:
        def scan():
            return dict(workbench._sample_totals(db, "jc", True))

        def hit():
            mode, stamp = db.execute("""
                SELECT t.mode, v.stamp FROM tenants t
                LEFT JOIN dashboard_sample_versions v ON v.tenant=t.id
                WHERE t.id=?""", ("jc",)).fetchone()
            return dict(workbench._dashboard_totals(db, app.state, "jc", mode, stamp))

        expected = scan()
        assert expected["samples"] == 9004 and hit() == expected
        times = {scan: [], hit: []}
        for i in range(100):
            for run in ((scan, hit) if i % 2 == 0 else (hit, scan)):
                start = perf_counter_ns()
                result = run()
                times[run].append((perf_counter_ns() - start) / 1e6)
                assert result == expected
        print({run.__name__: median(values) for run, values in times.items()})
PY
```

## 并发和查询设计

- 同一事件循环内，同时等待同一租户大盘的请求最多 32 个共用一次读事务。已有 8 个以上请求等待写入时，每批最多读 4 个，避免短时间内放行过多读请求。不额外等待凑批，开始读之前确定这一批请求。后来者读取下一份快照。每个请求单独检查会话、成员资格、角色和租户，个人引导、问卷待办和租户列表按已核验的身份生成。响应只在这一次读取中复用。
- 跨请求只复用样本数、可核验数、高优先数和两个分布。每个应用最多保留 256 个租户的统计。租户模式和 `dashboard_sample_versions` 中的版本同时匹配才可使用。样本、目标、导入批次、请求关联或来源事件变更时，SQLite 触发器在同一事务内更新版本。回滚、其他进程的提交和跨租户迁移都服从数据库快照。问卷期限、评测数和操作记录仍随每批请求读取。
- `eval_scope` 索引记录租户、样本和报告是否只含输入输出。大盘按样本汇总历史评测次数，再检查留出家族和当前证据权限。撤回完整证据访问时，只计入仍有权限的输入输出报告。升级首次启动需要建索引，大量导入会多写版本标记。应在备份副本上核对启动耗时、磁盘余量和导入耗时。

- SQLite 使用 WAL 模式。读取保持事务快照，写入可在已有读事务时提交。每个事件循环默认允许四个并发读事务和一个写事务，可用正整数环境变量 `FDG_READ_CONCURRENCY` 调整读并发。HTTP 请求在取得配额后才打开事务，处理结束时先提交或回滚再发送响应。慢客户端不会在传输时占用事务。多进程和后台任务仍由 SQLite 事务协调。数据库繁忙时接口返回 503 和 `Retry-After`。仅对具备幂等保障的请求自动重试。
- 每个应用的每个事件循环最多并行处理 4 个模型推理请求。调用适配器前先提交预留并释放写入名额，收到结果或超时后重新取得写入名额处理结算。等待期间可查询原操作、预留其他操作或提交评测。模型预检、模型回执与导入批次回查使用只读事务。回执未确认时应先按原操作号核对，避免重复调用。
- 密码校验和新密码哈希在写事务外执行，同一事件循环最多并发四组登录或改密运算。进入写事务后复查账户、密码版本和必要的会话权限，防止并发撤权后继续签发会话。
- 工作台在 SQL 中汇总样本，独立计算该租户的留出家族集合，只解码优先级最高的六条。问卷领取、状态检查、草稿和复核只加载相关样本，同时检查整个租户的留出家族。问题单历史按当前页批量读取。评测只加载所需字段的最新规则。
- `GET /api/samples` 与 `GET /api/cases` 支持 `limit=1..500`、`offset` 和 `q`。省略分页参数保留原有全量数组接口。样本可用 `filter=all|priority|long|missing`，传入 `include_total=true` 时以 `X-Total-Count` 返回筛选后的总数。问题单可用 `state` 和精确的 `id` 筛选。字段历史可按 `GET /api/rubrics?field=时刻` 查询最近 100 个版本。
- SQLite 仍然只允许一个写事务。数据目录应放在本机文件系统。在线备份使用 SQLite 备份接口，避免仅复制主数据库文件导致遗漏 WAL 中已提交的记录。
