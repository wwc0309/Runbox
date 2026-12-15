/** 宿主接口的数据传输对象。 */
import type {
  TaskKind,
  RunConfig,
  RunStatus,
  RunPhase,
  Source,
  Usage,
  ArtifactRef,
  ApprovalRequest,
  RegistryRun,
} from './types'
import type { RunboxEvent } from './events'
/** 启动参数。
 */
export interface CreateRunInput {
  task_kind: TaskKind
  goal: string
  dataset: 'evalops_v1'
  config: RunConfig
}
/** 运行列表条件。
 */
export interface RunQuery {
  status?: RunStatus
  kind?: TaskKind
  limit?: number
  cursor?: string
}
/** 运行概览。
 */
export interface RunSummary extends CreateRunInput {
  run_id: string
  phase: RunPhase
  status: RunStatus
  usage: Usage
  steps: number
  elapsed: number
  updated_at: string
  source: Source
}
/** 包含截至游标的历史事件。
 */
export interface RunSnapshot extends RunSummary {
  last_seq: number
  events: RunboxEvent[]
  pending_id?: string
}
/** 文件索引。
 */
export type FileNode = ArtifactRef
/** 文件分块。
 */
export interface FileContent extends FileNode {
  content: string
}
/** 审批筛选。
 */
export interface ApprovalQuery {
  status?: ApprovalRequest['status']
}
/** 与版本绑定的决定。
 */
export interface ApprovalDecisionInput {
  decision: 'approve' | 'reject'
  approval_version: number
  canonical_args_sha256: string
  idempotency_key: string
  reason?: string
}
/** 决策快照。
 */
export type ApprovalDecisionResult = ApprovalRequest
/** 逐例对比。
 */
export type GateComparison = RegistryRun
/** 连接状态。
 */
export type ConnectionStatus = 'open' | 'reconnecting' | 'closed'
