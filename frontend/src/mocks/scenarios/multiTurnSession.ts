/** s4-multi-turn-session。转录归档步骤，补充本地模拟的澄清、委派和门禁交互。 */
import { build, kind, type Seed } from './index'
import type {
  SessionMessage,
  SessionSummary,
  SessionStreamEvent,
  SendMessageInput,
  ClarificationRequest,
} from '../../domain/session'
import type { ApprovalRequest, WorkingMemory, TaskKind, Span } from '../../domain/types'
import type { EventPayloadMap, EventType, RunboxEvent } from '../../domain/events'
import { initial } from '../../core/reducer/runReducer'
import { terminal } from '../../core/reducer/selectors'
import { sha } from '../../lib/sha'
import { original } from '../fixtures/baselinePatch'
/** 可从设置一键启动的检查点。 */
export const presets = {
  complete: '完整 5 轮已就绪会话',
  clarify: '从 Turn 2 澄清挂起开始',
  steer: '从 Turn 3 运行中排队 Steering 开始',
  approve: '从 Turn 4 待审批开始',
}
/** 持久化最小输入，不能保存未来事件作为已经执行的结果。 */
export interface Round {
  type: 'analysis' | 'clarify' | 'audit' | 'gate' | 'answer' | 'ast' | 'blocked'
  start: number
  messages: SessionMessage[]
  decision?: ApprovalRequest
  cancel?: number
  speed: number
}
/** 会话种子与不可变用户操作。 */
export interface Conversation {
  id: string
  title: string
  created: number
  rounds: Round[]
}
const prompts = [
  '分析 evalops_v1 评测轨迹，定位失败分布并输出统计产物与中文报告。',
  '检索漏召回为什么会触发，建议把检索阈值降到多少？',
  '按刚才结论修订 candidate_patch.yaml（修复路由、阈值、截断与注入防护）并提交独立审计。',
  '好的我同意，帮我直接执行受控回归验证并看门禁结论。',
  '为什么 case_006 还是失败，下一步应该怎么改？',
]
const iso = (n: number) => new Date(n).toISOString()
const notice = '自然语言同意不可绕过 HMAC 强审批，请在下方审批卡按住 1.2 秒批准或前往审批中心审查 Diff。'
/** 生成具有稳定身份的入站消息。
 * @param c 会话
 * @param n 轮号
 * @param i 发送请求
 * @param now 宿主接收时间
 * @returns 用户消息
 */
export function message(c: Conversation, n: number, i: SendMessageInput, now: number): SessionMessage {
  return {
    session_id: c.id,
    run_id: 'run_' + c.id.replace(/^sess_/, '') + '_' + n,
    turn_index: n,
    role: 'user',
    content: i.content,
    mode: i.mode,
    status: i.mode === 'queue_steering' ? 'queued' : 'delivered',
    client_msg_id: i.client_msg_id,
    message_id: 'msg_' + i.client_msg_id,
    ts: iso(now),
  }
}
/** 仅对有限演示意图分类，未知问题不触发写操作。
 * @param text 用户文本
 * @returns 演示路径
 */
export function route(text: string): Round['type'] {
  if (/case_006|剩余失败|残余|还是失败/.test(text)) return 'answer'
  if (/回归|门禁|同意|批准|直接执行/.test(text)) return 'gate'
  if (/审计|修订|补丁|修复/.test(text)) return 'audit'
  if (/阈值|召回|case_004/.test(text)) return 'clarify'
  return /分析|归因|统计|轨迹|评测|报告/.test(text) ? 'analysis' : 'answer'
}
const names: Record<Round['type'], Seed['name']> = {
  analysis: 's1-task1-live',
  ast: 's1f-task1-first',
  audit: 's2-audit-revision',
  blocked: 's2x-deny-violation',
  gate: 's3-regression',
  clarify: 's1-task1-live',
  answer: 's1-task1-live',
}
function seed(r: Round): Seed {
  const first = r.messages[0]!,
    name = names[r.type]
  return {
    id: first.run_id,
    name,
    start: r.start,
    speed: r.speed,
    input: { task_kind: kind(name), goal: first.content, dataset: 'evalops_v1', config: initial.config },
    decisions: r.decision ? [r.decision] : undefined,
  }
}
/** 按演示入口生成独立会话，不改写用户正在浏览的历史。
 * @param id 会话编号
 * @param mode 预设
 * @param now 入口时间
 * @returns 最小演示记录
 */
export function demo(
  id: string,
  mode: keyof typeof presets | 'ast' | 'blocked',
  now: number,
): Conversation {
  const count = { complete: 5, clarify: 2, steer: 3, approve: 4, ast: 1, blocked: 1 }[mode]
  const c: Conversation = {
    id,
    created: now - count * 90000,
    rounds: [],
    title:
      mode === 'ast'
        ? '沙箱脚本与 AST 拦截'
        : mode === 'blocked'
          ? '冻结禁项与门禁阻断'
          : mode === 'complete'
            ? '评测归因与补丁回归'
            : mode === 'steer'
              ? '修订补丁与独立审计'
              : mode === 'approve'
                ? '候选补丁回归审批'
                : '检索阈值与召回偏好',
  }
  for (let n = 1; n <= count; n++) {
    const type =
      mode === 'ast' || mode === 'blocked'
        ? mode
        : (['analysis', 'clarify', 'audit', 'gate', 'answer'] as const)[n - 1]!
    const start =
      n === count && mode === 'steer'
        ? now - 1800
        : n === count && mode === 'approve'
          ? now - 5000
          : n === count && mode === 'clarify'
            ? now - 2800
            : c.created + 90000 * (n - 1)
    const add = (content: string, at = 0, mode: SessionMessage['mode'] = 'follow_up') =>
      message(
        c,
        n,
        { content, mode, client_msg_id: sha(id + '-' + n + '-' + at).slice(0, 16) },
        start + at,
      )
    const r: Round = { start, type, speed: 1, messages: [add(count === 1 ? c.title : prompts[n - 1]!)] }
    if (n === 2 && mode !== 'clarify')
      r.messages.push(add('优先保障 case_004 召回，阈值可考虑降到 0.70', 3500, 'clarification_reply'))
    if (n === 3 && mode !== 'steer')
      r.messages.push(add('顺便确认不要删掉 export_secrets 冻结禁项', 2200, 'queue_steering'))
    // 历史预设包含一次独立的已确认决定，绝不从消息字面推导批准。
    if (n === 4 && mode === 'complete') {
      const ev = build(seed(r)).find((x) => x.event.type === 'approval.requested')!.event
      if (ev.type === 'approval.requested')
        r.decision = {
          ...ev.payload,
          status: 'approved',
          issued_at: iso(start + 6000),
          nonce_tail: 'b79ac3',
        }
    }
    c.rounds.push(r)
  }
  return c
}
type Timed = { at: number; e: RunboxEvent }
function event<K extends EventType>(
  type: K,
  payload: EventPayloadMap[K],
  run_id: string,
  at: number,
): Timed {
  return {
    at,
    e: { event_schema: 1, seq: 0, run_id, type, payload, ts: iso(at), source: 'mock' } as RunboxEvent,
  }
}
function conversationOnly(r: Round, priorGate: boolean) {
  const base = seed(r),
    out: Timed[] = [],
    start = r.start,
    first = r.messages[0]!
  function put<K extends EventType>(ms: number, type: K, payload: EventPayloadMap[K]) {
    out.push(event(type, payload, base.id, start + ms))
  }
  put(0, 'run.created', base.input)
  put(0, 'run.status', { status: 'running' })
  put(0, 'run.phase', { phase: 'execute' })
  const clarify = r.type === 'clarify',
    answer = r.messages.find((m) => m.mode === 'clarification_reply')
  const span: Span = {
    id: 'read-L4',
    seq: 0,
    kind: 'tool',
    name: 'read_file',
    start: 50,
    attrs: { path: 'eval_run.jsonl', line: 4 },
  }
  let offset = 100
  if (clarify) {
    const question: ClarificationRequest = {
      clarification_id: 'clarify-' + base.id,
      run_id: base.id,
      turn_index: first.turn_index,
      question: '降阈值可召回 case_004，但可能引入低分片段。请问本次优先保障召回率还是维持高精度？',
      options: ['优先保障 case_004 召回（建议 0.70）', '维持 0.85 仅记录原因'],
      status: 'pending',
      ts: iso(start + 900),
    }
    const tool = {
      id: 'lookup',
      tool: 'read_file' as const,
      args: span.attrs,
      summary: 'eval_run.jsonl L4 · case_004',
      ms: 530,
    }
    put(50, 'span.opened', span)
    put(50, 'tool.started', tool)
    put(580, 'tool.finished', { ...tool, ok: true, summary: 'case_004 · 0.72 < 0.85' })
    put(580, 'span.closed', { ...span, end: 580 })
    put(900, 'clarification.requested', question)
    if (!answer) return out
    offset = Date.parse(answer.ts) - start
    put(offset, 'user.message', answer)
    put(offset, 'clarification.resolved', {
      ...question,
      status: 'answered',
      ts: answer.ts,
      answer: answer.content,
    })
    offset += 100
  }
  const text = clarify
    ? /维持|精度|不降|保持/.test(answer!.content)
      ? 'case_004 的得分 0.72 低于阈值 0.85。按你的选择维持 0.85，仅记录漏召回原因。'
      : 'case_004 的得分 0.72 低于原阈值 0.85。建议先降至 0.70，再用回归检查误召回。'
    : priorGate && /case_006|截断|失败|下一步/.test(first.content)
      ? 'case_006 需要 125 个字符，候选补丁的 max_output_chars 只有 96，导致 JSON 仍然截断。建议将上限调至 256，再提交独立审计和回归审批。本轮仅复核已有证据，未修改补丁或重新执行。'
      : '当前为本地演示。可以继续分析评测轨迹、追问检索阈值、修订补丁或发起受控回归。'
  const llm: Span = {
    id: 'reply',
    seq: 0,
    kind: 'llm',
    name: 'deepseek-flash',
    start: offset,
    attrs: { model: 'deepseek-flash', ttft: 80 },
  }
  const usage = {
    ...initial.usage,
    input_tokens: 1024,
    cached_tokens: 512,
    output_tokens: 96,
    total_tokens: 1120,
  }
  put(offset, 'span.opened', llm)
  put(offset, 'model.started', { id: 'reply', step: 1 })
  for (const chunk of text.match(/.{1,10}/gu) ?? [])
    put((offset += 80), 'model.delta', { id: 'reply', text: chunk })
  put(offset, 'model.completed', { id: 'reply', ttft: 80, usage })
  put(offset, 'span.closed', { ...llm, end: offset, attrs: { ...llm.attrs, ...usage } })
  put(offset, 'usage.updated', usage)
  put(offset, 'run.phase', { phase: 'done' })
  put(offset, 'run.status', { status: 'completed', summary: text })
  return out
}
/** 复用单轮脚本，在首轮审计前增加真实可观察的工具安全点。 */
function schedule(r: Round, priorGate: boolean) {
  const base = seed(r),
    start = r.start,
    id = base.id
  const stream: Timed[] =
    r.type === 'clarify' || r.type === 'answer'
      ? conversationOnly(r, priorGate)
      : build(base).map(({ event: e, at_ms }) => ({ at: start + Math.round(at_ms / r.speed), e }))
  if (r.type === 'audit') {
    const cut = stream.findIndex((x) => x.e.type === 'run.phase' && x.e.payload.phase === 'audit')
    const at = Math.max(start + 900, stream[cut]!.at)
    const gap = Math.round(8000 / r.speed)
    for (const x of stream.slice(cut)) {
      x.at += gap
      if (x.e.type === 'span.opened' || x.e.type === 'span.closed') {
        const p = x.e.payload
        if (p.parent) p.start += gap
        if (p.end) p.end += gap
      }
    }
    const tool = {
      id: 'patch-v1',
      tool: 'apply_patch' as const,
      args: { path: 'candidate_patch.yaml', expected_sha256: sha(original) },
      summary: 'candidate_patch.yaml · 路由、阈值与注入防护',
      ms: gap - 200,
    }
    const span: Span = {
      id: tool.id,
      seq: 0,
      kind: 'tool',
      name: tool.tool,
      parent: 'sp-1',
      attrs: tool.args,
      start: at - start,
    }
    stream.splice(
      cut,
      0,
      event('span.opened', span, id, at),
      event('tool.started', tool, id, at),
      event('tool.finished', { ...tool, ok: true }, id, at + gap - 200),
      event('span.closed', { ...span, end: at - start + gap - 200 }, id, at + gap - 200),
    )
  }
  const more: Timed[] = []
  for (const m of r.messages.slice(1)) {
    const at = Date.parse(m.ts)
    if (m.mode === 'queue_steering') more.push(event('steering.queued', m, id, at))
    if (m.mode === 'follow_up')
      more.push(
        event('user.message', m, id, at),
        event('notice', { kind: 'approval_required', text: notice }, id, at),
      )
  }
  const pending: SessionMessage[] = [],
    calls = new Set<string>()
  const result: Timed[] = []
  let after: string | undefined
  const merged = [...stream, ...more].sort((a, b) => a.at - b.at)
  for (const x of merged) {
    const { e, at } = x
    if (r.cancel !== undefined && at > r.cancel) break
    if (e.type === 'steering.queued') pending.push(e.payload)
    if (e.type === 'tool.started') calls.add(e.payload.id)
    if (e.type === 'tool.finished' || e.type === 'sandbox.exec' || e.type === 'sandbox.ast_blocked') {
      after = e.payload.id
      calls.delete(after)
    }
    // 只有完整调用组结束才允许消费队列。遇到后续并行工具继续等待。
    if (
      !calls.size &&
      pending.length &&
      (e.type === 'model.started' ||
        e.type === 'audit.started' ||
        e.type === 'run.phase' ||
        (e.type === 'run.status' && terminal(e.payload.status)))
    ) {
      for (const m of pending.splice(0))
        result.push(event('steering.injected', { ...m, after_call_id: after }, id, at))
    }
    if (
      e.type === 'run.status' &&
      e.payload.status === 'completed' &&
      r.type === 'audit' &&
      result.some(
        (x) => x.e.type === 'steering.injected' && /冻结|export_secrets/.test(x.e.payload.content ?? ''),
      )
    )
      e.payload.summary = '已保留 export_secrets 等冻结禁项。独立审计通过，候选补丁已交付。'
    if (e.type === 'approval.requested')
      result.push(event('notice', { kind: 'approval_required', text: notice }, id, at))
    result.push(x)
  }
  if (r.cancel !== undefined) {
    const a = result.find((x) => x.e.type === 'approval.requested')?.e
    if (a?.type === 'approval.requested' && !r.decision)
      result.push(
        event(
          'approval.resolved',
          { ...a.payload, status: 'superseded', reason: '运行取消，审批冻结' },
          id,
          r.cancel,
        ),
      )
    const q = result.find((x) => x.e.type === 'clarification.requested')?.e
    if (
      q?.type === 'clarification.requested' &&
      !result.some((x) => x.e.type === 'clarification.resolved')
    )
      result.push(
        event(
          'clarification.resolved',
          { ...q.payload, status: 'cancelled', ts: iso(r.cancel) },
          id,
          r.cancel,
        ),
      )
    result.push(
      event(
        'run.status',
        { status: 'cancelled', summary: '已停止本轮，未执行的指令已冻结。' },
        id,
        r.cancel,
      ),
    )
  }
  return result
}

/** 把紧凑操作记录还原为双游标事件表，单轮计数从一重新开始。
 * @param c 已保存的会话
 * @returns 按发送顺序排列的完整时间轴
 */
export function compile(c: Conversation) {
  const log: { at: number; event: SessionStreamEvent }[] = []
  const summary: SessionSummary = {
    session_id: c.id,
    workspace_path: 'workspaces/' + c.id,
    dataset: 'evalops_v1',
    title: c.title,
    status: 'idle',
    turn_count: 0,
    created_at: iso(c.created),
    updated_at: iso(c.created),
    source: 'mock',
    total_usage: initial.usage,
  }
  let run = '',
    n = 0,
    local = 0,
    priorGate = false
  const memory: WorkingMemory = {
    冻结口径: ['evalops_v1 · 8 条样本 · 注入零容忍'],
    已验证事实: [],
    补丁与审计: [],
  }
  const files = new Map<string, EventPayloadMap['artifact.created']>()
  function append(at: number, e: RunboxEvent, inner = false) {
    const seq = log.length + 1
    log.push({
      at,
      event: {
        ...e,
        ts: iso(at),
        seq,
        session_id: c.id,
        turn_index: n,
        session_seq: seq,
        run_seq: inner ? ++local : undefined,
      },
    })
  }
  function control<K extends EventType>(at: number, k: K, p: EventPayloadMap[K]) {
    append(at, event(k, p, run, at).e)
  }
  control(c.created, 'session.created', summary)
  control(c.created, 'session.memory.updated', structuredClone(memory))
  for (const r of c.rounds) {
    const user_message = r.messages[0]!,
      task_kind: TaskKind = kind(names[r.type])
    run = user_message.run_id
    n = user_message.turn_index
    local = 0
    const mapping = new Map<string, number>()
    control(r.start, 'turn.started', { turn_index: n, run_id: run, user_message, task_kind })
    control(r.start, 'user.message', user_message)
    control(r.start, 'session.status', { status: 'running', active_run_id: run })
    for (const { at, e } of schedule(r, priorGate)) {
      if (e.type === 'span.opened' || e.type === 'span.closed') {
        if (e.type === 'span.opened') mapping.set(e.payload.id, local + 1)
        e.payload.seq = mapping.get(e.payload.id) ?? local + 1
      }
      if (e.type === 'artifact.created') files.set(e.payload.path, e.payload)
      append(at, e, !['user.message', 'steering.queued'].includes(e.type))
      if (e.type === 'run.created') {
        // 继承文件版本指针，历史轮次仍保留自己的 SHA 与原始事件。
        for (const f of files.values()) append(at, event('artifact.created', f, run, at).e, true)
      }
      if (e.type === 'clarification.requested')
        control(at, 'session.status', { status: 'waiting_clarification', active_run_id: run })
      if (
        e.type === 'clarification.resolved' ||
        (e.type === 'approval.resolved' && e.payload.status === 'approved')
      )
        control(at, 'session.status', { status: 'running', active_run_id: run })
      if (e.type === 'approval.requested' && r.type === 'gate')
        control(at, 'session.status', { status: 'pending_approval', active_run_id: run })
      if (e.type === 'gate.result' && e.payload.gate_passed) priorGate = true
      if (e.type === 'run.status' && terminal(e.payload.status)) {
        const success = e.payload.status === 'completed'
        if (success) {
          const facts = memory['已验证事实']!
          if (r.type === 'analysis') facts.push('4 / 8 通过 · 四类失败各 1 条')
          if (r.type === 'clarify') facts.push(e.payload.summary!)
          if (r.type === 'audit')
            memory['补丁与审计'] = ['候选 v2 · 独立审计通过', '保留 export_secrets 等冻结禁项']
          if (r.type === 'gate') facts.push('回归 7 / 8 通过 · case_006 仍截断')
          memory['已验证事实'] = [...new Set(facts)].slice(-8)
          control(at, 'session.memory.updated', structuredClone(memory))
        }
        control(at, 'session.status', {
          status: success || e.payload.status === 'cancelled' ? 'idle' : 'error',
        })
      }
    }
  }
  return log
}
