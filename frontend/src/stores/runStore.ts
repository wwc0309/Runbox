/** 快照、增量订阅和回放共享的运行投影。 */
import { useEffect, useMemo } from 'react'
import { create } from 'zustand'
import { useQuery, QueryClient } from '@tanstack/react-query'
import { api, mock } from '../core/transport'
import { fold, reduceEvent, initial } from '../core/reducer/runReducer'
import { prefs, ui } from './uiStore'
import { replay, leave } from './replayStore'
/** 查询缓存实例。
 */
export const client = new QueryClient({
  defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, structuralSharing: false } },
})
/** 当前订阅的最新状态。
 */
export const live = create(() => ({ s: initial }))
/** 获取当前回放前缀。
 * @returns 只读投影
 */
export function useView() {
  const s = live((x) => x.s),
    pos = replay((x) => x.pos)
  return useMemo(() => (pos ? { ...fold(s.events, pos), source: 'replay' as const } : s), [pos, s])
}
/** 加载运行后按快照游标增量订阅。
 * @param runId 运行标识
 * @returns 加载状态
 */
export function useRunStream(runId: string) {
  const id = runId
  const q = useQuery({
    queryKey: ['run', id],
    queryFn: () => api.getRunSnapshot(id),
    enabled: !!id,
    gcTime: 0,
  })
  useEffect(() => {
    if (!id || !q.data) return
    const s = fold(q.data.events)
    live.setState({ s })
    ui.setState({
      selected: 0,
      tab: s.reports.length ? '审计' : '详情',
      file: '',
      right: innerWidth >= 1280,
      drawer: false,
    })
    const off = api.subscribe(
      id,
      { lastEventId: q.data.last_seq },
      (e) => {
        live.setState((x) => ({ s: reduceEvent(x.s, e) }))
        if (e.type === 'audit.started' && !replay.getState().pos)
          ui.setState({ tab: '审计', right: true })
      },
      (connection) => ui.setState({ connection }),
    )
    return () => {
      off()
      leave()
      live.setState({ s: initial })
    }
  }, [id, q.data])
  return q
}
/** 订阅运行列表。
 * @returns 列表查询
 */
export function useRuns() {
  return useQuery({ queryKey: ['runs'], queryFn: () => api.listRuns(), refetchInterval: 1000 })
}
/** 订阅审批收件箱。
 * @returns 审批查询
 */
export function useApprovals() {
  return useQuery({ queryKey: ['approvals'], queryFn: () => api.listApprovals(), refetchInterval: 1000 })
}
if (mock) {
  mock!.speed = prefs.getState().speed
  prefs.subscribe((p) => {
    mock!.speed = p.speed
  })
}
