"""R007付费请求时段门禁。上游注入有时区时钟和可信日历，下游请求边界逐次校验；UTC+8固定时区，缺日历从严拒绝可能高峰，不读取密钥或发HTTP。"""
from datetime import datetime, timedelta, timezone
from .types import ModelError

BEIJING = timezone(timedelta(hours=8))

class PaidCallDenied(ModelError):
    """开发期成本策略拒绝异常，诊断信息经过脱敏。

    Attributes:
        policy_reason (str): 可公开的策略诊断原因，不含供应商原文或用户配置内容。
    """
    def __init__(self, reason):
        """保存受控策略拒绝原因并初始化脱敏错误。
        
        Args:
            reason (str): 受控门禁拒绝原因，非供应商原文。
        
        Returns:
            None: 仅初始化内部状态，不触发模型或业务动作。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        self.policy_reason = reason
        super().__init__("auth")

    def as_dict(self):
        """返回供状态与用户摘要使用的结构化脱敏错误信息，不包含原始异常或推理字段。
        
        Args:
            无显式参数。
        
        Returns:
            dict[str, Any]: code/message/retryable等脱敏字段；策略拒绝额外带policy_reason。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        return {**super().as_dict(), "policy_reason": self.policy_reason}

class PaidCallGate:
    """每请求时段守卫。用可注入时钟和可信日历保证测试可复现；缺日历不擅自豁免周末。
    
    Attributes:
        mode (str): 开发期默认为 offpeak_only，生产部署可显式设为 disabled。
        _clock (Callable): 宿主注入的带时区时钟。
        _is_workday (Callable | None): 已核验的工作日日历；缺失时按保守策略拒绝可能的高峰请求。

    设计约束：
        每次请求都检查门禁；日历回调须采用宿主已核验的中国工作日日历。
    
        缺少可信日历时，对任何日期可能处于高峰的窗口从严拒绝；
        在这些窗口之外，无论是否节假日都属于非高峰时段。
    """
    def __init__(self, *, clock=None, is_workday=None, mode="offpeak_only"):
        """绑定可注入时钟/日历，默认时钟为带时区UTC。
        
        Args:
            mode (str): 开发期成本门禁模式，生产部署可显式关闭。
            clock (Callable[[], datetime] | None): 返回带时区当前时刻的可注入时钟。
            is_workday (Callable[[date], bool] | None): 宿主已核验日历判定；None不擅自豁免周末。
        
        Returns:
            None: 仅初始化内部状态，不触发模型或业务动作。
        
        Raises:
            ValueError: mode 不是 offpeak_only 或 disabled。
        """
        if mode not in ("offpeak_only", "disabled"):
            raise ValueError("invalid paid gate mode")
        self.mode = mode
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._is_workday = is_workday

    def check(self):
        """按UTC+8校验付费窗口；没有可信工作日日历时对可能高峰时段从严拒绝。
        
        Args:
            无显式参数。
        
        Returns:
            None: 校验成功继续；拒绝通过PaidCallDenied报告，不发送HTTP请求。
        
        Raises:
            PaidCallDenied: 时钟无时区、缺可信日历、日历返回非法类型或处于高峰。
            Exception: 调用者注入的时钟/日历自身异常原样传播。
        """
        # 原因：成本门禁必须可配置，不能写死为线上业务限制。
        if self.mode == "disabled":
            return
        current = self._clock()
        if current.tzinfo is None:
            raise PaidCallDenied("invalid_clock")
        local = current.astimezone(BEIJING)
        possible_peak = 9 <= local.hour < 12 or 14 <= local.hour < 18
        if not possible_peak:
            return
        # 原因：没有已核验日历就无法证明当天可豁免，默认拒绝可能高峰，避免意外付费。
        if self._is_workday is None:
            raise PaidCallDenied("verified_calendar_required")
        workday = self._is_workday(local.date())
        if not isinstance(workday, bool):
            raise PaidCallDenied("verified_calendar_required")
        if workday:
            raise PaidCallDenied("peak_window")
