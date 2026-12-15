/** 持续会话领域契约。每轮保留完整、独立的运行事件与审计边界。 */
import type { RunState } from '../core/reducer/runReducer'
import type { Source, Usage, WorkingMemory, TaskKind } from './types'
import type { RunboxEvent } from './events'
/** 对话调度状态，区别于运行生命周期。 */
export type SessionStatus = 'idle' | 'running' | 'waiting_clarification' | 'pending_approval' | 'error'
/** 用户消息投递模式，不含任何授权指令。 */
export type MessageMode = 'follow_up' | 'clarification_reply' | 'queue_steering'
/** 侧栏会话摘要。 */
export interface SessionSummary {
  session_id: string
  title: string
  dataset: string
  workspace_path: string
  status: SessionStatus
  turn_count: number
  active_run_id?: string
  total_usage: Usage
  created_at: string
  updated_at: string
  source: Source
}
/** 客户端幂等键和宿主消息编号分别保存。 */
export interface SessionMessage {
  message_id: string
  client_msg_id: string
  session_id: string
  turn_index: number
  run_id: string
  role: 'user' | 'assistant' | 'system'
  mode?: MessageMode
  content: string
  status: 'queued' | 'injected' | 'delivered'
  ts: string
}
/** 澄清仅恢复当前轮次，不能代替审批。 */
export interface ClarificationRequest {
  clarification_id: string
  run_id: string
  turn_index: number
  question: string
  options?: string[]
  status: 'pending' | 'answered' | 'cancelled'
  answer?: string
  ts: string
}
/** 单轮会话投影。 */
export interface TurnState {
  turn_index: number
  run_id: string
  user_message: SessionMessage
  run: RunState
  clarification?: ClarificationRequest
  steering_queue: SessionMessage[]
  injected_messages: SessionMessage[]
  messages: SessionMessage[]
}
/** 会话控制事件载荷，供事件表编译期检查。 */
export interface SessionPayloads {
  'session.created': SessionSummary
  'session.status': { status: SessionStatus; active_run_id?: string }
  'turn.started': {
    turn_index: number
    run_id: string
    user_message: SessionMessage
    task_kind: TaskKind
  }
  'user.message': SessionMessage
  'steering.queued': SessionMessage
  'steering.injected': {
    message_id: string
    client_msg_id: string
    run_id: string
    turn_index: number
    after_call_id?: string
    content?: string
  }
  'clarification.requested': ClarificationRequest
  'clarification.resolved': ClarificationRequest
  'session.memory.updated': WorkingMemory
}
/** 会话游标负责断线补发，局部游标负责每轮独立回放。 */
export type SessionStreamEvent = RunboxEvent & {
  session_id?: string
  turn_index?: number
  session_seq?: number
  run_seq?: number
}
/** 服务端快照，保留与游标对应的原始前缀。 */
export interface SessionSnapshot extends SessionSummary {
  last_seq: number
  session_memory: WorkingMemory
  turns: (Pick<
    TurnState,
    'turn_index' | 'run_id' | 'user_message' | 'clarification' | 'steering_queue'
  > & { events: RunboxEvent[] })[]
  events: SessionStreamEvent[]
}
/** 会话搜索条件。 */
export interface SessionQuery {
  search?: string
  status?: SessionStatus
  limit?: number
}
/** 新会话可选首条问题。 */
export interface CreateSessionInput {
  title?: string
  dataset?: 'evalops_v1'
  content?: string
  client_msg_id?: string
}
/** 用户消息的目标运行必须属于当前会话。 */
export interface SendMessageInput {
  client_msg_id: string
  content: string
  mode: MessageMode
  target_run_id?: string
}
/** 重投时返回第一次的消息标识。 */
export interface SendMessageResult {
  accepted: boolean
  deduplicated: boolean
  message: SessionMessage
  run_id?: string
}
