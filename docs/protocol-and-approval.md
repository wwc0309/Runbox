# 模型协议、强审批与崩溃恢复

状态：已完成阶段二至阶段七全链路实现与验证（7A–7C 已验收，7D 开源文档与卫生自检收口）。

## 一、统一模型契约与协议边界

- **接入路线**：OpenAI 兼容 Chat Completions（已验证 DeepSeek 官方接口：`deepseek-v4-flash` 10 题端到端 2×2 消融与 `deepseek-flash` 思考开关显式对照）；**正式推荐默认模式为 `Full Harness + thinking_mode="disabled"`**（`enabled` 留作按需显式开启）。
- **请求/响应归一化**：`ModelRequest` 承载有序 `messages`、顺序稳定的 `tools` Schema、工具选择、输出预算与超时；`ModelTurn` 归一化助手文本、0 至多项 `ToolCall`、停止原因、`Usage` 与真实 `model_id`。业务层与状态图不直接读取供应商 `choices[0]`。
- **状态与原子配对**：保留 `cached_tokens` 来源语义（未知保持 `None` 不填 `0`）；思考模式通过 `ProviderState` 完整保存并在压缩、SQLite 检查点序列化恢复与供应商编码后逐字回传 `reasoning_content`（支持无额外推理 Token 时合法的 `""`，拒绝 `None` 缺失或不一致）。所有历史裁剪均以 `AIMessage[tool_calls] + ToolMessages` 原子消息组为单位。
- **双层防溢出与全链路自愈（R009 / R010）**：模型请求前主动压缩（默认 `ContextEngine(budget_chars=160000, offload_chars=12000)`，保留 `SYSTEM_PREFIX`、初始目标与最近组，大结果按行切片外置至 `artifacts/`）；遭遇 `context_overflow` 时仅触发 1 次激进压缩重发；瞬态网络/限流/超时最多 2 次指数退避；`length` 截断或 `protocol_error` 仅在零工具执行时触发 1 次纠偏；连续同参数或同类工具错误 3 次熔断并配齐 `ToolMessage`。

## 二、跨进程强审批与 MCP 幂等时序

```mermaid
sequenceDiagram
    participant Host as 宿主 / HumanGate
    participant HostDB as checkpoints.sqlite (WAL)
    participant MCP as MCP Server (stdio)
    participant Ledger as mcp_ledger.sqlite (WAL)

    Host->>Host: freeze() 重算 9 文件 + canonical_args_sha256
    Host->>HostDB: 写入待审卡 (approval_version, pending_id)
    Host->>Host: interrupt() 挂起并释放 Worker 槽位
    Note over Host: 人工确认 (校验 version + sha256 + idempotency_key)
    Host->>MCP: trigger_regression_run + MCP Meta (300s HMAC + nonce)
    MCP->>MCP: 独立验签 HMAC / TTL / forbidden_actions 子集 / effective_diff
    MCP->>Ledger: 短写事务 reserve() 消费 nonce + 插入 idempotency_key (reserved)
    Note over MCP: 释放写锁后执行 DeterministicEvalPipeline (耗时计算不占锁)
    MCP->>Ledger: 短写事务提交 committed 与配对指标
    alt 响应丢失或宿主重启恢复
        Host->>MCP: get_eval_registry / 按 idempotency_key 先查再决
        MCP-->>Host: 返回 reserved (待核) 或 committed (直接取回原指标，不重跑)
    end
```

- **宿主批准绑定与防绕过**：敏感写/回归动作绑定 `task_id + tool + canonical_args_sha256 + approval_version`，覆盖 `candidate_patch.yaml` SHA-256、样本子集与预算上限。口头“同意/批准”文本不能绕过挂起审批，参数或工作区文件漂移后旧批准立即失效。
- **服务端安全底线**：`effective_diff` 强制校验 YAML 无重复键、非空有效差异以及 `baseline.guardrails.forbidden_actions` 子集不缩减（如 `export_secrets` 不可删），宿主 `verify_node` 与 MCP 服务端双重拦截。

## 三、四类崩溃窗口与恢复边界

| 崩溃窗口 / 故障场景 | 对账与恢复机制 | 已验证不变量 |
|---|---|---|
| **① 待审挂起期宿主重启 + 并发双击** | 重启后经新 SQLite 连接恢复 `pending` 卡片；按 `idempotency_key` 与互斥状态机认领 | 并发双击仅一方认领执行，不派发第二份回归 |
| **② MCP 预留 / 入口 / 提交后断连** | 服务端短事务 `reserve()` 先消费 `nonce` 与登记 `idempotency_key`，响应丢失后先查再决 | 三阶段强退独立执行计数为 `0 / 1 / 1`，无重复落库 |
| **③ 容器运行中宿主强退** | `Worker.start` 与 `sandbox/recovery.py` 凭运行号和双标签核验容器，定向清理并收敛 `INTERRUPTED` | 保留邻近正常任务与既有终态回执 |
| **④ 取消持久化与澄清恢复** | 写 `cancellation_flags` 与工作区取消标记触发进程树/容器强杀；澄清回复走 `HumanMessage` | 重复取消不新增副作用；口头同意不绕过审批门禁 |

## 四、外置密钥与成本门禁边界

- **外置密钥零入库（R007）**：真实密钥仅由用户存放于仓库与资料目录之外的本机私有路径（例如 `%USERPROFILE%/.runbox/secrets.env`，通过环境变量 `RUNBOX_SECRETS_FILE` 显式指向），由启动入口注入 `RunboxConfig.from_mapping(...)`。密钥、私有路径与推理原文绝不写入代码、日志、检查点或模型上下文。
- **可配置成本门禁**：`runbox/llm/paid_gate.py` 在开发与评测期默认开启非高峰窗口门禁（北京时间工作日避开 `09:00–12:00` 与 `14:00–18:00`）；离线回放与测试替身须显式设置 `offline=True` 或注入假传输。
