"""实验台账的独立 stdio 入口，标准输出仅供协议使用。"""

import logging
import sys

if __name__ == "__main__":
    logging.basicConfig(stream=sys.stderr, force=True, level=logging.WARNING)

import asyncio
import json
import os
import time
from pathlib import Path

import mcp.types as types
from mcp import stdio_server
from mcp.server import Server

from runbox.evalops.contracts import EvalRecord
from runbox.evalops.evidence import FIXTURES, SPEC
from runbox.evalops.pipeline import DeterministicEvalPipeline, compare_runs
from runbox.security.approval import READ, WRITE, Query, Request, inputs, verify
from runbox.storage.database import cancelled, finish, lookup, reserve, transaction


def evaluate(cases, base, candidate):
    """运行一组基线与候选配对实验。

    Args:
        cases: 同序冻结用例。
        base: 原规则。
        candidate: 新规则。
    Returns:
        实际指标和逐例变化。
    Raises:
        TimeoutError: 单例超时。
    """
    pipeline = DeterministicEvalPipeline()
    from runbox.evalops.limits import bounded_rules
    with bounded_rules() as execute:
        before = pipeline.run(cases, base, rule_runner=execute)
        after = pipeline.run(cases, candidate, rule_runner=execute)
    comparison = compare_runs(before, after).model_dump()
    changes = {k: comparison.pop(k) for k in
               ("pass_to_fail_ids", "fail_to_pass_ids", "severe_regression")}
    # 仅汇总变化编号无法重建未变化样本的前后状态，必须在本次配对时记录。
    changes["cases"] = [
        dict(case_id=a.case_id, category=a.category, before=a.error_type,
             after=b.error_type)
        for a, b in zip(before.records, after.records, strict=True)
    ]
    comparison.update(baseline=before.metrics.model_dump(), candidate=after.metrics.model_dump())
    return comparison, changes


def trigger(root, secret, request, meta):
    """核验登记身份、版本、实参和策略后原子认领。

    Args:
        root: 宿主工作区。
        secret: 会话验签材料。
        request: 严格解析的请求。
        meta: 独立授权元数据。
    Returns:
        当前业务结果。
    Raises:
        PermissionError: 无授权或已失效。ValueError: 安全约束不满足。
    """
    claims = verify(secret, request, meta or {})
    key = request.idempotency_key
    with transaction(root) as db:
        row = db.execute("SELECT * FROM pending_actions WHERE action_id=?", (key,)).fetchone()
        if (not row or not row["decision_ref"] or row["kind"] != "approval" or row["task_id"] != request.task_id
                or row["approval_version"] != request.approval_version
                or row["status"] not in ("dispatching", "committed", "reserved")
                or row["expires_at"] <= time.time() or cancelled(db, request.task_id)):
            raise PermissionError("inactive")
    # 已签名也要独立核对安全集合。之后只使用本次读取并校验过的对象。
    args, base, patch, cases = inputs(json.loads(row["payload"]), request.args)
    if args != request.args or args.model_dump() != json.loads(row["summary"])["args"]:
        raise PermissionError("snapshot")
    if reserve(root, request, claims):
        # 预留已提交，整个管线期间没有写锁。
        try:
            metrics, changes = evaluate(cases, base, patch)
        except Exception:
            finish(root, key, None, None)
            raise
        finish(root, key, metrics, changes)
    return lookup(root, key)[0]


async def serve(root, secret):
    """绑定两项工具与标准资源并服务到输入关闭。

    Args:
        root: 工作区。
        secret: 当前连接验签材料。
    Returns:
        无返回值。
    Raises:
        OSError: 标准流不可用。
    """
    resources = {"eval://spec": (FIXTURES / SPEC).read_text(encoding="utf-8"),
                 "eval://schema": json.dumps(EvalRecord.model_json_schema(), ensure_ascii=False)}

    async def tools(ctx, params):
        """公布严格传输契约。

        Args:
            ctx: 请求上下文。
            params: 分页条件。
        Returns:
            两项工具描述。
        Raises:
            无主动异常。
        """
        return types.ListToolsResult(tools=[
            types.Tool(name=name, description=title, inputSchema=model.model_json_schema())
            for name, model, title in [(READ, Query, "查询实验台账"), (WRITE, Request, "批准后执行回归")]])

    async def listing(ctx, params):
        """列出固定资源。

        Args:
            ctx: 请求上下文。
            params: 分页条件。
        Returns:
            资源元数据。
        Raises:
            无主动异常。
        """
        return types.ListResourcesResult(resources=[
            types.Resource(uri=k, name=k.split("//")[1]) for k in resources])

    async def read(ctx, params):
        """按白名单返回文本。

        Args:
            ctx: 请求上下文。
            params: 资源定位符。
        Returns:
            规范或数据结构。
        Raises:
            KeyError: 未登记资源。
        """
        return types.ReadResourceResult(contents=[
            types.TextResourceContents(uri=params.uri, text=resources[params.uri])])

    async def call(ctx, params):
        """分发协议请求且只向外返回受控错误码。

        Args:
            ctx: 请求上下文。
            params: 协议请求参数。
        Returns:
            结构化工具结果。
        Raises:
            无主动异常。
        """
        try:
            if params.name == READ:
                arg = Query.model_validate(params.arguments or {})
                result = {"runs": lookup(root, arg.idempotency_key)}
            elif params.name == WRITE:
                result = trigger(root, secret, Request.model_validate(params.arguments), params.meta)
            else:
                raise PermissionError("unknown")
        except PermissionError as exc:
            result = {"error": str(exc) if str(exc).isalpha() else "denied"}
        except ValueError:
            result = {"error": "policy"}
        except Exception:
            result = {"error": "internal"}
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(result))],
                                    structuredContent=result, isError="error" in result)

    service = Server("runbox", version="1", on_list_tools=tools, on_call_tool=call,
                     on_list_resources=listing, on_read_resource=read)
    async with stdio_server() as (reader, writer):
        await service.run(reader, writer, service.create_initialization_options())


def main():
    """读取仅本次连接有效的配置并启动服务。

    Args:
        无显式参数。
    Returns:
        无返回值。
    Raises:
        KeyError: 缺少启动配置。
    """
    root = Path(os.environ.pop("RB_WORKSPACE"))
    secret = bytes.fromhex(os.environ.pop("RB_SESSION"))
    asyncio.run(serve(root, secret))


if __name__ == "__main__":
    main()
