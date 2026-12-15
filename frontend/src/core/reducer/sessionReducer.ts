/** 会话归约器。只以事件和上一状态为输入，运行状态仍由原有归约器更新。 */
import type {
  SessionSummary,
  SessionStreamEvent,
  TurnState,
  SessionSnapshot,
  SessionStatus,
} from '../../domain/session'
import type { Usage, WorkingMemory } from '../../domain/types'
import { initial, reduceEvent, fold } from './runReducer'
/** 会话投影，仅包含可从快照重建的业务信息。 */
export interface SessionState extends SessionSummary {
  lastSeq: number
  turns: TurnState[]
  session_memory: WorkingMemory
}
/** 空会话不复用其他运行的记忆。 */
export const emptySession: SessionState = {
  session_id: '',
  title: '',
  dataset: 'evalops_v1',
  workspace_path: '',
  status: 'idle',
  turn_count: 0,
  total_usage: initial.usage,
  created_at: '',
  updated_at: '',
  source: 'mock',
  lastSeq: 0,
  turns: [],
  session_memory: {},
}
/** 计算会话总量，任一轮未单列推理用量时不推断为零。
 * @param turns 轮次
 * @returns 会话累计用量
 */
export function sumUsage(turns: TurnState[]): Usage {
  return turns.reduce<Usage>(
    (a, { run: { usage: b } }) => ({
      input_tokens: a.input_tokens + b.input_tokens,
      output_tokens: a.output_tokens + b.output_tokens,
      cached_tokens: a.cached_tokens + b.cached_tokens,
      total_tokens: a.total_tokens + b.total_tokens,
      reasoning_tokens:
        a.reasoning_tokens === null || b.reasoning_tokens === null
          ? null
          : a.reasoning_tokens + b.reasoning_tokens,
    }),
    { ...initial.usage, reasoning_tokens: 0 },
  )
}
/** 从输入框状态推导投递模式，回放优先级最高。
 * @param status 会话状态
 * @param pos 单轮回放位置
 * @returns 输入框状态与消息类型
 */
export function composerMode(status: SessionStatus, pos: number) {
  const state = pos ? 'replay' : status === 'error' ? 'idle' : status
  const mode =
    state === 'running'
      ? 'queue_steering'
      : state === 'waiting_clarification'
        ? 'clarification_reply'
        : 'follow_up'
  return { state, mode, disabled: !!pos } as const
}
/** 消费一条会话事件，分别对外层序号、消息键和运行序号去重。
 * @param state 当前会话
 * @param ev 事件信封
 * @returns 新会话投影
 */
export function reduceSessionEvent(state: SessionState, ev: SessionStreamEvent): SessionState {
  const seq = ev.session_seq ?? ev.seq
  if (seq <= state.lastSeq || (state.session_id && ev.session_id && state.session_id !== ev.session_id))
    return state
  if (ev.type === 'session.created') {
    if (state.session_id || (ev.session_id && ev.session_id !== ev.payload.session_id)) return state
    return { ...emptySession, ...ev.payload, lastSeq: seq }
  }
  if (!state.session_id) return state
  const next = { ...state, lastSeq: seq, updated_at: ev.ts }
  if (ev.type === 'session.status')
    return { ...next, status: ev.payload.status, active_run_id: ev.payload.active_run_id }
  if (ev.type === 'session.memory.updated') return { ...next, session_memory: ev.payload }
  const seen = (id: string) => state.turns.some((t) => t.messages.some((m) => m.client_msg_id === id))
  if (ev.type === 'turn.started') {
    const { user_message, turn_index, run_id, task_kind } = ev.payload
    if (
      user_message.session_id !== state.session_id ||
      seen(user_message.client_msg_id) ||
      state.turns.some((t) => t.run_id === run_id || t.turn_index === turn_index)
    )
      return next
    return {
      ...next,
      status: 'running',
      active_run_id: run_id,
      turn_count: state.turns.length + 1,
      turns: [
        ...state.turns,
        {
          user_message,
          turn_index,
          run_id,
          run: { ...initial, task_kind, run_id, goal: user_message.content },
          steering_queue: [],
          injected_messages: [],
          messages: [user_message],
        },
      ],
    }
  }
  const index = state.turns.findIndex((t) => t.run_id === ev.run_id)
  const prior = state.turns[index]
  if (!prior || (ev.turn_index !== undefined && ev.turn_index !== prior.turn_index)) return next
  const turn = { ...prior }
  const turns = state.turns.slice()
  turns[index] = turn
  next.turns = turns
  if (ev.type === 'user.message' || ev.type === 'steering.queued') {
    const m = ev.payload
    if (
      m.session_id !== state.session_id ||
      m.run_id !== turn.run_id ||
      m.turn_index !== turn.turn_index
    )
      return { ...next, turns: state.turns }
    // 同一条入站文本可以先送达再排队，但不能占用其他轮次或其他模式的消息键。
    if (!seen(m.client_msg_id)) turn.messages = [...turn.messages, m]
    else if (
      !turn.messages.some(
        (x) =>
          x.client_msg_id === m.client_msg_id &&
          x.message_id === m.message_id &&
          x.mode === 'queue_steering',
      )
    )
      return { ...next, turns: state.turns }
    if (
      ev.type === 'steering.queued' &&
      !turn.steering_queue.some((x) => x.client_msg_id === m.client_msg_id) &&
      !turn.injected_messages.some((x) => x.client_msg_id === m.client_msg_id)
    )
      turn.steering_queue = [...turn.steering_queue, m]
    return next
  }
  const innerSeq =
    ev.run_seq ??
    ('run_seq' in ev.payload && typeof ev.payload.run_seq === 'number'
      ? ev.payload.run_seq
      : ev.session_seq !== undefined && ev.seq !== seq
        ? ev.seq
        : turn.run.lastSeq + 1)
  if (innerSeq <= turn.run.lastSeq) return { ...next, turns: state.turns }
  if (ev.type === 'steering.injected') {
    const key = ev.payload.client_msg_id
    const m = turn.steering_queue.find((x) => x.client_msg_id === key)
    if (
      !m ||
      m.message_id !== ev.payload.message_id ||
      m.run_id !== ev.payload.run_id ||
      m.turn_index !== ev.payload.turn_index
    )
      return next
    const injected = { ...m, status: 'injected' as const }
    turn.steering_queue = turn.steering_queue.filter((x) => x.client_msg_id !== m.client_msg_id)
    turn.injected_messages = [...turn.injected_messages, injected]
    turn.messages = turn.messages.map((x) => (x.client_msg_id === m.client_msg_id ? injected : x))
    ev = { ...ev, payload: { ...ev.payload, content: m.content } }
  }
  if (ev.type === 'clarification.requested' || ev.type === 'clarification.resolved') {
    turn.clarification = ev.payload
    if (state.active_run_id === turn.run_id)
      next.status = ev.payload.status === 'pending' ? 'waiting_clarification' : 'running'
  }
  if (ev.type === 'run.status' && ev.payload.status === 'cancelled') turn.steering_queue = []
  turn.run = reduceEvent(turn.run, { ...ev, seq: innerSeq })
  if (ev.type === 'usage.updated') next.total_usage = sumUsage(turns)
  return next
}
/** 优先折叠原始会话事件，无历史流时兼容分轮快照。
 * @param snapshot 服务端快照
 * @returns 恢复后的会话
 */
export function restoreSession(snapshot: SessionSnapshot): SessionState {
  if (snapshot.events.length) return snapshot.events.reduce(reduceSessionEvent, emptySession)
  return {
    ...snapshot,
    lastSeq: snapshot.last_seq,
    turns: snapshot.turns.map((t) => ({
      ...t,
      run: fold(t.events),
      messages: [t.user_message, ...t.steering_queue],
      injected_messages: [],
    })),
  }
}
