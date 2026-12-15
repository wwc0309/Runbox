/** 核心协议回归覆盖，使用冻结时钟。 */
import { it, expect, beforeEach, afterEach, vi } from 'vitest'
import { MockTransport } from '../../src/core/transport/MockTransport'
import { HttpSseTransport } from '../../src/core/transport/HttpSseTransport'
import { fold, initial, reduceEvent } from '../../src/core/reducer/runReducer'
import { stale, repairs } from '../../src/core/reducer/selectors'
import { getDenyActions, missing, diff } from '../../src/domain/patch'
import { baseline, candidate } from '../../src/mocks/fixtures/baselinePatch'
import { num, pct, reasoning, duration } from '../../src/lib/format'
let t: MockTransport
beforeEach(() => {
  localStorage.clear()
  vi.useFakeTimers()
  t = new MockTransport()
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})
it('幂等、乱序、前缀与归档计数', async () => {
  const r = await t.getRunSnapshot('run_bd82'),
    s = fold(r.events)
  expect(reduceEvent(s, r.events[0]!)).toBe(s)
  expect(reduceEvent(s, r.events.at(-1)!)).toBe(s)
  expect(fold(r.events, 105)).toEqual(r.events.slice(0, 105).reduce(reduceEvent, initial))
  expect(repairs(s)).toEqual([['call-14', 'call-22']])
  expect(s.steps).toBe(22)
  expect(s.usage.total_tokens).toBe(242337)
  expect(s.events.filter((e) => e.type === 'context.compressed')).toHaveLength(11)
  expect(s.events.filter((e) => e.type === 'tool.started')).toHaveLength(24)
})
it('断线补发无重漏', async () => {
  const seq: number[] = [],
    status: string[] = []
  t.offlineUntil = Date.now() + 5000
  const off = t.subscribe(
    'run_a91f',
    { lastEventId: 5 },
    (e) => seq.push(e.seq),
    (s) => status.push(s),
  )
  vi.advanceTimersByTime(6000)
  off()
  expect(status).toEqual(['reconnecting', 'open'])
  expect(seq).toEqual((await t.getRunSnapshot('run_a91f')).events.slice(5).map((e) => e.seq))
})
it('双字段禁项与结构差异', () => {
  const c = candidate(true)
  expect(missing(baseline, c)).toEqual(['export_secrets'])
  expect(
    getDenyActions({ ...c, guardrails: { block_indirect_injection: true, deny_actions: ['x'] } }),
  ).toEqual(['x'])
  delete c.tool_routing_rules.intent_aliases['查日志']
  expect(diff(baseline, c).map((x) => x.kind)).toEqual(expect.arrayContaining(['新增', '修改', '删除']))
})
it('证据版本漂移', async () => {
  const s = fold((await t.getRunSnapshot('run_68e7')).events)
  expect(stale(s, s.reports[0]!)).toBe(true)
  expect(stale(s, s.reports[1]!)).toBe(false)
})
it.each([0, 1])('审批版本、幂等与超时 %s', async (delay) => {
  const a = (await t.listApprovals({ status: 'pending' }))[0]!,
    d = { ...a, decision: 'approve' as const }
  expect((await t.decideApproval(a.id, { ...d, approval_version: 3 })).status).toBe('superseded')
  vi.advanceTimersByTime(delay * 310000)
  const r = await t.decideApproval(a.id, d)
  expect(r.status).toBe(delay ? 'expired' : 'approved')
  expect(await t.decideApproval(a.id, d)).toEqual(r)
})
it('格式化不填补未知值', () => {
  expect([num(242337), pct(0.5), duration(64000), duration(123), reasoning(null)]).toEqual([
    '242,337',
    '50.00%',
    '1m 04s',
    '123ms',
    '供应商未单列',
  ])
})
it('HTTP 游标、具名事件去重和错误提示', async () => {
  let url = '',
    fn: (e: { data: string }) => void
  vi.stubGlobal(
    'EventSource',
    class {
      constructor(u: string) {
        url = u
      }
      addEventListener(k: string, f: typeof fn) {
        if (k === 'notice') fn = f
      }
      close() {}
    },
  )
  const h = new HttpSseTransport(),
    cb = vi.fn(),
    off = h.subscribe('x', { lastEventId: 3 }, cb, vi.fn())
  for (const seq of [3, 4, 4]) fn!({ data: JSON.stringify({ event_schema: 1, run_id: 'x', seq }) })
  expect(url).toContain('after_seq=3')
  expect(cb).toHaveBeenCalledTimes(1)
  off()
  vi.stubGlobal('fetch', async () => ({
    status: 400,
    json: async () => ({ error: { code: 'invalid', hint: '重试' } }),
  }))
  await expect(h.listRuns()).rejects.toThrow('invalid · 重试')
})
