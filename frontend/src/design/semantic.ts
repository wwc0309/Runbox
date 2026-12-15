/** 状态与工具语义集中定义，颜色始终配文字和图标。 */
import {
  CircleCheck,
  Clock,
  TriangleAlert,
  PauseCircle,
  Activity,
  ShieldQuestion,
  XCircle,
  OctagonX,
  Unplug,
} from 'lucide-react'
import type { ToolName } from '../domain/types'
/** 生命周期映射。
 */
export const statuses = {
  queued: ['排队中', 'muted', Clock],
  running: ['运行中', 'workspace', Activity],
  pending_approval: ['待审批', 'signal', ShieldQuestion],
  completed: ['已完成', 'success', CircleCheck],
  interrupted: ['已中断', 'danger', Unplug],
  cancelled: ['已取消', 'muted', PauseCircle],
  budget_exhausted: ['预算耗尽', 'danger', OctagonX],
  model_error: ['模型错误', 'danger', TriangleAlert],
  failed: ['失败', 'danger', XCircle],
} as const
/** 任务文案。
 */
export const kinds = {
  attribution: 'Badcase 归因分析',
  audit_revision: '归因下钻与独立审计',
  regression: '受控回归验证',
}
/** 目标模板。
 */
export const templates = {
  attribution: '分析评测轨迹，生成失败分布与归因报告',
  audit_revision: '独立复核归因证据，修订报告与候选补丁',
  regression: '验证候选补丁并对比基线，检查回归门禁',
}
/** 按工具分组。
 * @param tool 工具名
 * @returns 语义色键
 */
export const group = (tool: ToolName) =>
  tool === 'delegate_audit'
    ? 'audit'
    : tool === 'load_skill'
      ? 'skill'
      : ['run_python', 'get_execution'].includes(tool)
        ? 'exec'
        : ['get_eval_registry', 'trigger_regression_run'].includes(tool)
          ? 'mcp'
          : 'workspace'
