/** 跨视图派生状态。 */
import type { RunState } from './runReducer'
import type { Usage, AuditReport, RunStatus } from '../../domain/types'
/** 判断可写生命周期。
 * @param s 生命周期
 * @returns 是否终态
 */
export const terminal = (s: RunStatus) => !['queued', 'pending_approval', 'running'].includes(s)
/** 计算缓存比例。
 * @param u 用量
 * @returns 命中比重
 */
export const cache = (u: Usage) => (u.input_tokens ? u.cached_tokens / u.input_tokens : 0)
/** 提取未消费动作。
 * @param s 运行
 * @returns 当前待审
 */
export const pending = (s: RunState) =>
  s.approval?.status === 'pending' && !terminal(s.status) ? s.approval : undefined
/** 检测证据漂移。
 * @param s 运行
 * @param r 报告
 * @returns 是否失效
 */
export const stale = (s: RunState, r: AuditReport) =>
  Object.entries(r.audited_artifacts).some(
    ([path, sha]) => s.files.find((f) => f.path === path)?.sha256 !== sha,
  )
/** 查找修复引用。
 * @param s 运行
 * @returns 失败与自修调用对
 */
export const repairs = (s: RunState) =>
  s.events.flatMap((e) =>
    (e.type === 'sandbox.exec' || e.type === 'tool.finished') && e.payload.repairs_ref
      ? [[e.payload.repairs_ref, e.payload.id] as const]
      : [],
  )
/** 按调用聚合流式增量。
 * @param s 运行
 * @returns 首事件与关联事件
 */
export function timeline(s: RunState) {
  const rows: { ev: RunState['events'][number]; parts: RunState['events'] }[] = []
  const ids = new Map<string, number>()
  for (const ev of s.events) {
    if (
      [
        'plan.updated',
        'memory.updated',
        'usage.updated',
        'span.opened',
        'span.closed',
        'run.created',
        'turn.started',
        'user.message',
        'steering.queued',
        'session.created',
        'session.status',
        'session.memory.updated',
      ].includes(ev.type) ||
      (ev.type === 'run.status' && !terminal(ev.payload.status))
    )
      continue
    const p = ev.payload
    const id = 'delegation_id' in p ? String(p.delegation_id) : 'id' in p ? String(p.id) : ''
    const row = rows[ids.get(id) ?? -1]
    if (row) row.parts.push(ev)
    else {
      if (id) ids.set(id, rows.length)
      rows.push({ ev, parts: [ev] })
    }
  }
  return rows
}
