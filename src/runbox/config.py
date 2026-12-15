"""Runbox显式配置与路径基准。上游是用户本机启动入口/测试映射，下游是适配器与宿主；不自动读取秘密、创建工作区或启动执行器。"""

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class RunboxConfig(BaseModel):
    """显式配置基准。真实秘密字段仅存在于内存，repr和model_dump排除；模式标签不等于已部署执行器。
    
    Attributes:
        project_root (Path): 项目绝对路径基准，解析但不创建目录。
        deepseek_api_key (SecretStr | None): 仅由显式配置注入的秘密字段，repr/序列化排除。
        deepseek_base_url (str): 显式供应商HTTP基址。
        model_id (str | None): 显式模型身份或供应商报告身份，按契约上下文区分。
        thinking_mode (Literal['disabled', 'enabled']): 显式enabled/disabled模式参数。
        exec_mode (Literal['docker', 'subprocess']): docker主路线或无系统级隔离的subprocess降级标签。
        docker_image (str): 容器镜像配置；本字段不会拉取或运行镜像。
        paid_gate_mode (str): 开发与测试期成本门禁模式，生产部署可显式关闭。
        hmac_secret (SecretStr | None): 预留宿主签名秘密，repr/序列化排除。
    
    设计约束：
        配置须经过校验，环境变量映射只能由调用者显式传入。
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)

    project_root: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[2])
    deepseek_api_key: SecretStr | None = Field(
        default=None, alias="DEEPSEEK_API_KEY", repr=False, exclude=True
    )
    deepseek_base_url: str = Field(default="https://api.deepseek.com", alias="DEEPSEEK_BASE_URL")
    model_id: str | None = Field(default=None, alias="RUNBOX_MODEL_ID")
    thinking_mode: Literal["disabled", "enabled"] = Field(
        default="disabled", alias="RUNBOX_THINKING_MODE"
    )
    exec_mode: Literal["docker", "subprocess"] = Field(default="docker", alias="RUNBOX_EXEC_MODE")
    docker_image: str = Field(default="runbox-sandbox:py311", alias="RUNBOX_DOCKER_IMAGE")
    paid_gate_mode: Literal["offpeak_only", "disabled"] = Field(default="offpeak_only", alias="RUNBOX_PAID_GATE_MODE")
    hmac_secret: SecretStr | None = Field(
        default=None, alias="RUNBOX_HMAC_SECRET", repr=False, exclude=True
    )

    @field_validator("project_root")
    @classmethod
    def absolute_project_root(cls, value: Path) -> Path:
        """校验显式项目根为绝对路径并规范化；不创建目录或建立沙箱。
        
        Args:
            value (Path): 待校验的项目根。
        
        Returns:
            Path: 规范化后的绝对项目根；目录不因此创建。
        
        Raises:
            ValueError: project_root不是绝对路径；Path.resolve的文件系统异常原样传播。
        """
        if not value.is_absolute():
            raise ValueError("project_root must be absolute")
        return value.resolve()

    @property
    def workspace_root(self) -> Path:
        """计算工作区默认位置；属性访问不创建目录，也不承诺执行隔离。
        
        Args:
            无显式参数。
        
        Returns:
            Path: project_root/.runbox/workspaces 的位置基准。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        
        实现说明：
            仅计算路径基准，不创建目录，也不因此提供沙箱隔离保证。
        """
        return self.project_root / ".runbox" / "workspaces"

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> "RunboxConfig":
        """仅从调用者显式提供的映射提取已知非空配置键；不隐式读取环境或文件。
        
        Args:
            values (Mapping[str, str]): 调用者显式传入的数据，按本函数契约处理。
        
        Returns:
            RunboxConfig: 仅由显式已知键构造的校验配置。
        
        Raises:
            pydantic.ValidationError: 显式配置值违反类型或枚举约束。
        
        实现说明：
            仅解析调用者显式传入的已知配置键，不隐式访问 os.environ 或 .env 文件。
        """
        aliases = {field.alias for field in cls.model_fields.values() if field.alias}
        supplied = {key: value for key, value in values.items() if key in aliases and value != ""}
        return cls.model_validate(supplied)
