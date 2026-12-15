"""S2-0G 目录骨架与显式配置冒烟测试，不访问网络或执行业务工作流。"""

import ast
import importlib
import pkgutil

import pytest
from pydantic import ValidationError

from runbox.config import RunboxConfig


def test_repo_scaffold_and_configuration(project_root, isolated_workspace, monkeypatch):
    """核对可导入性、占位边界及显式配置。

    Args:
        project_root: 隔离工程根。
        isolated_workspace: 独立工作区。
        monkeypatch: 环境替换夹具。
    Returns:
        无。
    Raises:
        AssertionError: 模块结构或配置不符。
    """
    import runbox

    modules = [item.name for item in pkgutil.walk_packages(runbox.__path__, "runbox.")]
    for module in modules:
        importlib.import_module(module)
    placeholders = (
        "context workspace sandbox skills audit security mcp "
        "storage"
    ).split()
    for module in ("server.app", "server.worker", "server.sse", "web.static", "trace.collector", "trace.replay"):
        assert f"runbox.{module}" in modules
    for package in placeholders:
        source = project_root / "src" / "runbox" / package / "__init__.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        assert len(tree.body) == 1 and ast.get_docstring(tree)
        assert f"runbox.{package}" in modules
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-test-only")
    config = RunboxConfig()
    assert config.deepseek_api_key is None
    assert config.exec_mode == "docker" and config.thinking_mode == "disabled"
    assert config.model_id is None and config.project_root == project_root
    explicit = RunboxConfig.from_mapping({
        "DEEPSEEK_API_KEY": "synthetic-test-only",
        "RUNBOX_HMAC_SECRET": "synthetic-test-only",
        "RUNBOX_EXEC_MODE": "subprocess",
    })
    assert explicit.exec_mode == "subprocess"
    assert "synthetic-test-only" not in repr(explicit)
    assert "deepseek_api_key" not in explicit.model_dump()
    assert "hmac_secret" not in explicit.model_dump()
    with pytest.raises(ValidationError):
        RunboxConfig(exec_mode="unrestricted")
    with pytest.raises(ValidationError):
        RunboxConfig(project_root="relative")
    scratch = RunboxConfig(project_root=isolated_workspace)
    assert scratch.workspace_root == isolated_workspace / ".runbox" / "workspaces"
    assert not scratch.workspace_root.exists()
