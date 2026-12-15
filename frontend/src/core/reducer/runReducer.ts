/** 同步消费实时流、历史快照和回放事件。 */
import type { RunboxEvent } from '../../domain/events'
import type { RunSummary } from '../../domain/api'
import type {
  PlanStep,
  Span,
  ArtifactRef,
  AuditReport,
  ApprovalRequest,
  WorkingMemory,
  SkillInfo,
  RegistryRun,
} from '../../domain/types'
/** 运行物化状态。
 */
export interface RunState extends RunSummary {
  lastSeq: number
  events: RunboxEvent[]
  plan: PlanStep[]
  spans: Span[]
  files: ArtifactRef[]
  reports: AuditReport[]
  approval?: ApprovalRequest
  memory: WorkingMemory
  skills: SkillInfo[]
  gate?: RegistryRun
  context: number
  memoryTotal?: number
}
/** 安全初值。
 */
export const initial: RunState = {
  run_id: '',
  task_kind: 'attribution',
  goal: '',
  dataset: 'evalops_v1',
  config: {
    model: 'deepseek-flash',
    thinking: false,
    max_calls: 30,
    deadline: 300,
    sandbox: 'restricted_docker',
  },
  phase: 'plan',
  status: 'queued',
  source: 'mock',
  steps: 0,
  elapsed: 0,
  updated_at: '',
  usage: {
    input_tokens: 0,
    output_tokens: 0,
    cached_tokens: 0,
    reasoning_tokens: null,
    total_tokens: 0,
  },
  lastSeq: 0,
  events: [],
  plan: [],
  spans: [],
  files: [],
  reports: [],
  skills: [],
  memory: {},
  context: 0,
}
/** 拒绝旧事件，避免补发重复计费。
 * @param state 上一状态
 * @param ev 单个信封
 * @returns 下一状态
 */
export function reduceEvent(state: RunState, ev: RunboxEvent): RunState {
  if (ev.seq <= state.lastSeq || (state.run_id && ev.run_id !== state.run_id)) return state
  const s = {
    ...state,
    run_id: ev.run_id,
    lastSeq: ev.seq,
    updated_at: ev.ts,
    elapsed: Date.parse(ev.ts) - Date.parse(state.events[0]?.ts ?? ev.ts),
    events: [...state.events, ev],
    source: ev.source,
  }
  switch (ev.type) {
    case 'run.created':
      Object.assign(s, ev.payload)
      break
    case 'run.status':
      s.status = ev.payload.status
      break
    case 'run.phase':
      s.phase = ev.payload.phase
      break
    case 'plan.updated':
      s.plan = ev.payload.steps
      break
    case 'model.started':
      s.steps = ev.payload.step
      break
    case 'model.completed':
      s.context += ev.payload.usage.total_tokens
      break
    case 'context.compressed':
      s.context = Math.max(0, s.context - ev.payload.saved)
      break
    case 'usage.updated':
      s.usage = ev.payload
      break
    case 'artifact.created':
      s.files = [...s.files.filter((x) => x.path !== ev.payload.path), ev.payload]
      break
    case 'skill.loaded':
      s.skills = [...s.skills, ev.payload]
      break
    case 'memory.updated': {
      // 限制渲染和存储的条数，保留截断前数量供用户核对。
      let remaining = 12
      s.memoryTotal = Object.values(ev.payload).flat().length
      s.memory = Object.fromEntries(
        Object.entries(ev.payload).map(([group, lines]) => {
          const kept = lines.slice(0, remaining)
          remaining -= kept.length
          return [group, kept]
        }),
      )
      break
    }
    case 'audit.report':
      s.reports = [...s.reports, ev.payload]
      break
    case 'approval.requested':
    case 'approval.resolved':
      s.approval = ev.payload
      break
    case 'gate.result':
      s.gate = ev.payload
      break
    case 'span.opened':
      s.spans = [...s.spans, ev.payload]
      break
    case 'span.closed':
      s.spans = s.spans.map((x) => (x.id === ev.payload.id ? ev.payload : x))
      break
  }
  return s
}
/** 重建事件前缀。
 * @param events 有序事件
 * @param k 目标位置
 * @returns 完整视图
 */
export const fold = (events: RunboxEvent[], k = events.length) =>
  events.slice(0, k).reduce(reduceEvent, initial)
