# Runbox · Agent 执行与评测归因工作台

本目录独立构建并运行。前端默认使用本地 Mock 传输，运行时无 CDN、模型请求或后端依赖。推荐桌面宽度 1440 px 以上，1024–1279 px 使用检查器抽屉。

## 本地启动

在 `runbox/frontend` 打开 PowerShell，使用 Node 20.18 和 npm 10。

```powershell
npm ci
npm run dev
```

打开终端输出的本地地址。默认进入五轮会话，原运行页保留八条独立演示运行。进入“设置 → 开发与演示”可选择六个场景和播放倍速，再点击“启动场景”。重试和新建运行按任务种类选择正常场景。初始待审单有五分钟有效期，过期后可从“新建运行 → 受控回归验证”重新申请。

| 入口 | 观察点 |
|---|---|
| 运行 → 已完成的归因分析 | 第 14 步核验失败，第 20 步通过只读输入自修。点产物查看原文与 SHA |
| 运行 → 独立审计 | 审计面板中点第一轮证据，定位修订前报告或 case_004 |
| 审批 | 对照补丁和冻结必禁项。鼠标或键盘按住 1.2 秒确认，松手中止。拒绝须说明原因 |
| 实验台账 | 查看逐例变化、门禁条件和幂等记录。阻断案例仅为预检模拟 |
| Trace | Ctrl + 滚轮缩放，拖动平移。回放仅消费本地事件，退出后回到实时位置 |
| 设置 | 切换主题、密度、减少动态效果，选择正常场景或作废、过期、断线、重复、取消等故障 |

Ctrl/⌘ K 打开命令面板，J/K 选择事件，Enter 展开，方括号切换侧栏，Space 控制回放，G A 打开审批，? 显示帮助。偏好和演示任务描述保存在浏览器本地存储，仅用于非敏感演示数据。

## 持续会话工作台

默认入口 `/` 通过 `/sessions` 进入最近活跃的 `/sessions/:sessionId`。初次使用显示 `sess_evalops_01` 的五轮已完成记录，另有两段独立历史。可在“设置 → 开发与演示 → 多轮会话预设”选择完整记录、第二轮澄清、第三轮工具执行或第四轮待审。每次选择都会创建独立副本，保留此前对话。原 `/runs` 页面仍可用“新建运行”单独配置任务。

| 操作 | 工作台行为 |
|---|---|
| 新建会话或继续追问 | Enter 发送，Shift+Enter 换行。每次空闲追问创建独立 Run，继承本会话的共享文件版本和记忆 |
| 回复澄清 | 点击选项回填或输入文本，恢复同一轮。澄清不具备任何批准权限 |
| 运行中追加要求 | 当前工具先返回，随后在安全点按序消费排队消息。停止本轮会冻结未执行动作 |
| 请求受控回归 | 口头“同意”只会触发待审提示。按住正式审批卡 1.2 秒，或前往审批中心复核并操作 |
| 切换历史轮次 | 点击 Turn 标识或展开轨迹，右侧 Inspector 和底部 Trace 跟随。文件和 Trace 全屏入口使用 `from_session` 返回原会话 |
| 回放 | 仅回放聚焦轮次，禁用写入。按 Space 播放或暂停，退出回放后恢复实时状态 |

G S 返回会话，Ctrl/⌘ K 可新建或搜索会话。方括号控制边栏和检查器。每轮拥有独立的计划、预算、消息上下文、产物版本与 Trace。会话级汇总独立于回放游标，不能把累计用量理解为回放消耗。

### R014 数据与接口

`SessionHost` 使用独立存储键 `runbox.multi_sessions.v1` 保存最小会话种子、用户输入、澄清答复、取消和审批决定。场景 `s4-multi-turn-session` 复用单轮分析、审计和回归事件。首屏的历史批准记录是预置的虚构操作。本地模拟仅支持有限意图和预编排的反馈，不能用作真实模型理解、服务端 Worker 挂起、HMAC 签发或回归效果的证据。请勿输入敏感信息。

| 方法 | 路径 | 内容 |
|---|---|---|
| GET | `/api/sessions` | 按标题、状态和条数筛选会话 |
| POST | `/api/sessions` | 创建会话，返回 session_id 与可选 run_id |
| GET | `/api/sessions/{session_id}` | 会话摘要、跨轮记忆、分轮快照、事件前缀和 last_seq |
| POST | `/api/sessions/{session_id}/messages` | client_msg_id、content、mode 和可选 target_run_id。按键去重，返回 accepted、deduplicated、message 和 run_id |
| GET | `/api/sessions/{session_id}/events?after_seq=...` | 具名 SSE，监听 eventTypes 与 end，断线由浏览器携带 Last-Event-ID |

会话按 `session_seq ?? seq` 去重，运行按 `run_seq` 独立归约。刷新重建和实时流共用 `reduceSessionEvent`，聚焦后交给原有 `reduceEvent` 与 `ReplayBar`。消息模式限于 `follow_up`、`clarification_reply` 和 `queue_steering`，审批始终复用独立决定接口。HTTP 模式从 FastAPI 读取真实会话快照，按会话游标续接事件。

截图见 [暗色多轮](docs/screenshots/dark-session-history.png)、[浅色澄清](docs/screenshots/light-session-clarification.png) 与 [正式审批](docs/screenshots/dark-session-approval.png)。

## FastAPI 同源联调

在 `runbox/frontend` 安装依赖后执行以下 PowerShell 命令。构建参数在打包时生效，独立开发服务器仍默认使用 Mock。

```powershell
$env:VITE_RUNBOX_TRANSPORT = 'http'
try { npm run build } finally { Remove-Item Env:VITE_RUNBOX_TRANSPORT }
```

在仓库根激活已安装 Runbox 的 Python 环境，执行 `python -m runbox.cli.console serve` 或 `runbox serve`，打开服务输出的本地地址。FastAPI 托管 `frontend/dist` 和同源 API。用 `runbox replay --help` 查看离线回放参数。发布截图来自本地 Mock 数据，静态托管测试不代表付费模型评测。

## 数据流

```mermaid
flowchart LR
  A[夹具与归档副本] --> B[场景时间轴]
  B --> C[MockTransport]
  D[HttpSseTransport] --> T[RunboxTransport]
  C --> T
  T --> Q[TanStack Query 快照与列表]
  T --> E[增量事件与断点补发]
  Q --> R[reduceEvent]
  E --> R
  P[Replay 前 k 个事件] --> R
  R --> Z[Zustand 运行投影]
  Z --> V[计划 / 时间线 / 检查器 / Trace]
```

- `domain/` 定义协议、补丁兼容和差异。`core/reducer/` 按单运行递增游标去重，拒绝跨运行事件。实时、刷新重建和回放均使用同一个纯函数。
- `mocks/scenarios/` 将持久化的场景描述展开为 `{at_ms,event}[]`。逾期、取消、作废和拒绝不执行回归。批准才会继续派发模拟 MCP 与门禁事件。幂等仅在本地模拟，不提供跨进程安全保证。
- `components/` 按业务模块组织。Radix 交互原语和本地 shadcn 风格控件位于 `components/ui/`。主题与动画在 `styles/` 和 `design/`，图表用 D3 比例尺和 SVG，Shiki 语法与字体从本地依赖加载。
- `event_schema: 1` 包含 `run_id, seq, ts, type, source, payload`。一个运行的 `seq` 从 1 递增，SSE 的 id 与其一致。首次订阅以 `after_seq` 传递快照游标，浏览器自动重连使用 Last-Event-ID，收到 end 主动关闭。客户端要求服务端有序补发，忽略旧序号，不负责跨缺口重新排序。
- `VITE_RUNBOX_TRANSPORT` 默认 `mock`，可显式设置 `http` 和 `VITE_RUNBOX_API_BASE` 后启动或重新构建。仅读取公开构建配置，不自动加载 .env 文件。接口适配层实现列表、快照、文件分块、审批、台账、Trace 和 SSE。审批不接收 HMAC 密钥、签名令牌或完整 nonce。409 对应版本作废，410 对应过期，写操作不自动重发。

## 数据来源和契约

- `src/mocks/fixtures/` 为构造夹具，`src/mocks/artifacts/` 为 归因分析脱敏归档副本。归档中的 50% 是八条构造用例的被测管线通过率。复测 22 次调用、31 s、242,337 tokens、124,928 缓存输入以及 11 次主动压缩来自汇总。时间轴、逐步文案、分步用量和耗时为模拟插值，播放时间约 35 s。推理用量未单列时保留 null。
- 审计、签发印章、版本、台账、故障和回归指标均为虚构演示。87.50% 仅说明演示中 7/8 通过，case_006 仍截断。所有场景标记 MOCK，回放标记 REPLAY。不得作为效果证据。
- 当前夹具采用 `guardrails.forbidden_actions`，兼容字段为 `guardrails.deny_actions`。通过 `getDenyActions` 归一化，同时出现时取交集。后端需独立判定禁项、版本、签名和幂等。
- 优先按保护标记加载基线，兼容 `baseline.yaml` 和 `baseline_patch.yaml`。未观测的首字延迟与未计量的压缩收益不作零值展示。PNG 文本回执只显示文件凭据。

## 验收

```powershell
npm run typecheck
npm run lint
npm run test
npm run build
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD/.cache/browser"
npx playwright install chromium --only-shell
npm run e2e
```

Playwright 启动本地 Vite 服务。截图存放在 [docs/screenshots](docs/screenshots/)，按 dark / light 和页面命名。性能采样以 Chromium 在一千条通知上滚动 120 帧的实际帧间隔计算，并报告空闲帧率。结果受机器负载影响。

