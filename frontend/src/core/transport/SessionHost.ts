/** 会话 Mock 宿主。持久化操作日志，派生运行和会话两级状态，避免两套台账。 */
import type { RunboxTransport } from './RunboxTransport'
import type {
  SessionQuery,
  SessionSnapshot,
  SessionSummary,
  CreateSessionInput,
  SendMessageInput,
  SendMessageResult,
} from '../../domain/session'
import type { ApprovalRequest } from '../../domain/types'
import {
  compile,
  demo,
  message,
  route,
  type Conversation,
  type Round,
  presets,
} from '../../mocks/scenarios/multiTurnSession'
import { emptySession, reduceSessionEvent, type SessionState } from '../reducer/sessionReducer'
import { terminal } from '../reducer/selectors'
const key = 'runbox.multi_sessions.v1'
function defaults() {
  const now = Date.now()
  return [
    demo('sess_evalops_01', 'complete', now),
    demo('sess_ast_debug_02', 'ast', now - 3600000),
    demo('sess_gate_blocked_03', 'blocked', now - 86400000),
  ]
}
function summary(s: SessionState): SessionSummary {
  return {
    session_id: s.session_id,
    title: s.title,
    status: s.status,
    turn_count: s.turn_count,
    total_usage: s.total_usage,
    dataset: s.dataset,
    workspace_path: s.workspace_path,
    active_run_id: s.active_run_id,
    created_at: s.created_at,
    updated_at: s.updated_at,
    source: s.source,
  }
}
/** 本地多轮调度和订阅，单轮接口在子类中复用。 */
export class SessionHost {
  offlineUntil = 0
  speed = 1
  private conversations: Conversation[] = JSON.parse(localStorage.getItem(key) ?? 'null') ?? defaults()
  private views = new Map<string, { log: ReturnType<typeof compile>; state: SessionState }>()
  /** 初始化独立持久层。 */
  constructor() {
    this.saveSessions()
  }
  private saveSessions(c?: Conversation) {
    localStorage.setItem(key, JSON.stringify(this.conversations))
    if (c) this.views.delete(c.id)
  }
  private find(id: string) {
    const c = this.conversations.find((x) => x.id === id)
    if (!c) throw Error('404 · 会话不存在')
    return c
  }
  private locate(id: string) {
    for (const c of this.conversations) {
      const round = c.rounds.find((r) => r.messages[0]?.run_id === id)
      if (round) return { c, round }
    }
  }
  private materialize(c: Conversation): { log: ReturnType<typeof compile>; state: SessionState } {
    let view = this.views.get(c.id)
    if (!view) {
      view = { log: compile(c), state: emptySession }
      this.views.set(c.id, view)
    }
    const now = Date.now()
    while (view.log[view.state.lastSeq] && view.log[view.state.lastSeq]!.at <= now)
      view.state = reduceSessionEvent(view.state, view.log[view.state.lastSeq]!.event)
    const a = view.state.turns.at(-1)?.run.approval,
      r = c.rounds.at(-1)
    if (a?.status === 'pending' && Date.parse(a.expires_at) <= now && r && !r.decision) {
      r.decision = { ...a, status: 'expired', reason: '已过期 · 需重新发起' }
      this.saveSessions(c)
      return this.materialize(c)
    }
    return view
  }
  /** 按更新时间查询会话。
   * @param q 标题、状态与数量
   * @returns 匹配的会话
   */
  async listSessions(q: SessionQuery = {}) {
    return this.conversations
      .map((c) => summary(this.materialize(c).state))
      .filter(
        (s) =>
          (!q.status || s.status === q.status) &&
          (s.title + s.session_id).toLowerCase().includes(q.search?.toLowerCase() ?? ''),
      )
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
      .slice(0, q.limit)
  }
  /** 新会话独享工作区和历史。
   * @param input 会话参数
   * @returns 会话编号与可选首轮
   */
  async createSession(input: CreateSessionInput) {
    const id = 'sess_' + crypto.randomUUID().slice(0, 8)
    const c: Conversation = {
      id,
      title: input.title?.trim() || input.content?.slice(0, 28) || '新会话',
      created: Date.now(),
      rounds: [],
    }
    this.conversations.unshift(c)
    this.saveSessions(c)
    const res = input.content
      ? await this.sendSessionMessage(id, {
          client_msg_id: input.client_msg_id ?? crypto.randomUUID(),
          content: input.content,
          mode: 'follow_up',
        })
      : undefined
    return { session_id: id, run_id: res?.run_id }
  }
  /** 从演示检查点新建会话，原记录保持不变。
   * @param mode 演示模式
   * @returns 会话编号
   */
  startPreset(mode: keyof typeof presets) {
    const id = 'sess_' + crypto.randomUUID().slice(0, 8)
    const c = demo(id, mode, Date.now())
    this.conversations.unshift(c)
    this.saveSessions(c)
    return id
  }
  /** 快照只包含当前已发生事件。
   * @param id 会话编号
   * @returns 可断点恢复的快照
   */
  async getSessionSnapshot(id: string): Promise<SessionSnapshot> {
    const { state: s, log } = this.materialize(this.find(id))
    return {
      ...summary(s),
      last_seq: s.lastSeq,
      session_memory: s.session_memory,
      turns: s.turns.map((t) => ({
        turn_index: t.turn_index,
        run_id: t.run_id,
        user_message: t.user_message,
        clarification: t.clarification,
        steering_queue: t.steering_queue,
        events: t.run.events,
      })),
      events: log.slice(0, s.lastSeq).map((x) => x.event),
    }
  }
  /** 消息幂等优先于当前状态检查，审批状态下的自然语言只会追加提示。
   * @param id 会话编号
   * @param input 消息内容
   * @returns 接收回执
   */
  async sendSessionMessage(id: string, input: SendMessageInput): Promise<SendMessageResult> {
    const c = this.find(id)
    const old = c.rounds.flatMap((r) => r.messages).find((x) => x.client_msg_id === input.client_msg_id)
    if (old) return { accepted: true, deduplicated: true, message: old, run_id: old.run_id }
    if (!input.content.trim() || !input.client_msg_id) throw Error('400 · 消息内容或幂等键为空')
    const state = this.materialize(c).state
    const active = state.active_run_id
    if (input.target_run_id && input.target_run_id !== active)
      throw Error('409 · 本轮已切换，请确认后重发')
    const expected =
      state.status === 'running'
        ? 'queue_steering'
        : state.status === 'waiting_clarification'
          ? 'clarification_reply'
          : 'follow_up'
    if (input.mode !== expected) throw Error('409 · 会话状态已改变，请确认投递方式')
    const now = Date.now()
    const m = message(c, c.rounds.length + (active ? 0 : 1), input, now)
    if (active) {
      c.rounds.at(-1)!.messages.push(m)
    } else {
      if (c.title === '新会话') c.title = input.content.trim().slice(0, 28)
      const round: Round = { start: now, type: route(input.content), messages: [m], speed: this.speed }
      c.rounds.push(round)
    }
    this.saveSessions(c)
    return { accepted: true, deduplicated: false, message: m, run_id: m.run_id }
  }
  /** 断连期间时钟继续推进，重连严格从最近送达游标补发。
   * @param args 会话、起始位置与回调
   * @returns 释放轮询的函数
   */
  subscribeSession(...args: Parameters<RunboxTransport['subscribeSession']>) {
    const [id, opts, send, status] = args
    let last = opts.lastEventId ?? 0,
      connected: boolean | undefined
    const tick = () => {
      const ok = Date.now() >= this.offlineUntil
      if (ok !== connected) {
        connected = ok
        status(ok ? 'open' : 'reconnecting')
      }
      if (!ok) return
      const { log, state } = this.materialize(this.find(id))
      while (last < state.lastSeq) {
        const item = log[last++]!
        send(item.event)
      }
    }
    tick()
    const timer = setInterval(tick, 60)
    return () => clearInterval(timer)
  }
  /** 运行路由与会话共用同一份检查点。 */
  protected sessionRun(id: string) {
    const match = this.locate(id)
    return match && this.materialize(match.c).state.turns.find((t) => t.run_id === id)?.run
  }
  /** 汇集各会话已发生的运行，供审批中心与台账读取。
   * @returns 可见的运行投影
   */
  protected sessionRuns() {
    return this.conversations.flatMap((c) => this.materialize(c).state.turns.map((t) => t.run))
  }
  /** 取消和审批写回必须与轮次在同一份本地记录。 */
  protected stopSessionRun(id: string) {
    const match = this.locate(id)
    if (!match) return false
    const s = this.sessionRun(id)!
    if (!terminal(s.status)) {
      match.round.cancel = Date.now()
      this.saveSessions(match.c)
    }
    return true
  }
  /** 首次决定生效，历史决定不可覆盖。
   * @param a 已校验的审批决定
   * @returns 是否属于多轮会话
   */
  protected recordDecision(a: ApprovalRequest) {
    const match = this.locate(a.run_id)
    if (!match) return false
    if (!match.round.decision) {
      match.round.decision = a
      this.saveSessions(match.c)
    }
    return true
  }
  /** 查找已绑定的决定以处理重试。
   * @param id 运行编号
   * @returns 已记录的决定或空值
   */
  protected priorDecision(id: string) {
    return this.locate(id)?.round.decision
  }
}
