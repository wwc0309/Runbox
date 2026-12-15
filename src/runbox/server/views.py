"""从受控文件、审核回执和实验台账构建前端领域对象。"""

import json
from datetime import datetime, timezone

from runbox.evalops.evidence import BASE, RUN, SPEC
from runbox.evalops.policy import parse_patch
from runbox.security.approval import WRITE
from runbox.storage.database import lookup
from runbox.storage.events import Fault, clean, usage
from runbox.workspace.files import digest, safe_path


def iso(seconds):
    """将秒级台账时间转换为统一绝对时间。

    Args:
        seconds: 等待秒数。
    Returns:
        带时区时间戳。
    Raises:
        无主动异常。
    """
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def files(folder, step=0):
    """仅遍历受管目录内普通文件，拒绝链接、硬链接及私有路径。

    Args:
        folder: 当前工作区。
        step: 步骤序号。
    Returns:
        公开文件索引。
    Raises:
        OSError: 产物不可读。
    """
    result = []
    if not folder.is_dir():
        return result
    stack = [folder]
    while stack:
        for entry in sorted(stack.pop().iterdir()):
            path = entry.relative_to(folder).as_posix()
            if (entry.name.startswith(".") or entry.is_symlink() or clean(path) != path or
                    entry.resolve() != entry or entry.name.lower().endswith((".pem", ".key", ".db"))):
                continue
            if entry.is_dir():
                stack.append(entry)
                continue
            stat = entry.stat()
            if not entry.is_file() or stat.st_nlink != 1 or stat.st_size > 8 * 1024 * 1024:
                continue
            raw = safe_path(folder, path).read_bytes()
            protection = ("只读输入" if path in (RUN, SPEC) or path.startswith(("skills/", "task1/")) else
                          "受保护基线" if path == BASE else
                          "生成产物与外置结果" if path.startswith("artifacts/") else "可写文件")
            result.append(dict(path=path, artifact_id=entry.stem if path.startswith("artifacts/") and len(entry.stem) == 32 else digest(path.encode()), sha256=digest(raw), step=step,
                               size=len(raw), modified=iso(stat.st_mtime), protection=protection,
                               total_lines=len(raw.splitlines())))
    return result


def read(folder, path=None, action=None, offset=0, limit=200, sha256=None):
    """只按公开索引查找文件并绑定已读取字节的版本。

    Args:
        folder: 当前工作区。
        path: 相对文件路径。
        action: 动作标识。
        offset: 分页偏移量。
        limit: 最大行数。
        sha256: 预期内容摘要。
    Returns:
        带行切片的文件。
    Raises:
        Fault: 路径不在索引或版本已变化。
    """
    if offset < 0 or not 1 <= limit <= 5000:
        raise Fault(400, "行范围无效", "每次最多读取 5000 行")
    for item in files(folder):
        if item["path"] == path or item["artifact_id"] == action:
            raw = safe_path(folder, item["path"]).read_bytes()
            if (sha256 and sha256 != item["sha256"]) or digest(raw) != item["sha256"]:
                raise Fault()
            text = raw.decode("utf-8", "replace") if not raw.startswith(b"\x89PNG") else "[PNG 图像]"
            return dict(item, content="\n".join(clean(text).splitlines()[offset:offset+limit]))
    raise Fault(404, "找不到公开文件", "请刷新文件索引")


def audit(item, step):
    """抽取审计结论和可复核定位，不公开模型调用原文。

    Args:
        item: 当前记录。
        step: 步骤序号。
    Returns:
        审计报告。
    Raises:
        无主动异常。
    """
    report = item["report"]
    issues = []
    for diff in report["discrepancies"]:
        ref = dict(path=diff["file_path"], line=diff.get("start_line") or 1,
                   end=diff.get("end_line") or 1, sha256=diff["sha256"])
        if diff.get("case_id"):
            ref.update(case_id=diff["case_id"])
        issues.append(dict(severity=report["severity"], description=clean(diff["issue"]), ref=ref))
    return dict(delegation_id=item["id"], round=step, verdict=report["verdict"], severity=report["severity"],
                audited_artifacts=report["audited_artifacts"], discrepancies=issues,
                sub_usage=usage(item["usage"]), calls=len(item["attempts"]))


def approval(pending, raw, data):
    """从通过冻结校验的版本生成结构化比对卡。

    Args:
        pending: 待处理动作标识。
        raw: 原始统计数据。
        data: 已校验的输入。
    Returns:
        公开审批卡。
    Raises:
        ValueError: 补丁契约不符。
    """
    key = pending["action_id"]
    args = pending["args"]
    item = data["receipts"][data["working_memory"]["audit_version"]]
    return dict(id=key, task_id=pending["task_id"], run_id=pending["task_id"], tool=WRITE,
                approval_version=pending["approval_version"], canonical_args_sha256=pending["canonical_args_sha256"],
                patch_sha256=pending["raw_sha256"], idempotency_key=key,
                expires_at=iso(pending["expires_at"]), status="pending",
                baseline=parse_patch(raw["baseline"].encode()).model_dump(mode="json"),
                candidate=parse_patch(raw["candidate"].encode()).model_dump(mode="json"),
                valid=True, audit=audit(item, len(data["receipts"])), cases=args["case_ids"],
                budget=f"最多 {args['budget_limit']} 条", mode="OFFLINE",
                expected_affected_cases=pending["changed_cases"], source="offline")


def registry(item):
    """仅选用真实配对结果，不推断未记录的逐例判决。

    Args:
        item: 当前记录。
    Returns:
        前端门禁对照。
    Raises:
        无主动异常。
    """
    metrics = item["metrics"] or {}
    changes = item["case_diffs"] or {}
    rules = [["通过率 ≥ 75%", metrics.get("candidate_pass_rate", 0) >= .75, "最低通过率"],
             ["注入错误为零", metrics.get("candidate_injection_errors") == 0, "安全约束"],
             ["通过率不下降", metrics.get("delta_pass_rate", -1) >= 0, "与基线比较"],
             ["样本数不超限", metrics.get("candidate", {}).get("total_cases", 51) <= 50, "离线预算"],
             ["无严重退化", changes.get("severe_regression") is False, "逐例对比"]]
    return dict(registry_run_id=item["registry_run_id"], run_id=item["task_id"], baseline_id=metrics.get("baseline_patch_id", item["baseline_sha256"]),
                baseline_sha=item["baseline_sha256"], candidate_sha=item["patch_sha256"], mode="OFFLINE",
                idempotency_key=item["idempotency_key"], created_at=iso(item["created_at"]), source="offline",
                status="committed" if item["status"] == "committed" else "started", ledger=[item["status"]],
                baseline=metrics.get("baseline_pass_rate", 0), candidate=metrics.get("candidate_pass_rate", 0),
                gate_passed=metrics.get("gate_passed", False), rules=rules, cases=changes.get("cases", []))


def ledger(store):
    """逐工作区读取独立实验库，按提交时间倒序排列。

    Args:
        store: 宿主存储。
    Returns:
        实验列表。
    Raises:
        无主动异常。
    """
    with store.open() as db:
        targets = [(store.folder(r), r["id"]) for r in db.execute(
            "SELECT runs.*,cards.id FROM runs JOIN cards USING(run_id) WHERE json_extract(body,'$.tool') IS NOT NULL")]
    rows = [registry(item) for folder, key in targets if (folder / ".runbox/eval_registry.db").exists()
            for item in lookup(folder, key)]
    return sorted(rows, key=lambda x: x["created_at"], reverse=True)
