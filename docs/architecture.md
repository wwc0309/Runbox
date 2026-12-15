# Runbox 系统架构

状态：已完成阶段一至阶段七全链路工程实现、De-staging 重构与实测验收（Prompt 版本 `runbox-harness-v2.0`）。

## 一、总体分层架构

```text
Web Console (/sessions/:sessionId, frontend/dist) / CLI (runbox)
   │  REST + SSE (Last-Event-ID 断点续传 + 安全点 Steering)
   ▼
FastAPI 单实例服务 & 有界工作线程池 (server/, 4-slot Async Worker, 21 条路由)
   │
   ▼
显式 StateGraph 内核 (runtime/: build_loop / build_pev / HumanGate)
   ├── ModelAdapter (llm/: OpenAICompatibleAdapter, ProviderState, PaidCallGate)
   ├── ContextEngine (context/: 静态前缀 v2.0, 160K 预算原子压缩, 12K 外置, <untrusted_data>)
   ├── 统一工具执行器 & 策略 (runtime/tools.py, evalops_tools.py, human.py)
   │     ├── Workspace (workspace/: 5 只读/哈希写改工具, 防穿越与软链逃逸)
   │     ├── Sandbox (sandbox/: AST 预检 + 不可变快照 + 受限 Docker / Windows 进程组降级)
   │     ├── Skills (skills/: badcase_attribution / regression_gate 渐进按需加载)
   │     ├── Independent Audit (audit/: 只读隔离上下文 delegate_audit, sub_max_steps=8)
   │     └── MCP Client & Server (mcp/: stdio 跨进程 HMAC + Nonce 验签与幂等回归)
   └── 持久化与可观测 (storage/: 8 表 SQLite WAL + trace/: 7 类 Span 与 0-Token 只读 Replay)
```

## 二、显式 PEV + HumanGate 图路由

```mermaid
flowchart LR
    START([START]) --> Plan["plan_task (注入静态前缀与工作记忆)"]
    Plan --> Exec["execute (Collector.before 安全点注入 + 160K 主动压缩 + 模型调用)"]
    Exec -->|tool_calls| Tools["tools (7/9 工具执行 + 12K 大结果外置 + 3 次同错熔断)"]
    Tools -->|running| Exec
    Exec -->|delegate_audit 空参单发| Audit["audit (只读私有目录 / sub_max_steps=8)"]
    Audit -->|running| Exec
    Exec -->|trigger_regression_run| Prep["prepare (freeze 重算摘要 + 创建待审单)"]
    Prep --> Wait["wait (LangGraph interrupt 挂起并释放 Worker 槽位)"]
    Wait -->|approve| Disp["dispatch (签发 300s HMAC+Nonce -> stdio MCP 回归)"]
    Wait -->|reject/cancel| Exec
    Disp --> Exec
    Exec -->|澄清请求：...| Q["question_node (挂起等澄清)"]
    Q --> Prep
    Exec -->|STOP draft| Verify["verify (核验 effective_diff + 同版通过审计回执)"]
    Verify -->|needs_revision| Exec
    Verify -->|completed / terminal| END([END])
```

## 三、11 项受控工具与 MCP Resources

| 分区 | 工具 / 能力 | 核心边界 |
|---|---|---|
| 工作区 5 项 | `list_files` / `read_file` / `search_files` / `write_file` / `apply_patch` | 路径白名单、拒软链逃逸、`apply_patch` 强绑定 `expected_sha256` |
| 受限执行 2 项 | `run_python` / `get_execution` | AST 预检 + 只读 `/input` 快照 + 断网非特权只读根 Docker（OOM `137` 标 `suspected`） |
| 渐进技能 1 项 | `load_skill` | 仅在 `SYSTEM_PREFIX` 注入目录元数据，按需加载 `badcase_attribution` / `regression_gate` |
| 独立审计 1 项 | `delegate_audit` | 空参单发（禁混批）；无写入/执行/递归权，隔离历史偏差，独立返回 JSON 核验回执 |
| MCP 业务 2 项 | `get_eval_registry` / `trigger_regression_run` | 敏感回归须人工审批 + 跨进程 HMAC/Nonce 验签 + SQLite WAL 同事务幂等落库 |
| 扩展协议资源 | MCP Resources | 提供只读评测规范与 Schema 视图，不重复计为工具，不采用 SEP-2640 |

## 四、核心服务与可观测主干（Stage 6 定版）

1. **有界 Async Worker（`server/worker.py`）**：`Worker.start` 启动先对账上次遗留 `running` 任务并收敛 `interrupted`（不盲目重派）；4 个固定工作线程按会话互斥认领任务，图命中 `interrupt()` 后立即退出释放线程。
2. **安全点 Steering（`trace/collector.py`）**：`Collector.before` 在每次压缩和请求前校验 `atomic_message_groups`，仅当末尾为已配对 `ToolMessage` 时才按入队序注入排队 `HumanMessage`。
3. **`Last-Event-ID` 双防丢 SSE（`server/sse.py`）**：以 SQLite WAL 为唯一真源，`Bus` 维护跨线程唤醒位与单调 `generation` 代数，先登记后查并在通知丢失时超时重查，终态判断在同一短读事务中完成。
4. **7 类 Span 与 0-Token Replay（`trace/`）**：严格区分沙箱执行失败与 `get_execution` 查询失败；`replay()` 以 `?mode=ro` 只读打开 `host_runtime.db`，校验连续 `seq` 与文件 SHA-256，零模型与零容器副作用还原步骤切片。

## 五、模块目录一览

- `domain/`：领域契约、执行上下文与错误分类。
- `llm/`：手写 OpenAI 兼容适配器、`ProviderState` 回传、原子组校验与 `PaidCallGate`。
- `context/`：静态前缀 `runbox-harness-v2.0`、`<untrusted_data>` 隔离、`ContextEngine` 与 `WorkingMemory`。
- `workspace/` & `sandbox/`：安全工作区 I/O、AST 预检、Docker/子进程执行与崩溃恢复对账。
- `skills/` & `audit/`：本地渐进 Skills 与只读隔离审计员。
- `security/` & `mcp/`：HMAC 签名、Nonce 防重放、stdio MCP 客户端与独立业务服务端。
- `storage/`、`server/`、`web/`、`trace/`：8 表 SQLite WAL 存储、FastAPI 4 槽 Worker 与 SSE、静态前端托管、Span 与 Replay。
- `evalops/`、`runtime/`、`cli/`：确定性评测管线、显式图编排、统一 CLI 入口（`analyze`/`audit`/`regression`/`serve`/`replay`）。
