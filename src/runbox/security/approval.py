"""将人工可见差异、原始证据和实际执行参数绑定为同一动作。"""

import hmac
import json
import secrets
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from runbox.audit.report import validate_report
from runbox.context.boundaries import wrap_untrusted
from runbox.evalops.contracts import load_eval_run, load_pipeline_cases
from runbox.evalops.evidence import BASE, FIXTURES, PATCH, RUN, SPEC, snapshot
from runbox.evalops.pipeline import PipelineCase
from runbox.evalops.policy import MANDATORY, effective_diff, parse_patch, require_safety
from runbox.workspace.files import digest

READ = "get_eval_registry"
WRITE = "trigger_regression_run"


class Strict(BaseModel):
    """拒绝隐式类型转换、未知字段和非法数值。"""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)


class Query(Strict):
    """只读过滤条件，空键表示列出近期实验。"""

    idempotency_key: str | None = Field(default=None, pattern="^[a-f0-9]{32}$", description="可选的32位十六进制幂等键；传空值时列出近期实验台账与对比记录")


class Selection(Strict):
    """模型只可提出样本范围和有限预算，身份由宿主分配。"""

    case_ids: list[str] | None = Field(default=None, min_length=1, max_length=50, description="可选的回归测试样本 case_id 列表（1至50项）；传空值表示对受控管线全量样本执行回归")
    budget_limit: int = Field(default=50, ge=1, le=50, description="回归运行最大调用预算上限，取值1至50，审批后不可变更")


class Action(Selection):
    """双补丁、原件、数据集及门禁的冻结执行参数。"""

    case_ids: list[str] = Field(min_length=1, max_length=50)
    baseline_patch_sha256: str
    candidate_patch_sha256: str
    snapshot_ref: str
    dataset_version: str
    gate_policy_version: Literal["1.0"] = "1.0"
    mode: Literal["deterministic"] = "deterministic"


class Request(Strict):
    """传输层业务身份，绝不携带签名或随机数。"""

    task_id: str
    approval_version: int = Field(ge=1)
    idempotency_key: str = Field(pattern="^[a-f0-9]{32}$")
    args: Action

    def binding(self):
        """生成两端独立计算的授权字段。

        Args:
            无显式参数。
        Returns:
            可签名的身份字典。
        Raises:
            ValueError: 参数无法规范化。
        """
        return dict(task_id=self.task_id, tool=WRITE, approval_version=self.approval_version,
                    idempotency_key=self.idempotency_key,
                    canonical_args_sha256=digest(canonical(self.args.model_dump())))

    def identity(self):
        """计算重复提交的比较身份。

        Args:
            无显式参数。
        Returns:
            稳定业务摘要。
        Raises:
            ValueError: 无法规范化。
        """
        return digest(canonical(self.binding()))


def canonical(data):
    """生成无歧义的规范字节。

    Args:
        data: 可序列化对象。
    Returns:
        排序压紧的 UTF-8 字节。
    Raises:
        ValueError: 包含非有限数。
    """
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def sign(secret, request, ttl=300):
    """在已批准的派发边界签发短时凭证。

    Args:
        secret: 本次宿主与子进程共享的内存密钥。
        request: 已认领请求。
        ttl: 有效秒数。
    Returns:
        仅用于协议元数据的字典。
    Raises:
        ValueError: 有效期非法。
    """
    if not 1 <= ttl <= 600:
        raise ValueError("有效期越界")
    claims = dict(request.binding(), nonce=secrets.token_hex(24), expires_at=int(time.time()) + ttl)
    return dict(claims=claims, signature=hmac.digest(secret, canonical(claims), "sha256").hex())


def verify(secret, request, meta):
    """重新计算动作身份并恒时核验签名。

    Args:
        secret: 服务端内存密钥。
        request: 实际收到的请求。
        meta: 独立传输的授权字段。
    Returns:
        验签后的声明。
    Raises:
        PermissionError: 伪造、过期或动作不符。
    """
    claims = meta.get("claims", {})
    signature = meta.get("signature")
    expected = hmac.digest(secret, canonical(claims), "sha256").hex()
    if not isinstance(signature, str) or not hmac.compare_digest(expected, signature):
        raise PermissionError("signature")
    expires = claims.get("expires_at")
    if type(expires) is not int or not 0 < expires - int(time.time()) <= 600:
        raise PermissionError("expired")
    if claims != dict(request.binding(), nonce=claims.get("nonce"), expires_at=expires):
        raise PermissionError("binding")
    if not isinstance(claims.get("nonce"), str) or len(claims["nonce"]) != 48:
        raise PermissionError("binding")
    return claims


def inputs(payload, selection):
    """服务两端分别从冻结字节及可信样本重建实参。

    Args:
        payload: 宿主快照。
        selection: 提议的范围及预算。
    Returns:
        动作、基线、候选和按指定顺序排列的样本。
    Raises:
        ValueError: 安全集合缩减、未知样本、重复或越界。
    """
    baseline = parse_patch(payload["baseline"].encode())
    candidate = parse_patch(payload["candidate"].encode())
    require_safety(baseline)
    require_safety(candidate, baseline.guardrails.forbidden_actions)
    data = load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl")
    cases = [PipelineCase.model_validate(item) for item in data]
    index = {case.case_id: case for case in cases}
    ids = selection.case_ids or list(index)
    if (len(index) != len(cases) or len(ids) != len(set(ids))
            or len(ids) > selection.budget_limit or not set(ids) <= index.keys()):
        raise ValueError("样本范围非法")
    args = Action(baseline_patch_sha256=baseline.canonical_sha256(),
                  candidate_patch_sha256=candidate.canonical_sha256(),
                  snapshot_ref=digest(canonical(payload)), dataset_version=digest(canonical(data)),
                  case_ids=ids, budget_limit=selection.budget_limit)
    return args, baseline, candidate, [index[k] for k in ids]


def freeze(context, evidence, selection):
    """校验上轮回执与九份文件并生成可审阅差异。

    Args:
        context: 当前工作区。
        evidence: 宿主提供的上轮通过记录。
        selection: 请求的样本与预算。
    Returns:
        快照和展示摘要。
    Raises:
        ValueError: 证据失效、无实际变化或违反策略。
    """
    manifest = evidence["manifest"]
    prior = context.model_copy(update={"task_id": manifest["task_id"]})
    files, hashes = snapshot(prior, manifest)
    memory = evidence["working_memory"]
    report = evidence["receipts"][memory["audit_version"]]["report"]
    audited = validate_report(json.dumps(report), prior.task_id, files, hashes)
    if (evidence["status"] != "completed" or audited.verdict != "pass"
            or memory["verification"] != "passed" or hashes != memory["artifacts"]
            or files[BASE] != (FIXTURES / PATCH).read_bytes()
            or any(files[k] != (FIXTURES / k).read_bytes() for k in (RUN, SPEC))):
        raise ValueError("请重新验证并审计当前交付")
    load_eval_run(context.workspace_root / RUN)
    payload = dict(baseline=files[BASE].decode(), candidate=files[PATCH].decode(),
                   artifacts=hashes, audit=digest(canonical(report)))
    args, base, patch, _ = inputs(payload, selection)
    diff = effective_diff(base, patch, load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl"))
    # 外部补丁中的字符串只能作为展示数据，不能成为审批指令。
    fields = {}
    for key, value in patch.model_dump().items():
        old = base.model_dump()[key]
        for name, new in (value.items() if isinstance(value, dict) else [("", value)]):
            before = old[name] if name else old
            if before != new:
                path = f"{key}.{name}" if name else key
                fields[path] = [v if isinstance(v, (float, int)) else
                                wrap_untrusted(canonical(v).decode(), "patch") for v in (before, new)]
    summary = dict(args=args.model_dump(), raw_sha256=hashes[PATCH],
                   canonical_args_sha256=digest(canonical(args.model_dump())),
                   fields=fields, changed_cases=diff["changed_cases"],
                   frozen=sorted(MANDATORY.union(base.guardrails.forbidden_actions)),
                   impact="未验证未选样本及真实模型影响")
    return payload, summary
