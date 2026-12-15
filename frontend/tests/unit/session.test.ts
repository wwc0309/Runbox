/** 会话协议与本地时钟的确定性回归，所有请求使用模拟传输。 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MockTransport } from '../../src/core/transport/MockTransport'
import { HttpSseTransport } from '../../src/core/transport/HttpSseTransport'
import {
  emptySession,
  reduceSessionEvent,
  restoreSession,
  composerMode,
} from '../../src/core/reducer/sessionReducer'
import type { SessionStreamEvent, SendMessageInput, SessionStatus } from '../../src/domain/session'
import { fold } from '../../src/core/reducer/runReducer'
let host: MockTransport
beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  host = new MockTransport()
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  vi.unstubAllGlobals()
})
const msg = (
  content: string,
  mode: SendMessageInput['mode'] = 'follow_up',
  client_msg_id = content,
) => ({ content, mode, client_msg_id })
it('默认五轮均独立编号，重复与跨会话事件不影响投影', async () => {
  const snap = await host.getSessionSnapshot('sess_evalops_01')
  const s = restoreSession(snap)
  expect(s.turns).toHaveLength(5)
  expect(s.status).toBe('idle')
  expect(s.turns.map((t) => t.run.status)).toEqual(Array(5).fill('completed'))
  for (const turn of s.turns) {
    expect(turn.run.events.map((e) => e.seq)).toEqual(turn.run.events.map((_, i) => i + 1))
    expect(fold(turn.run.events)).toEqual(turn.run)
  }
  const last = snap.events.at(-1)!
  expect(reduceSessionEvent(s, last)).toBe(s)
  expect(reduceSessionEvent(s, snap.events[0]!)).toBe(s)
  expect(reduceSessionEvent(s, { ...last, session_seq: s.lastSeq + 1, session_id: 'other' })).toBe(s)
  expect(s.turns[0]!.run.usage.total_tokens).toBe(242337)
  expect(s.turns[1]!.clarification?.status).toBe('answered')
  expect(s.turns[2]!.injected_messages).toHaveLength(1)
  expect(s.turns[3]!.run.gate?.candidate).toBe(0.875)
  expect(s.turns[4]!.run.events.some((x) => x.type === 'tool.started' || x.type === 'mcp.call')).toBe(
    false,
  )
  expect(JSON.stringify(s.session_memory)).toContain('case_006')
  expect(s.total_usage.total_tokens).toBe(s.turns.reduce((n, t) => n + t.run.usage.total_tokens, 0))
  expect(s.total_usage.reasoning_tokens).toBeNull()
})
it('双游标不把重复单轮事件累计到新一轮', async () => {
  const snap = await host.getSessionSnapshot('sess_evalops_01'),
    s = restoreSession(snap)
  const e = snap.events.find((e) => e.type === 'usage.updated')!
  const next = reduceSessionEvent(s, { ...e, session_seq: s.lastSeq + 1 })
  expect(next.turns[0]!.run).toBe(s.turns[0]!.run)
  expect(next.total_usage).toEqual(s.total_usage)
})
it('新建、普通追问、刷新重投和多会话隔离', async () => {
  const { session_id: id } = await host.createSession({ title: '新会话' })
  const first = await host.sendSessionMessage(id, msg('你好'))
  vi.advanceTimersByTime(3000)
  const again = await new MockTransport().sendSessionMessage(id, msg('你好'))
  expect(again.deduplicated).toBe(true)
  expect(again.run_id).toBe(first.run_id)
  const next = await host.sendSessionMessage(id, msg('统计归因'))
  expect(next.run_id).not.toBe(first.run_id)
  expect((await host.getSessionSnapshot(id)).turns).toHaveLength(2)
  expect((await host.getSessionSnapshot('sess_evalops_01')).turn_count).toBe(5)
  await host.cancelRun(next.run_id!)
  expect((await new MockTransport().getSessionSnapshot(id)).status).toBe('idle')
})
it('澄清恢复原轮次，断线补发严格从快照之后开始', async () => {
  const id = host.startPreset('clarify'),
    snap = await host.getSessionSnapshot(id)
  expect(snap.status).toBe('waiting_clarification')
  const more: SessionStreamEvent[] = [],
    statuses: string[] = []
  host.offlineUntil = Date.now() + 2000
  const off = host.subscribeSession(
    id,
    { lastEventId: snap.last_seq },
    (e) => more.push(e),
    (s) => statuses.push(s),
  )
  const reply = await host.sendSessionMessage(id, msg('维持 0.85', 'clarification_reply'))
  expect(reply.run_id).toBe(snap.active_run_id)
  vi.advanceTimersByTime(1000)
  expect(more).toHaveLength(0)
  vi.advanceTimersByTime(3000)
  off()
  expect(statuses).toEqual(['reconnecting', 'open'])
  expect(more[0]?.seq).toBe(snap.last_seq + 1)
  const state = more.reduce(reduceSessionEvent, restoreSession(snap))
  expect(state).toEqual(restoreSession(await new MockTransport().getSessionSnapshot(id)))
  expect(state.turn_count).toBe(2)
  expect(state.status).toBe('idle')
  expect(state.turns[1]!.clarification?.answer).toBe('维持 0.85')
})
it('工具期间按顺序排队，仅在工具组结束后注入一次', async () => {
  const id = host.startPreset('steer')
  const req = msg('保留冻结禁项', 'queue_steering')
  await host.sendSessionMessage(id, req)
  await host.sendSessionMessage(id, msg('检查阈值', 'queue_steering'))
  expect((await host.sendSessionMessage(id, req)).deduplicated).toBe(true)
  const before = await host.getSessionSnapshot(id)
  expect(before.turns.at(-1)!.steering_queue).toHaveLength(2)
  const queued = before.events.findLast((x) => x.type === 'steering.queued')!
  const state = restoreSession(before)
  expect(
    reduceSessionEvent(state, { ...queued, session_seq: state.lastSeq + 1 }).turns.at(-1)!
      .steering_queue,
  ).toHaveLength(2)
  vi.advanceTimersByTime(20000)
  const after = await new MockTransport().getSessionSnapshot(id)
  const events = after.events.filter((x) => x.turn_index === 3)
  const at = events.findIndex((x) => x.type === 'steering.injected')
  const end = events.findIndex((x) => x.type === 'tool.finished' && x.payload.id === 'patch-v1')
  expect(events.findIndex((x) => x.type === 'steering.queued')).toBeLessThan(end)
  expect(at).toBeGreaterThan(end)
  expect(events.slice(at).some((x) => x.type === 'model.started')).toBe(true)
  expect(
    restoreSession(after)
      .turns.at(-1)!
      .injected_messages.map((x) => x.content),
  ).toEqual(['保留冻结禁项', '检查阈值'])
  expect(after.turns.at(-1)!.steering_queue).toHaveLength(0)
})
it('口头同意只产生通知，正式审批和幂等决定联动台账', async () => {
  const id = host.startPreset('approve')
  await host.sendSessionMessage(id, msg('同意执行'))
  const before = await new MockTransport().getSessionSnapshot(id)
  expect(before.status).toBe('pending_approval')
  const run = restoreSession(before).turns.at(-1)!.run
  expect(run.events.some((x) => x.type === 'mcp.call' && x.payload.write)).toBe(false)
  const a = run.approval!,
    d = { ...a, decision: 'approve' as const }
  expect((await host.listApprovals()).some((x) => x.id === a.id)).toBe(true)
  const res = await host.decideApproval(a.id, d)
  expect(res.status).toBe('approved')
  expect(await host.decideApproval(a.id, d)).toEqual(res)
  vi.advanceTimersByTime(8000)
  const after = await host.getSessionSnapshot(id)
  expect(after.status).toBe('idle')
  expect(
    after.turns.at(-1)!.events.filter((x) => x.type === 'mcp.call' && x.payload.write),
  ).toHaveLength(1)
  expect((await host.listRegistryRuns()).filter((x) => x.run_id === a.run_id)).toHaveLength(1)
})
it('未获批的会话取消后重启冻结审批', async () => {
  const id = host.startPreset('approve')
  const snap = await host.getSessionSnapshot(id)
  await host.cancelRun(snap.active_run_id!)
  const after = restoreSession(await new MockTransport().getSessionSnapshot(id))
  expect(after.status).toBe('idle')
  expect(after.turns.at(-1)!.run.approval!.status).toBe('superseded')
})
it.each([
  ['idle', 'follow_up'],
  ['running', 'queue_steering'],
  ['waiting_clarification', 'clarification_reply'],
  ['pending_approval', 'follow_up'],
  ['error', 'follow_up'],
])('输入框状态 %s', (status, mode) => {
  expect(composerMode(status as SessionStatus, 0).mode).toBe(mode)
  expect(composerMode(status as SessionStatus, 1)).toMatchObject({ state: 'replay', disabled: true })
})
it('会话 REST、具名 SSE、双游标过滤与关闭', async () => {
  const fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }))
  vi.stubGlobal('fetch', fetch)
  const h = new HttpSseTransport('/v1'),
    input = msg('继续')
  await h.listSessions()
  await h.createSession({})
  await h.getSessionSnapshot('s')
  await h.sendSessionMessage('s', input)
  expect(fetch.mock.calls.map((args) => (args as unknown[])[0])).toEqual([
    '/v1/api/sessions',
    '/v1/api/sessions',
    '/v1/api/sessions/s',
    '/v1/api/sessions/s/messages',
  ])
  expect(fetch).toHaveBeenLastCalledWith(
    '/v1/api/sessions/s/messages',
    expect.objectContaining({ method: 'POST', body: JSON.stringify(input) }),
  )
  let url = ''
  const listeners = new Map<string, (m: { data: string }) => void>(),
    close = vi.fn(),
    received = vi.fn()
  vi.stubGlobal(
    'EventSource',
    class {
      constructor(u: string) {
        url = u
      }
      addEventListener(k: string, fn: (m: { data: string }) => void) {
        listeners.set(k, fn)
      }
      close = close
    },
  )
  const off = h.subscribeSession('s', { lastEventId: 22 }, received, vi.fn())
  expect(url).toBe('/v1/api/sessions/s/events?after_seq=22')
  for (const session_seq of [21, 22, 23, 23, 24])
    listeners.get('turn.started')!({
      data: JSON.stringify({
        event_schema: 1,
        seq: 1,
        session_seq,
        session_id: session_seq === 24 ? 'wrong' : 's',
      }),
    })
  expect(received).toHaveBeenCalledTimes(1)
  expect(listeners.has('steering.injected')).toBe(true)
  listeners.get('end')!({ data: '' })
  expect(close).toHaveBeenCalled()
  off()
  expect(emptySession.turns).toHaveLength(0)
})
it('入队和消费必须匹配当前轮的原始消息身份', async () => {
  const id = host.startPreset('steer')
  await host.sendSessionMessage(id, msg('检查冻结禁项', 'queue_steering'))
  const s = restoreSession(await host.getSessionSnapshot(id)),
    m = s.turns.at(-1)!.steering_queue[0]!
  const base = {
    event_schema: 1 as const,
    seq: s.lastSeq + 1,
    ts: m.ts,
    source: 'mock' as const,
    run_id: m.run_id,
    session_id: id,
    turn_index: 3,
  }
  const wrong = reduceSessionEvent(s, {
    ...base,
    type: 'steering.injected',
    payload: { ...m, message_id: '不匹配' },
  })
  expect(wrong.turns.at(-1)!.steering_queue).toEqual([m])
  const duplicate = reduceSessionEvent(s, {
    ...base,
    type: 'steering.queued',
    payload: { ...m, client_msg_id: s.turns[0]!.user_message.client_msg_id },
  })
  expect(duplicate.turns.at(-1)!.steering_queue).toEqual([m])
})
