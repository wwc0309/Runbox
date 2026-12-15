"""仅用离线传输和合成输入验证四臂控制、计量、恢复及门禁。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from evals.ablation_runner import ARMS, Controls, Task, run_matrix
from runbox.evalops.evidence import BASE, FIXTURES, PATCH, Evidence
from tests.harness_support import reply


def fixture():
    """构造十道驱动器测试题，隔离正式评测集。

    Args:
        无。
    Returns:
        测试题与控制量。
    Raises:
        OSError: 缺少公共基线。
    """
    evidence = Evidence("mock", ((BASE, (FIXTURES / PATCH).read_bytes()),), "mock", "mock")
    tasks = tuple(Task(f"dev{i}", f"origin{i}", f"fixture-{i}", evidence) for i in range(10))
    return tasks, Controls("offline", "offline", "local", "deny-write", "file", calls=2)


class Transport:
    """按工具消息回传状态返回合成回合，记录控制量。"""

    def __init__(self):
        """仅记录模式、工具名称和请求数。

        Args:
            无。
        Returns:
            无。
        Raises:
            无: 纯内存初始化。
        """
        self.seen = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        """首轮读基线、次轮提交，检查回传与预算。

        Args:
            **kwargs: 实际编码请求
        Returns:
            合成模型响应。
        Raises:
            AssertionError: 协议丢失。
        """
        mode = kwargs["extra_body"]["thinking"]["type"]
        tools = {t["function"]["name"] for t in kwargs["tools"]}
        self.seen.append((mode, len(tools)))
        assert kwargs["model"] == "offline" and kwargs["max_tokens"] == 8192
        if any(item["role"] == "tool" for item in kwargs["messages"]):
            prior = next(item for item in kwargs["messages"] if item.get("tool_calls"))
            assert prior["reasoning_content"] == "synthetic-provider-state"
            return reply(text="done")
        return reply("read_file", {"path": BASE})


def approve(task, root, answer):
    """读任务只核验冻结文件没有漂移。

    Args:
        task: 题目
        root: 独立目录
        answer: 交付回答
    Returns:
        只读任务是否允许交付。
    Raises:
        OSError: 原件丢失。
    """
    return (root / BASE).read_bytes() == dict(task.evidence.files)[BASE]


def judge(task, root, answer):
    """按最终文件评分，无审计调用要求。

    Args:
        task: 题目
        root: 独立目录
        answer: 交付回答
    Returns:
        文件核对结果。
    Raises:
        OSError: 读取失败。
    """
    return "pass" if (root / PATCH).read_bytes() == dict(task.evidence.files)[BASE] else "evidence"


def test_matrix_and_resume(tmp_path):
    """同题四臂实际运行，复跑跳过旧格并核对缺失计量。

    Args:
        tmp_path: 独立断点目录
    Returns:
        无。
    Raises:
        AssertionError: 配对或用量失真。
    """
    tasks, config = fixture()
    transport = Transport()
    args = (tasks, (), config, tmp_path, lambda: transport, approve, judge)
    report = run_matrix(*args, rates=(1, .1, 2))
    assert report["complete_pairs"] == 2 and len(report["missing_cells"]) == 32
    assert set(transport.seen) == {(m, n) for m in ("enabled", "disabled") for n in (7, 9)}
    assert len(transport.seen) == 16 and len(report["pairs"]) == 6
    for arm in ARMS:
        record = report["arms"][arm]
        assert record["n"] == record["N"] == 2 and record["requests"] == 4
        assert record["missing"]["reasoning_tokens"] == 4
    assert report["estimated_cost"] > 0
    assert "synthetic-provider-state" not in (tmp_path / "ablation_report.json").read_text(encoding="utf-8")
    assert run_matrix(*args, limit=3)["complete_pairs"] == 3
    assert len(transport.seen) == 24
    with pytest.raises(ValueError):
        run_matrix(tasks, (), replace(config, calls=5), *args[3:])


def test_control_and_protocol(tmp_path):
    """未授权请求、同源输入和响应版本漂移不得计分。

    Args:
        tmp_path: 临时目录
    Returns:
        无。
    Raises:
        AssertionError: 无效成绩进入报告。
    """
    tasks, config = fixture()
    tail = (tmp_path, Transport, approve, judge)
    with pytest.raises(PermissionError):
        run_matrix(tasks, (), config, *tail, live=True)
    with pytest.raises(ValueError):
        run_matrix(tasks, (replace(tasks[0], key="other", prompt="variant"),), config, *tail)
    result = run_matrix(tasks, (), replace(config, version="other"), *tail, limit=1)
    assert all(r["N"] == 0 for r in result["arms"].values())
    assert all(r["failure"] == "protocol" for r in result["rows"])


def test_frozen_offline_manifest():
    """业务清单固定分母，独立于参数化测试数量。

    Args:
        无。
    Returns:
        无。
    Raises:
        AssertionError: 编号、类别或校验器重复。
    """
    from evals.offline_suite import CASES
    assert len(CASES) == len({c[0] for c in CASES}) == len({c[5] for c in CASES}) == 28
    assert [sum(c[1] == i for c in CASES) for i in range(5)] == [5, 5, 5, 8, 5]
