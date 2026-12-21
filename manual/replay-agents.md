# 用 MCP 和 A2A 控制语音沙盒评测

管理员部署服务后，FDE 可以为助手签发受限委托。委托绑定一个租户、项目、合同版本和已结束的评测模板。每次调用都会重新校验授权。助手只能操作委托允许的模板及其任务，不能提交新规则、外部工具、脚本、接收地址或任意通话数据。

## 接入前

1. 在工作台先完成一次评测并检查模板。为需要接入的助手单独创建委托，勾选所需工具。仅查看进度时可只给查询权限。需要发起后轮询时还要授予 `replay_get`。启动、调优和取消是独立权限。
2. 将密钥存入受信客户端的密钥库，通过 HTTP 请求头 `Authorization: Bearer <委托密钥>` 传递。禁止写进地址、查询参数、示例文件、模型提示词或日志。网页会话和 Cookie 不能代替委托。委托被撤销、过期或签发人失去 FDE 权限时，后续调用会被拒绝。
3. 本机默认服务地址为 `http://127.0.0.1:8417`。远程接入请在受控网络内配置 HTTPS、受信代理和 `FDG_ALLOWED_HOSTS`。如需远程发现 A2A 服务，设置 `FDG_REPLAY_AGENT_BASE_URL=https://agent.example.com` 并重启进程。该值只接受 HTTPS 源地址，可带端口，不含路径、用户名、查询参数或片段。未设置或格式无效时，公开卡片使用本机回环地址和 `FDG_PORT`。接入端发送凭据前请核对目标域名。
4. 两个协议都用 HTTP POST，指定 `Content-Type: application/json`。每次发送一个 JSON-RPC 2.0 对象，请求体上限 64 KiB。请求不能带查询参数。客户端若发送 `Origin`，其协议、主机和端口须与服务端看到的地址一致。

| 工具 | 必填参数 | 作用 |
| --- | --- | --- |
| `replay_list` | `{}` | 列出委托范围内可见的评测任务 |
| `replay_get` | `id` | 查询单次评测状态和汇总 |
| `replay_report` | `id` | 读取评测报告汇总 |
| `replay_run` | `template_id`、`operation` | 基于已授权的模板创建一次评测 |
| `replay_optimize` | `template_id`、`operation` | 基于已授权的模板发起沙盒调优 |
| `replay_cancel` | `id` | 取消尚可停止的任务 |

`id` 和 `template_id` 使用工作台返回的真实任务编号，只允许 1 至 128 位英文字母、数字、下划线和连字符。每个新操作生成一个独立的 `operation`，长度为 8 至 120 位，字符范围同上。请求超时后如需重试，请保持工具、模板和 `operation` 不变。JSON-RPC 的 `id` 用于匹配请求响应，A2A 的 `messageId` 用于标识消息，两者均不能替代业务幂等编号。

## MCP 客户端

使用 [MCP 2025-06-18 Streamable HTTP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)，地址为 `/api/agent/replay/mcp`。客户端应发送 `Accept: application/json, text/event-stream`。服务端返回 JSON，采用无状态模式，不分配会话编号，不提供 SSE 事件流。GET 请求返回 HTTP 405。

按[初始化流程](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle)首先发送下列请求。

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "initialize",
  "params": {
    "protocolVersion": "2025-06-18",
    "clientInfo": {"name": "quality-assistant", "version": "1.0"},
    "capabilities": {}
  }
}
```

确认协商版本后，后续请求加上 `MCP-Protocol-Version: 2025-06-18`。发送不含 `id` 的初始化通知，成功时返回 HTTP 202，响应体为空。

```json
{"jsonrpc":"2.0","method":"notifications/initialized"}
```

使用 `ping` 检查连接，使用 [`tools/list`](https://modelcontextprotocol.io/specification/2025-06-18/server/tools) 获取本次委托允许的工具及其输入格式。以下每行是单独一次 POST。

```jsonl
{"jsonrpc":"2.0","id":2,"method":"ping"}
{"jsonrpc":"2.0","id":3,"method":"tools/list"}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"replay_list","arguments":{}}}
```

需要发起评测时，将示例中的模板编号换成已授权的模板编号。此操作会创建任务。

```json
{
  "jsonrpc": "2.0",
  "id": 5,
  "method": "tools/call",
  "params": {
    "name": "replay_run",
    "arguments": {"template_id": "rp_template", "operation": "check-20261219-01"}
  }
}
```

读取 `result.structuredContent` 获取结果，`result.content` 同时提供文本形式的 JSON。先检查是否存在顶层 `error`，再检查 `result.isError`。工具执行被拒绝时可能返回 HTTP 200 和 `isError: true`。任务入队只代表已受理，收到任务编号后请用 `replay_get` 查询。

## A2A 客户端

本服务实现 [A2A 0.3.0 JSON-RPC](https://a2a-protocol.org/v0.3.0/specification/) 的非流式子集。通过 `GET /.well-known/agent-card.json` 可匿名获取服务地址、认证方式和固定技能目录。卡片不包含租户、项目、委托或任务信息。技能目录表示服务具备的能力，实际操作仍受委托限制。

向 `/api/agent/replay/a2a` 发送 `message/send`。消息角色为 `user`，只接受一个 `kind: data` 的结构化部分，数据格式为 `{tool, arguments}`。不执行自然语言指令，不读取文件或回调地址。支持异步受理和轮询，不支持阻塞等待、会话续写、历史回放、推送回调或流式传输。

```json
{
  "jsonrpc": "2.0",
  "id": "send-1",
  "method": "message/send",
  "params": {
    "configuration": {"blocking": false, "acceptedOutputModes": ["application/json"]},
    "message": {
      "kind": "message",
      "role": "user",
      "messageId": "message-1",
      "parts": [{
        "kind": "data",
        "data": {"tool": "replay_list", "arguments": {}}
      }]
    }
  }
}
```

列表查询返回 `Message`，任务清单位于 `result.parts[0].data.items`。若将 `data` 替换为 `{"tool":"replay_run","arguments":{"template_id":"rp_template","operation":"check-20261219-02"}}`，服务会创建任务并返回 `Task`，其 `result.id` 即评测任务编号。

使用真实的任务编号轮询。第二行只有在确实需要停止任务且已获取消权限时才发送。

```jsonl
{"jsonrpc":"2.0","id":"poll-1","method":"tasks/get","params":{"id":"rp_job"}}
{"jsonrpc":"2.0","id":"stop-1","method":"tasks/cancel","params":{"id":"rp_job"}}
```

| 业务状态 | A2A 的 `result.status.state` |
| --- | --- |
| `queued` | `submitted` |
| `running` | `working` |
| `completed` | `completed` |
| `failed` | `failed` |
| `cancelled` | `canceled` |

已完成任务的汇总位于 `result.artifacts[0].parts[0].data`。其他状态查看 `result.status.message.parts[0].data`。完成表示评测执行完毕，是否达到目标还要查看业务判定。沙盒评测和调优结果不代表生产规则已发布或合同已验收。

## 排错

- HTTP 401 或 403 通常与委托、工具权限、委托人身份或请求来源有关。核对后再试，不要通过增加任意权限来排错。
- HTTP 400、406、413、415 分别需要检查请求格式和协议版本、可接受的响应类型、请求大小和内容类型。
- JSON-RPC 错误 `-32601` 表示方法不受支持，`-32602` 表示参数无效。A2A 的 `-32001` 表示任务不可用，`-32002` 表示任务无法取消，`-32003` 至 `-32005` 对应不支持的推送、操作或内容类型。
- 如果收到服务内部错误或连接意外中断，先核对任务列表。需要重试创建操作时继续使用原来的业务幂等编号。工具产生的写入与结果序列化受同一事务保护，执行异常时会回滚。
