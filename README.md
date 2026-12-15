# Runbox

**Runbox** 是一个面向真实工程落地的**可控 Agent 执行与可观测 Harness 内核＋EvalOps 评测归因工作台**。

`Python 3.14` · `Explicit StateGraph + SqliteSaver` · `Restricted Docker` · `MCP (stdio + HMAC/Nonce)` · `FastAPI + Last-Event-ID SSE` · `React + TypeScript`

> 在受控 EvalOps 10 题冻结基准上，**完整 Harness（`9/10`, `90.0%`）相对同条件裸 ReAct 基线（`2/10`, `20.0%`）净提升 +70 个百分点（配对 `7 胜 0 负 3 平`）**；28 项全量离线故障评测 **28/28** 通过；全仓自动化测试 **305/305** 通过。

---

## 为什么做 Runbox（核心问题与解法）

通用 `create_react_agent` 模板往往把提示词拼装、上下文裁剪、工具执行与状态恢复黑盒耦合，一旦进入长链路任务就会在协议回传、上下文失忆、沙箱越权和断连重复执行处失控。Runbox 用四条清晰边界把控制权收归宿主：

1. **可控状态机与双层防溢出**：用显式 `StateGraph + SqliteSaver` 自建 `ModelAdapter`、上下文策略与工具执行器；固定 `SYSTEM_PREFIX` 保持 KV-Cache（实测缓存命中 **86.1%**），以完整 `AIMessage[tool_calls] + ToolMessages` 原子组裁剪，配合 **160K 字符主动压缩 + `context_overflow` 单次激进兜底** 与全链路自愈（瞬态退避、截断纠偏、三连同错熔断）。
2. **数据隔离与受限容器沙箱**：外部日志与工具返回经过 `<untrusted_data>` 同源隔离；`run_python` 先过 **AST 静态预检** 再挂载不可变只读 `/input` 快照进入**断网、只读根、非特权、资源限额 Docker**（OOM 退出码 `137` 标 `suspected`；提供显式隔离标志的 Windows 进程组降级路径）。
3. **独立审计与跨进程强审批**：主代理修改 `candidate_patch.yaml` 与归因报告后，必须空参单发 `delegate_audit` 由只读干净上下文核验，再过宿主 `verify_node` 校验真实生效差异与安全禁项；敏感回归挂起审批后通过 **300s 短期 HMAC + 单次 Nonce** 经 MCP Meta 传递，服务端独立验签并在独立 SQLite WAL 事务内按 `idempotency_key` 幂等落库，覆盖 **4 类崩溃窗口**。
4. **多轮会话控制台与 0-Token 只读回放**：FastAPI 单实例 4 槽有界工作池托管 React 工作台（`/sessions/:sessionId`），支持 `Last-Event-ID` 断点续传、安全点 Steering 注入、7 类 Span 采集与零模型调用离线 Replay。

---

## 工作台界面预览

> 说明：前端控制台位于 [frontend/](frontend/README.md)（`frontend/dist` 由后端同源托管）；真实后端联调与评测指标见 [评测报告](docs/eval-report.md)。

| 多轮会话与跨轮上下文（Dark） | 强绑定审批卡与长按确认（Dark） |
| :---: | :---: |
| ![多轮会话工作台](frontend/docs/screenshots/dark-session-history.png) | ![正式审批确认](frontend/docs/screenshots/dark-session-approval.png) |
| **Span 时序追踪与工具自修（Dark）** | **独立只读审计核验视图（Dark）** |
| ![Span 追踪时间线](frontend/docs/screenshots/dark-trace.png) | ![独立只读审计](frontend/docs/screenshots/dark-audit.png) |

---

## 系统分层与 11 项受控工具

```mermaid
flowchart TD
    UI["Web 控制台 (/sessions/:sessionId) / CLI (runbox)"] --> Host["FastAPI 4 槽有界 Worker + Last-Event-ID SSE + 安全点 Steering"]
    Host --> Graph["显式 StateGraph (build_loop / build_pev / HumanGate)"]
    Graph <--> Model["ModelAdapter (ProviderState 逐字回传 / PaidCallGate)"]
    Graph --> Ctx["ContextEngine (静态前缀 v2.0 / 160K 原子压缩 / 12K 分块外置)"]
    Graph --> Tools["统一工具执行器 (11 工具 + MCP Resources)"]
    Tools --> WS["工作区 (5 工具 / 路径防逃逸 / SHA-256 乐观锁)"]
    Tools --> Box["受限沙箱 (AST 预检 + 只读快照 + 断网 Docker / 进程组降级)"]
    Tools --> Skill["渐进 Skills (badcase_attribution / regression_gate)"]
    Tools --> Audit["独立只读审计 (delegate_audit 干净上下文 / sub_max_steps=8)"]
    Tools --> Client["MCP 治理客户端 (HMAC + Nonce + idempotency_key)"]
    Client --> MCP["stdio MCP 服务 (DeterministicEvalPipeline)"]
    MCP --> DB["双 SQLite WAL 库 + 8 表状态投影 + 7 类 Span / 0-Token Replay"]
```

| 工具分组 | 工具名 / 协议资源 | 关键宿主与安全边界 |
|---|---|---|
| **工作区（5 项）** | `list_files`、`read_file`、`search_files`、`write_file`、`apply_patch` | 路径白名单、拒绝软链逃逸与 `.runbox/` 访问、`apply_patch` 校验 `expected_sha256` |
| **受限执行（2 项）** | `run_python`、`get_execution` | AST 预检 + 只读 `/input` 快照 + 断网非特权只读根 Docker（超限强杀） |
| **渐进技能（1 项）** | `load_skill` | 仅在 `SYSTEM_PREFIX` 注入目录摘要，按需读取 `badcase_attribution` / `regression_gate` |
| **独立审计（1 项）** | `delegate_audit` | 强制空参单发（禁混批）；隔离历史偏差，子代理无写入、执行或递归权限 |
| **MCP 业务（2 项）** | `get_eval_registry`、`trigger_regression_run` | 回归触发须人工审批，携带短期 HMAC + 单次 Nonce 跨进程验签并幂等落库 |
| **扩展资源** | MCP Resources | 只读暴露评测规范与 Schema 视图，不重复计为工具，不采用 SEP-2640 |

---

## 评测与消融实测摘要

严格区分**工程机制验证（离线/Docker/WAL）**与**真实模型消融（控制变量）**，详细逐题数据与复现命令见 [docs/eval-report.md](docs/eval-report.md)：

| 评测批次 | 结果摘要 | 结论定位 |
|---|---|---|
| **全仓自动化回归** | **`305 / 305` 通过**（`473.32s`，Docker 残留 `0`） | 验证单元测试、AST/容器、审批崩溃恢复、SSE/Replay 与 Pre-Push 零回归 |
| **28 项离线故障评测** | **`28 / 28` 通过**（`3m17s`，阻断漏失/重复启动/恢复缺口均为 `0`） | 证明 5 类工程边界与 4 类崩溃窗口自愈成立（非模型业务效果） |
| **10 题 2×2 真实消融**（DeepSeek `deepseek-v4-flash`） | **`full_harness_non_thinking`: `9/10` (90.0%)** vs `baseline_react_non_thinking`: `2/10` (20.0%) | **配对 `7 胜 0 负 3 平`（+70pp）**；返工自修率 `20.0%`，中位 `82.69s`，缓存命中 `86.1%`；当响应在 `reasoning_tokens=0` 轮省略 `reasoning_content` 时 `thinking` 臂由严格协议闸机按 `protocol` 实时拦截（返回该字段时 `full_harness_thinking` 通过 `2/2`） |
| **思考开关显式对照 & 选型**（DeepSeek `deepseek-flash`） | 完整对比 `eval_01`（`disabled` 41.23s vs `enabled` 58.79s/+8,250 推理 Token） | 综合跨轮协议稳定性与延迟，正式锁定 **`Full Harness + thinking_mode="disabled"`** 为默认推荐模式 |

---

## 快速开始

### 1. 环境准备（Windows x64 / Python 3.14.3 + Docker）

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
docker build -f docker/sandbox.Dockerfile -t runbox-sandbox:py311 docker
```

> 若需连接真实模型，请将配置按 [.env.example](.env.example) 格式保存在**仓库与资料目录之外**的私有路径，并通过环境变量 `RUNBOX_SECRETS_FILE` 指向该文件；测试与开发期默认开启 `PaidCallGate` 非高峰时段拦截。

### 2. 离线验证与 Web 工作台启动（0 付费调用）

```powershell
# 全量单元测试 + 集成测试 + E2E 测试（305 项）
.\.venv\Scripts\python.exe -m pytest -v

# 28 项离线故障安全评测套件
$env:PYTHONPATH = "src;."
.\.venv\Scripts\python.exe -m evals.offline_suite --output evidence/stage07

# 启动单实例 FastAPI 控制台（托管 frontend/dist，默认访问 http://127.0.0.1:8000）
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m runbox.cli.main serve --host 127.0.0.1 --port 8000 --workspace .runbox-console

# 0-Token 只读回放历史运行（可加 --step <n>）
.\.venv\Scripts\python.exe -m runbox.cli.main replay --workspace .runbox-console --run-id <run_id>

# 开源发布前一键安全与 Git 历史卫生自检（阻断密钥、本地路径与未脱敏产物）
.\.venv\Scripts\python.exe scripts/pre_push_check.py
```

其他统一 CLI 子命令（`analyze`、`audit`、`regression`、`run`、`live-check`）可用 `.\.venv\Scripts\python.exe -m runbox.cli.main --help` 查看。

---

## 仓库目录与专题文档

```text
runbox/
├── .env.example                # 脱敏环境变量模板（不含任何密钥）
├── pyproject.toml              # 依赖声明、pytest 与 Ruff 配置
├── docker/sandbox.Dockerfile   # 受限 Python 数据分析与绘图容器镜像
├── docs/                       # 架构、协议审批、评测与消融报告
├── evals/                      # 28 项离线套件、10 题冻结消融驱动器与测试
├── fixtures/evalops_v1/        # 只读确定性被测管线与开发构造夹具
├── frontend/                   # React + TypeScript 产品级控制台与 dist 产物
├── scripts/                    # Pre-Push 卫生自检与本地验证脚本
├── src/runbox/                 # 核心源码包（domain/llm/context/workspace/sandbox/skills/audit/security/mcp/storage/server/web/trace/runtime/cli/evalops）
└── tests/                      # unit / integration / e2e 全量测试集
```

- [系统架构与模块职责](docs/architecture.md)
- [模型协议、强审批与崩溃恢复](docs/protocol-and-approval.md)
- [评测方法与 7C 完整消融报告](docs/eval-report.md)
- [评测集分区说明](evals/README.md) · [前端工作台说明](frontend/README.md)

---

## 技术底座

底层图检查点与跨进程协议传输基于 [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) 与 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)，其余核心执行控制、协议适配、上下文工程、受限沙箱、审批幂等、服务端与观测回放均由本仓库独立设计实现。
