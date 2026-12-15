"""四臂配对评测。由宿主传入冻结任务、统一验收器和传输工厂，不读取本机秘密。

run_matrix 是 Python 入口。开发使用离线工厂，正式批次须显式授权并绑定门禁。
评分只向验收器提供最终文件和回答；过程状态仅用于诊断。断点不包含请求正文或推理内容。
"""

import hashlib
import json
import statistics
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import combinations
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from runbox.context.engine import ContextEngine
from runbox.context.prompts import PROMPT_VERSION
from runbox.context.working import initial_pev_state
from runbox.domain import ExecutionContext, ToolResult
from runbox.evalops.evidence import Evidence
from runbox.llm import (atomic_message_groups, ModelError, OpenAICompatibleAdapter, PaidCallDenied, PaidCallGate,
                        deepseek_non_thinking, deepseek_thinking)
from runbox.runtime import build_loop, evalops_tools_registry, initial_state, run_loop
from runbox.runtime.pev import build_pev

ARMS = ("baseline_react_non_thinking", "baseline_react_thinking",
        "full_harness_non_thinking", "full_harness_thinking")
TOKENS = ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens")


@dataclass(frozen=True)
class Task:
    """冻结一道题的来源、业务输入与原始文件。

    Attributes:
        key: 公开编号。
        family: 同源变体共用的来源编号。
        prompt: 由定稿方传入的原始任务文本。
        evidence: 同题四臂共享的只读证据。
    """

    key: str
    family: str
    prompt: str
    evidence: Evidence


@dataclass(frozen=True)
class Controls:
    """四臂共享的控制量，版本与资源限额均参与断点指纹。

    Attributes:
        model_id: 请求模型标识。
        version: 预期响应模型版本。
        environment: 环境和提示版本摘要。
        approval: 宿主批准脚本版本。
        judge: 独立验收器版本。
        calls: 含子审计与重试的每格请求上限。
        max_tokens: 单次最大输出。
    """

    model_id: str
    version: str
    environment: str
    approval: str
    judge: str
    calls: int = 30
    max_tokens: int = 8192


class BaselineTools:
    """基础臂仅向模型开放七项受保护操作，审批统一在宿主执行。"""

    def __init__(self):
        """复用同一沙箱与冻结写保护，物理阻断技能和审计调用。

        Args:
            无。
        Returns:
            无。
        Raises:
            ValueError: 注册表构造失败。
        """
        self.registry = evalops_tools_registry()
        self.allowed = {"list_files", "read_file", "search_files", "write_file",
                        "apply_patch", "run_python", "get_execution"}

    def schemas(self):
        """保持工具顺序并过滤额外能力。

        Args:
            无。
        Returns:
            基础工具声明。
        Raises:
            KeyError: 声明缺少名称。
        """
        return [s for s in self.registry.schemas() if s["function"]["name"] in self.allowed]

    def execute(self, call, context):
        """对伪造的跨臂调用同样拒绝分派。

        Args:
            call: 原生调用
            context: 本格工作区
        Returns:
            工具回执。
        Raises:
            ValueError: 调用格式错误。
        """
        if call.name not in self.allowed:
            return ToolResult(call_id=call.id, ok=False, error_code="unknown_tool")
        return self.registry.execute(call, context)


def roundtrip(adapter, messages, expected):
    """核验真实工具轮经过压缩、序列化恢复和供应商编码后仍逐字回传。

    Args:
        adapter: 实际适配器
        messages: 下一请求历史
        expected: 上轮调用标识与原始推理
    Returns:
        协议是否一致。
    Raises:
        ModelError: 工具消息组不完整。
    """
    from langchain_core.messages import messages_from_dict, messages_to_dict
    # 强制移除可丢弃的旧组，避免短题未经压缩就被当成已验证。
    # PEV 在工具组后附加动态进度摘要；它不属于要保存的原子工具组。
    groups = [g for g in atomic_message_groups(messages) if len(g) > 1]
    if not groups:
        return False
    probe = [HumanMessage(content=""), AIMessage(content=""), *groups[-1]]
    kept, removed = ContextEngine().compress(probe, aggressive=True)
    restored = messages_from_dict(json.loads(json.dumps(messages_to_dict(kept))))
    if not removed:
        return False
    for batch in (messages, restored):
        encoded = adapter.encode_messages(batch)
        observed = {c["id"]: item.get("reasoning_content") for item in encoded
                    for c in item.get("tool_calls", [])}
        # 供应商在无额外推理 token 的轻量工具轮可能返回空字符串 ""，仅拒绝缺失或不一致的回传。
        if any(value is None or key not in observed or observed[key] != value for key, value in expected.items()):
            return False
    return True


class Meter:
    """主图与子审计共享的逐请求计量器，原始推理仅保留到下一次协议核验。"""

    def __init__(self, config, arm, factory, live, ledger):
        """固定模型与模式并按臂隔离传输。

        Args:
            config: 冻结控制量
            arm: 实验臂
            factory: 受信客户端工厂
            live: 真实模式开关
            ledger: 本格请求记录
        Returns:
            无。
        Raises:
            ValueError: 配置或传输不合法。
        """
        self.config, self.live, self.ledger = config, live, ledger
        self.thinking = arm in (ARMS[1], ARMS[3])
        self.profile = deepseek_thinking if self.thinking else deepseek_non_thinking
        self.adapter = OpenAICompatibleAdapter(model_id=config.model_id, profile=self.profile,
                                               client_factory=factory if live else None,
                                               client=None if live else factory(), offline=not live,
                                               paid_gate=PaidCallGate())
        self.pending = {}
        self.verified = False
        self.invalid = False
        self.blocked = False

    async def generate(self, request):
        """按请求累加次数，异常尝试保留缺失用量。

        Args:
            request: 图或子代理发出的请求
        Returns:
            通过身份核对的模型回合。
        Raises:
            ModelError: 超预算或协议核验失败。
        """
        if self.invalid or self.adapter.profile != self.profile or self.adapter.model_id != self.config.model_id:
            self.invalid = True
            raise ModelError("protocol_error")
        if self.thinking and self.pending:
            self.invalid = True
            if not roundtrip(self.adapter, request.messages, self.pending):
                raise ModelError("protocol_error")
            self.pending.clear()
            self.verified, self.invalid = True, False
        if len(self.ledger) >= self.config.calls:
            raise ModelError("budget_exhausted")
        usage = {}
        self.ledger.append(usage)
        try:
            turn = await self.adapter.generate(request.model_copy(update={"max_tokens": self.config.max_tokens}))
        except PaidCallDenied:
            # 门禁先于传输触发，不能据此虚增一次请求或把该题记为模型失败。
            self.ledger.pop()
            self.blocked = True
            raise
        except ModelError as exc:
            if hasattr(exc, "usage"):
                usage.update(exc.usage.model_dump())
            if exc.kind == "protocol_error" and self.thinking:
                self.invalid = True
            raise
        usage.update(turn.usage.model_dump())
        if turn.model_id != self.config.version:
            self.invalid = True
            raise ModelError("protocol_error")
        if self.thinking and turn.tool_calls:
            self.pending = {call.id: turn.provider_state.reasoning_content for call in turn.tool_calls}
        return turn


def digest(obj):
    """对规范配置取摘要，不在断点保存业务文本。

    Args:
        obj: 可序列化配置
    Returns:
        十六进制摘要。
    Raises:
        TypeError: 配置无法序列化。
    """
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate(tasks, development, config, live):
    """拒绝来源、身份或内容跨集，锁定整套题和控制量。

    Args:
        tasks: 冻结题
        development: 开发题
        config: 控制量
        live: 真实模式
    Returns:
        矩阵指纹。
    Raises:
        ValueError: 数量越界或有数据泄漏。
    """
    if not 10 <= len(tasks) <= 12 or not 1 <= config.calls <= 1000 or config.max_tokens <= 0:
        raise ValueError("需冻结 10–12 题并设置有效预算")
    if not all(asdict(config).values()) or len({t.key for t in tasks}) != len(tasks):
        raise ValueError("控制量缺失或题号重复")
    for attr in ("family", "key", "prompt"):
        values = {getattr(t, attr) for t in tasks}
        if not all(values) or values & {getattr(t, attr) for t in development}:
            raise ValueError("开发与冻结输入须按来源分离")
    items = [(t.key, t.family, digest(t.prompt), t.evidence.manifest(t.key)) for t in tasks]
    if len({digest([a, b["sha256"]]) for _, _, a, b in items}) != len(tasks):
        raise ValueError("重复任务")
    return digest([ARMS, PROMPT_VERSION, asdict(config), items, live, hashlib.sha256(Path(__file__).read_bytes()).hexdigest()])


def run_cell(task, arm, config, factory, approve, judge, live, *, authorized=False):
    """实跑基础图或完整图；同一审批脚本与盲验器只接收交付物。

    Args:
        task: 冻结题
        arm: 对照臂
        config: 控制量
        factory: 传输工厂
        approve: 宿主审批脚本
        judge: 证据与修复验收器
        live: 真实模式
        authorized: 真实调用的显式授权
    Returns:
        可持久化的单格统计。
    Raises:
        OSError: 临时工作区无法创建。
        PermissionError: 未授权或被门禁阻断。
    """
    if live and authorized is not True:
        raise PermissionError("真实调用需要明确授权")
    if arm not in ARMS:
        raise ValueError("对照臂未登记")
    ledger = []
    start = time.monotonic()
    main = Meter(config, arm, factory, live, ledger)
    audit = Meter(config, arm, factory, live, ledger)
    state, reason, eligible = {}, "execution", True
    with tempfile.TemporaryDirectory(prefix="pair-") as folder:
        root = Path(folder)
        ctx = ExecutionContext(task_id=task.key, trace_id=task.key, workspace_root=root,
                               max_steps=config.calls, max_model_calls=config.calls)
        manifest = task.evidence.install(ctx)
        if arm in ARMS[:2]:
            graph = build_loop(main, BaselineTools(), ctx, None)
            initial = initial_state(task.prompt, ctx)
        else:
            graph = build_pev(main, audit, ctx, None)
            initial = initial_pev_state(task.prompt, ctx, manifest)
        state = run_loop(graph, initial, task.key)
        if main.blocked or audit.blocked:
            # 暂停矩阵而非继续遍历其余题；已完成的格子保留原始费用。
            raise PermissionError("成本门禁阻断，当前格未完成")
        # 不向验收器传入实验臂、工具调用列表或审计判决。
        answer = state.get("final_answer") or ""
        quality_rejected = False
        # 仅当协议本身无效、thinking 全程未完成任何回传验证，或非预算耗尽退出仍留未配对推理时，判为 protocol。
        if any(m.invalid for m in (main, audit)) or (main.thinking and not main.verified) or (
                any(m.pending for m in (main, audit)) and state.get("status") != "budget_exhausted"):
            eligible, reason = False, "protocol"
        elif not approve(task, root, answer):
            reason = "approval"
        else:
            quality = judge(task, root, answer)
            if quality not in ("pass", "evidence", "repair", "incomplete"):
                raise ValueError("验收器必须返回约定分类")
            reason = None if quality == "pass" else quality
            quality_rejected = bool(reason)
            if reason and state.get("status") in ("budget_exhausted", "model_error", "truncated"):
                reason = state["status"]
    events = state.get("events", [])
    # 首次交付前的工具错误不构成返工；只有交付后被验收或审计退回才计入。
    submitted = any(e["kind"] == "model" and e["status"] in ("completed", "draft") for e in events)
    rejected = any((e["kind"] == "verify" and not e["ok"]) or
                   (e["kind"] == "audit" and e["verdict"] == "fail") for e in events)
    tools = [e for e in events if e["kind"] == "tool"]
    repaired = any(not e["ok"] and any(later["ok"] and later["tool"] == e["tool"]
                                       for later in tools[i+1:]) for i, e in enumerate(tools))
    return dict(task=task.key, arm=arm, eligible=eligible, success=reason is None, failure=reason,
                rework=rejected or (submitted and quality_rejected), tool_repair=repaired,
                seconds=round(time.monotonic()-start, 4), requests=len(ledger),
                known={k: sum(u.get(k) or 0 for u in ledger) for k in TOKENS},
                missing={k: sum(u.get(k) is None for u in ledger) for k in TOKENS})


def summarize(rows, tasks, rates):
    """按臂汇总已知用量与缺失次数，同题仅比较协议合格的配对。

    Args:
        rows: 完成的格子
        tasks: 完整任务清单
        rates: 每百万输入、缓存输入和输出价格
    Returns:
        汇总、缺格、配对明细与成本试算。
    Raises:
        ValueError: 费率非法。
    """
    arms, pairs, missing = {}, {}, []
    index = {(r["task"], r["arm"]): r for r in rows}
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        valid = [r for r in group if r["eligible"]]
        count = len(valid)
        arms[arm] = dict(n=sum(r["success"] for r in valid), N=count, attempted=len(group),
                         failures=dict(Counter(r["failure"] for r in group if r["failure"])),
                         rework_ratio=sum(r["rework"] for r in valid)/count if count else None,
                         tool_repairs=sum(r["tool_repair"] for r in valid),
                         median_seconds=statistics.median(r["seconds"] for r in valid) if valid else None,
                         requests=sum(r["requests"] for r in group),
                         **{field: {k: sum(r[field][k] for r in group) for k in TOKENS}
                            for field in ("known", "missing")})
        for task in tasks:
            row = index.get((task.key, arm))
            if not row or not row["eligible"]:
                missing.append([task.key, arm, row["failure"] if row else "not_run"])
    for left, right in combinations(ARMS, 2):
        diffs = []
        for task in tasks:
            a, b = (index.get((task.key, arm)) for arm in (left, right))
            if a and b and a["eligible"] and b["eligible"]:
                delta = {key: a[key] - b[key] for key in ("success", "requests", "seconds", "rework")}
                diffs.append(dict(task=task.key, **delta))
        pairs[left + " vs " + right] = dict(wins=sum(d["success"] > 0 for d in diffs),
            losses=sum(d["success"] < 0 for d in diffs), ties=sum(d["success"] == 0 for d in diffs),
            differences=diffs)
    cost = None
    if rates is not None:
        if len(rates) != 3 or any(p < 0 for p in rates):
            raise ValueError("费率无效")
        # 缓存命中包含在输入中，推理用量不重复计价。缺失计量时禁止给出精确总价。
        if rows and not any(r["missing"][k] for r in rows for k in TOKENS[:3]):
            cost = sum((u["input_tokens"]-u["cached_tokens"])*rates[0] + u["cached_tokens"]*rates[1]
                       + u["output_tokens"]*rates[2] for u in (r["known"] for r in rows))/1_000_000
    return dict(arms=arms, pairs=pairs, missing_cells=missing, estimated_cost=cost,
                complete_pairs=sum(all(index.get((t.key, a), {}).get("eligible") for a in ARMS) for t in tasks))


def save(path, data):
    """同目录原子替换断点，避免截断被误判为新批次。

    Args:
        path: 目标位置
        data: 脱敏结构
    Returns:
        无。
    Raises:
        OSError: 存储不可用。
    """
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def run_matrix(tasks, development, config, output, factory, approve, judge, *,
               limit=2, live=False, authorized=False, rates=None):
    """单写者按题完成四臂，首批默认两题；已完成格不再请求。

    Args:
        tasks: 冻结任务元组
        development: 开发任务元组
        config: 统一控制量
        output: 独占报告目录
        factory: 每次请求的客户端工厂
        approve: 同一宿主审批脚本
        judge: 同一独立验收函数
        limit: 累计题数上限
        live: 真实调用标记
        authorized: 用户明确授权标记
        rates: 三项可选费率
    Returns:
        四臂报告和逐题差值。
    Raises:
        PermissionError: 未授权真实批次。ValueError：断点或输入不一致。
    """
    if live and authorized is not True:
        raise PermissionError("真实批次需要明确授权")
    tasks, development = tuple(tasks), tuple(development)
    if not 1 <= limit <= len(tasks):
        raise ValueError("批次范围错误")
    fingerprint = validate(tasks, development, config, live)
    output.mkdir(parents=True, exist_ok=True)
    path = output / "ablation_report.json"
    data = json.loads(path.read_bytes()) if path.exists() else dict(
        fingerprint=fingerprint, prompt_version=PROMPT_VERSION, mode="live" if live else "offline", controls=asdict(config), rows=[])
    if data["fingerprint"] != fingerprint:
        raise ValueError("断点控制量或题集已变化")
    rows = data["rows"]
    done = {(r["task"], r["arm"]) for r in rows}
    if len(done) != len(rows) or not done <= {(t.key, a) for t in tasks for a in ARMS}:
        raise ValueError("断点含重复格或未知格")
    data.update(summarize(rows, tasks, rates))
    save(path, data)
    for task in tasks[:limit]:
        for arm in ARMS:
            if (task.key, arm) in done:
                continue
            row = run_cell(task, arm, config, factory, approve, judge, live, authorized=authorized)
            rows.append(row)
            data.update(summarize(rows, tasks, rates))
            save(path, data)
    save(path, data)
    lines = [f"# 四臂评测（{data['mode']}）", "", "|臂|成功|返工比例|工具自修|中位秒|请求数|失败分类|",
             "|---|---|---|---|---|---|---|"]
    for arm, r in data["arms"].items():
        lines.append(f"|{arm}|{r['n']}/{r['N']}|{r['rework_ratio']}|{r['tool_repairs']}|"
                     f"{r['median_seconds']}|{r['requests']}|{r['failures']}|")
    lines += ["", "|臂|输入|输出|缓存|推理|", "|---|---|---|---|---|"]
    for arm, r in data["arms"].items():
        values = [f"{r['known'][k]}（缺 {r['missing'][k]} 次）" for k in TOKENS]
        lines.append("|" + arm + "|" + "|".join(values) + "|")
    lines += ["", f"完整配对 {data['complete_pairs']} 题，缺格 {len(data['missing_cells'])}，"
              f"试算费用 {data['estimated_cost']}。用量、缺格原因与逐题差值见同名 JSON。"]
    for label, pair in data["pairs"].items():
        lines.append(f"\n- {label} 胜负平 {pair['wins']}/{pair['losses']}/{pair['ties']}")
    (output / "ablation_report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    return data
