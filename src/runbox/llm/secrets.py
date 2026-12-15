"""仅供用户本机授权入口使用的参数化秘密加载边界。位置由参数/受控环境提供，内容只注入内存配置；不硬编码私有位置、不记录真实值，AI注释整改不得执行这些读取函数。"""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path

from runbox.config import RunboxConfig


class SecretLoadError(ValueError):
    """不携带密钥文本或私有位置的配置读取错误；供用户本机入口安全展示。
    
    设计约束：
        外部秘密文件加载失败时抛出的脱敏异常。
    """


def resolve_secrets_path_from_env(
    env: Mapping[str, str] | None = None,
    *,
    var_name: str = "RUNBOX_SECRETS_FILE",
) -> Path:
    """从显式映射或受控启动环境取得文件位置参数；本函数不读取密钥内容。
    
    Args:
        env (Mapping[str, str] | None): 显式位置参数映射；None时该函数才检查启动环境。
        var_name (str): 存放位置参数的变量名，不是密钥值。
    
    Returns:
        Path: 参数化私有文件位置；不得打印、落盘或发送该具体位置。
    
    Raises:
        SecretLoadError: 显式映射/环境未给出所需位置参数。
    
    实现说明：
        从调用者显式传入的映射或 os.environ 中解析秘密文件位置参数。
    """
    source = os.environ if env is None else env
    raw = source.get(var_name, "").strip()
    if not raw:
        raise SecretLoadError(f"Missing required path parameter or {var_name}")
    return Path(raw)


def resolve_secrets_file(path_or_dir: str | Path) -> Path:
    """按调用者给出的文件/目录定位唯一候选文件；不猜测或硬编码私有位置。
    
    Args:
        path_or_dir (str | Path): 仅用户本机传入的私有文件/目录位置，不得打印或落盘该具体路径。
    
    Returns:
        Path: 用户本机传入位置中唯一匹配的文件；不读取文件正文。
    
    Raises:
        SecretLoadError: 路径不存在、类型不支持，或目录匹配不唯一。
        OSError: 文件系统遍历/状态读取失败。
    
    实现说明：
        根据显式文件或目录参数，定位唯一的 .env 或 .txt 秘密文件。
    """
    target = Path(path_or_dir)
    if not target.exists():
        raise SecretLoadError("Secrets path does not exist")
    if target.is_file():
        return target
    if target.is_dir():
        candidates = sorted(
            item
            for item in target.iterdir()
            if item.is_file() and (item.name == ".env" or item.suffix.lower() in (".env", ".txt"))
        )
        if len(candidates) != 1:
            raise SecretLoadError("Secrets directory must contain exactly one .env or .txt file")
        return candidates[0]
    raise SecretLoadError("Unsupported secrets path type")


def _parse_key_value_lines(raw_text: str) -> dict[str, str]:
    """解析受控KEY=VALUE文本，兼容注释、export和配对引号，不展开变量或执行表达式。
    
    Args:
        raw_text (str): 内存中的待解析文本；真实秘密不可记录。
    
    Returns:
        dict[str, str]: 非空键值映射，仅供内存注入，不得记录真实值。
    
    Raises:
        SecretLoadError: 非注释行缺少等号或键名为空；错误不回显真实值。
    """
    parsed: dict[str, str] = {}
    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].strip()
        if "=" not in stripped:
            raise SecretLoadError(f"Invalid KEY=VALUE syntax at line {line_no}")
        key, value = stripped.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            raise SecretLoadError(f"Empty key name at line {line_no}")
        clean_val = value.strip()
        if len(clean_val) >= 2 and clean_val[0] == clean_val[-1] and clean_val[0] in ("'", '"'):
            clean_val = clean_val[1:-1]
        if clean_val:
            parsed[clean_key] = clean_val
    return parsed


def load_config_from_secrets_file(
    path_or_dir: str | Path,
    *,
    overrides: Mapping[str, str] | None = None,
) -> RunboxConfig:
    """仅供用户本机授权入口读取参数化文件、筛选已知键并合并显式覆盖；输出错误不带内容。
    
    Args:
        path_or_dir (str | Path): 仅用户本机传入的私有文件/目录位置，不得打印或落盘该具体路径。
        overrides (Mapping[str, str] | None): 显式非空已知配置键覆盖。
    
    Returns:
        RunboxConfig: 已知键与显式覆盖合并后的校验配置，秘密字段按配置模型保护。
    
    Raises:
        SecretLoadError: 定位、读取、解码、键值解析或最终配置校验失败。
        OSError: 定位阶段底层文件系统异常可能原样传播。
    
    实现说明：
        从外部 .txt/.env 文件读取 RunboxConfig 已知配置键，不暴露其值。
    """
    secret_file = resolve_secrets_file(path_or_dir)
    try:
        raw_text = secret_file.read_text(encoding="utf-8-sig")
    except OSError:
        raise SecretLoadError("Unable to read secrets file") from None
    except UnicodeDecodeError:
        raise SecretLoadError("Secrets file must be valid UTF-8 text") from None

    parsed = _parse_key_value_lines(raw_text)
    aliases = {field.alias for field in RunboxConfig.model_fields.values() if field.alias}
    merged: dict[str, str] = {k: v for k, v in parsed.items() if k in aliases}
    if overrides:
        for key, value in overrides.items():
            if key in aliases and value:
                merged[key] = value
    try:
        return RunboxConfig.from_mapping(merged)
    except Exception:
        raise SecretLoadError("Invalid configuration value in secrets file") from None
