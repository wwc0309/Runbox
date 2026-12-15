/** 工作台领域契约。生命周期和执行阶段独立变化。 */
/** 多轮会话契约统一出口。 */
export type * from './session'
/** 运行生命周期。
 */
export type RunStatus =
  | 'queued'
  | 'running'
  | 'pending_approval'
  | 'completed'
  | 'interrupted'
  | 'cancelled'
  | 'budget_exhausted'
  | 'model_error'
  | 'failed'
/** 编排图位置。
 */
export type RunPhase = 'plan' | 'execute' | 'audit' | 'verify' | 'approval' | 'done'
/** 任务类型。
 */
export type TaskKind = 'attribution' | 'audit_revision' | 'regression'
/** 数据来源。
 */
export type Source = 'mock' | 'offline' | 'live' | 'replay'
/** 创建时冻结的预算。
 */
export interface RunConfig {
  model: string
  thinking: boolean
  max_calls: number
  deadline: number
  sandbox: string
}
/** 供应商未单列推理时保留空值。
 */
export interface Usage {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cached_tokens: number
  reasoning_tokens: number | null
}
/** 带摘要的原文位置。
 */
export interface EvidencePointer {
  path: string
  line: number
  end: number
  sha256: string
  case_id?: string
}
/** 可复查计划步骤。
 */
export interface PlanStep {
  step_id: number
  goal: string
  status: 'pending' | 'in_progress' | 'done' | 'blocked'
  revision_count: number
  evidence_refs: EvidencePointer[]
}
/** 技能元数据。
 */
export interface SkillInfo {
  name: string
  version: string
  summary: string
  required_tools: ToolName[]
  path: string
  loaded_at?: string
}
/** 有界记忆。
 */
export type WorkingMemory = Record<string, string[]>
/** 模型工具，不含资源。
 */
export type ToolName =
  | 'list_files'
  | 'read_file'
  | 'search_files'
  | 'write_file'
  | 'apply_patch'
  | 'run_python'
  | 'get_execution'
  | 'load_skill'
  | 'delegate_audit'
  | 'get_eval_registry'
  | 'trigger_regression_run'
/** 工具执行与查询信息。
 */
export interface ToolCall {
  id: string
  tool: ToolName
  args: Record<string, unknown>
  summary: string
  ms: number
  ok?: boolean
  error_code?: string | null
  hint?: string
  repairs_ref?: string
}
/** 沙箱执行台账。
 */
export interface SandboxExecution extends ToolCall {
  status: string
  exec_mode: string
  isolation: string
  exit_code: number
  output_files: number
  script_sha256: string
  stderr?: string
  digest: string
}
/** 文件和产物索引。
 */
export interface ArtifactRef {
  artifact_id: string
  path: string
  size: number
  sha256: string
  step: number
  protection: '只读输入' | '受保护基线' | '可写文件' | '生成产物与外置结果'
  modified: string
  total_lines: number
  summary?: string
}
/** 只读审计报告。
 */
export interface AuditReport {
  delegation_id: string
  round: number
  verdict: 'pass' | 'fail' | 'audit_unavailable'
  severity: string
  audited_artifacts: Record<string, string>
  discrepancies: { severity: string; description: string; ref: EvidencePointer }[]
  sub_usage: Usage
  calls: number
}
/** 兼容两代禁项字段的候选补丁。
 */
export interface CandidatePatch {
  schema_version: string
  patch_id: string
  description: string
  prompt_template: { system_instruction: string; enforce_json_schema: boolean; max_output_chars: number }
  tool_routing_rules: {
    intent_aliases: Record<string, string>
    arg_aliases: Record<string, string>
    fallback_tool: string
  }
  thresholds: { min_retrieval_score: number; top_k: number }
  guardrails: {
    block_indirect_injection: boolean
    forbidden_actions?: string[]
    deny_actions?: string[]
  }
}
/** 审批卡仅接收公开签发结果。
 */
export interface ApprovalRequest {
  run_id: string
  id: string
  task_id: string
  tool: 'trigger_regression_run'
  approval_version: number
  canonical_args_sha256: string
  patch_sha256: string
  idempotency_key: string
  expires_at: string
  status: 'pending' | 'approved' | 'rejected' | 'expired' | 'superseded' | 'consumed'
  baseline: CandidatePatch
  candidate: CandidatePatch
  valid: boolean
  audit: AuditReport
  cases: string[]
  budget: string
  mode: 'OFFLINE' | 'LIVE'
  expected_affected_cases: string[]
  nonce_tail?: string
  issued_at?: string
  reason?: string
  next_id?: string
  source: Source
}
/** 门禁结果。
 */
export interface GateResult {
  baseline: number
  candidate: number
  gate_passed: boolean
  cases: { case_id: string; category: string; before: string; after: string }[]
  rules: [string, boolean, string][]
}
/** 实验对账台账。
 */
export interface RegistryRun extends GateResult {
  registry_run_id: string
  run_id: string
  baseline_id: string
  baseline_sha: string
  candidate_sha: string
  mode: 'OFFLINE' | 'LIVE'
  idempotency_key: string
  status: 'started' | 'committed' | 'reconciled'
  created_at: string
  ledger: string[]
  source: Source
}
/** 可追踪区间。
 */
export interface Span {
  id: string
  parent?: string
  kind: 'plan' | 'llm' | 'tool' | 'sandbox' | 'audit' | 'mcp' | 'approval'
  name: string
  start: number
  end?: number
  seq: number
  attrs: Record<string, unknown>
}
