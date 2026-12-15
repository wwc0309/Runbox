/** 事件协议和具名监听清单。 */
import type {
  RunStatus,
  RunPhase,
  Source,
  Usage,
  PlanStep,
  ToolCall,
  SandboxExecution,
  ArtifactRef,
  SkillInfo,
  WorkingMemory,
  AuditReport,
  ApprovalRequest,
  RegistryRun,
  Span,
} from './types'
import type { CreateRunInput } from './api'
import type { SessionPayloads } from './session'
/** 会话信封类型出口。 */
export type { SessionStreamEvent } from './session'
/** 信封载荷表。
 */
export interface EventPayloadMap extends SessionPayloads {
  'run.created': CreateRunInput
  'run.status': { status: RunStatus; summary?: string }
  'run.phase': { phase: RunPhase }
  'plan.updated': { steps: PlanStep[] }
  'model.started': { id: string; step: number }
  'model.delta': { id: string; text: string }
  'model.completed': { id: string; ttft: number | null; usage: Usage; reasoning_content?: string }
  'tool.started': ToolCall
  'tool.finished': ToolCall
  'sandbox.ast_blocked': ToolCall & { module: string; line: number }
  'sandbox.exec': SandboxExecution
  'context.compressed': {
    groups: string[]
    saved: number
    mode: '主动' | '兜底重发'
    summaries: string[]
  }
  'artifact.created': ArtifactRef
  'skill.loaded': SkillInfo
  'memory.updated': WorkingMemory
  'audit.started': { delegation_id: string }
  'audit.event': { delegation_id: string; text: string }
  'audit.report': AuditReport
  'verify.result': { checks: [string, boolean][]; hint?: string }
  'approval.requested': ApprovalRequest
  'approval.resolved': ApprovalRequest
  'mcp.call': ToolCall & { idempotency_key: string; write: boolean }
  'gate.result': RegistryRun
  'usage.updated': Usage
  notice: {
    kind:
      | 'retry'
      | 'truncation_fix'
      | 'circuit_breaker'
      | 'no_progress'
      | 'paid_call_gate'
      | 'approval_required'
    text: string
  }
  'span.opened': Span
  'span.closed': Span
}
/** 事件判别键。
 */
export type EventType = keyof EventPayloadMap
/** 分配条件类型保证事件与载荷始终配对。
 */
export type RunboxEvent<T extends EventType = EventType> = T extends EventType
  ? {
      event_schema: 1
      seq: number
      run_id: string
      ts: string
      source: Source
      type: T
      payload: EventPayloadMap[T]
    }
  : never
/** 编译期检查具名事件完整性。
 */
export const eventTypes = Object.keys({
  'session.created': 1,
  'session.status': 1,
  'turn.started': 1,
  'user.message': 1,
  'steering.queued': 1,
  'steering.injected': 1,
  'clarification.requested': 1,
  'clarification.resolved': 1,
  'session.memory.updated': 1,
  'run.created': 1,
  'run.status': 1,
  'run.phase': 1,
  'plan.updated': 1,
  'model.started': 1,
  'model.delta': 1,
  'model.completed': 1,
  'tool.started': 1,
  'tool.finished': 1,
  'sandbox.ast_blocked': 1,
  'sandbox.exec': 1,
  'context.compressed': 1,
  'artifact.created': 1,
  'skill.loaded': 1,
  'memory.updated': 1,
  'audit.started': 1,
  'audit.event': 1,
  'audit.report': 1,
  'verify.result': 1,
  'approval.requested': 1,
  'approval.resolved': 1,
  'mcp.call': 1,
  'gate.result': 1,
  'usage.updated': 1,
  notice: 1,
  'span.opened': 1,
  'span.closed': 1,
} satisfies Record<EventType, 1>)
