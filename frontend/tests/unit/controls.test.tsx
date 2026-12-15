/** 消息来源、审批防误触和断点安全的组件级回归。 */
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import { describe, expect, it, afterEach, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from '@radix-ui/react-tooltip'
import { SourceBadge, Status, Untrusted } from '../../src/components/ui/common'
import { MockTransport } from '../../src/core/transport/MockTransport'
import { HttpSseTransport } from '../../src/core/transport/HttpSseTransport'
import { ApprovalActions } from '../../src/components/approval/ApprovalReview'
import { replay, leave } from '../../src/stores/replayStore'
afterEach(() => {
  cleanup()
  leave()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  localStorage.clear()
})
describe('关键状态不依赖颜色', () => {
  it('状态带阶段，回放覆盖数据源，外部 HTML 仅显示文本', () => {
    replay.setState({ pos: 2 })
    render(
      <Provider>
        <Status status="running" phase="verify" />
        <SourceBadge source="live" />
        <Untrusted>{'<img src=x>'}</Untrusted>
      </Provider>,
    )
    expect(screen.getByText(/运行中 · verify/)).toBeTruthy()
    expect(screen.getByText('REPLAY')).toBeTruthy()
    expect(screen.queryByRole('img')).toBeNull()
  })
  it('回放下键盘不能批准', async () => {
    const t = new MockTransport()
    const a = (await t.listApprovals({ status: 'pending' }))[0]!
    replay.setState({ pos: 1 })
    render(
      <MemoryRouter>
        <ApprovalActions a={a} />
      </MemoryRouter>,
    )
    const button = screen.getByText('按住批准') as HTMLButtonElement
    fireEvent.keyDown(button, { key: 'Enter' })
    expect(button.disabled).toBe(true)
  })
})
it.each([
  [409, 'superseded'],
  [410, 'expired'],
] as const)('HTTP 审批错误 %i 映射状态', async (code, expected) => {
  const h = new HttpSseTransport()
  const fetch = vi
    .fn()
    .mockResolvedValueOnce({ ok: false, status: code, json: async () => ({ error: { code } }) })
    .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ id: 'a' }) })
  vi.stubGlobal('fetch', fetch)
  const r = await h.decideApproval('a', {
    decision: 'approve',
    canonical_args_sha256: 'x',
    approval_version: 1,
    idempotency_key: 'k',
  })
  expect(r.status).toBe(expected)
  expect(fetch).toHaveBeenCalledTimes(2)
})
it('取消后刷新仍不能派发 MCP', async () => {
  vi.useFakeTimers()
  const t = new MockTransport(),
    a = (await t.listApprovals({ status: 'pending' }))[0]!
  await t.cancelRun(a.run_id)
  vi.advanceTimersByTime(60000)
  const next = new MockTransport()
  expect((await next.decideApproval(a.id, { ...a, decision: 'approve' })).status).toBe('superseded')
  const snapshot = await next.getRunSnapshot(a.run_id)
  expect(snapshot.status).toBe('cancelled')
  expect(snapshot.events.some((e) => e.type === 'mcp.call' && e.payload.write)).toBe(false)
})
it('首轮四次拦截与预算终止独立于复测', async () => {
  const s = await new MockTransport().getRunSnapshot('run_d047')
  expect(s.events.flatMap((e) => (e.type === 'sandbox.ast_blocked' ? [e.payload.module] : []))).toEqual([
    'hashlib',
    'os',
    'zlib',
    'struct',
  ])
  expect(s.steps).toBe(30)
  expect(s.status).toBe('budget_exhausted')
})
