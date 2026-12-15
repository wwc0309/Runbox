/** 聚焦轮次适配已有运行投影。订阅跟随路由，回放只改变选中的单轮。 */
import { useEffect } from 'react'
import { create } from 'zustand'
import { useQuery } from '@tanstack/react-query'
import { api } from '../core/transport'
import { emptySession, restoreSession, reduceSessionEvent } from '../core/reducer/sessionReducer'
import { initial } from '../core/reducer/runReducer'
import { live, useView, client } from './runStore'
import { replay, leave } from './replayStore'
import { ui } from './uiStore'
/** 当前打开的会话、焦点和独立输入草稿。 */
export const workspace = create(() => ({
  session: emptySession,
  focusedTurnId: '',
  draft: '',
  expandedTurns: {} as Record<string, boolean>,
}))
/** 获取可搜索的最新会话列表。
 * @returns 会话列表查询
 */
export function useSessions() {
  return useQuery({
    queryKey: ['sessions'],
    queryFn: () => api.listSessions(),
    refetchInterval: 2000,
    staleTime: 0,
    gcTime: 0,
  })
}
/** 更换焦点时清空上一轮检查器选区，防止展示错误文件。
 * @param id 目标轮标识
 * @param expanded 是否展开轨迹
 * @returns 无返回值
 */
export function focusTurn(id: string, expanded?: boolean) {
  const { session, focusedTurnId } = workspace.getState()
  const turn = session.turns.find((t) => t.run_id === id)
  if (!turn) return
  if (focusedTurnId !== id) {
    leave()
    ui.setState({
      tab: turn.run.reports.length && turn.run.task_kind === 'audit_revision' ? '审计' : '详情',
      file: '',
      selected: 0,
      sha: '',
      line: 0,
      end: 0,
    })
    live.setState({ s: turn.run })
  }
  workspace.setState({ focusedTurnId: id })
  if (expanded !== undefined) toggleTurn(id, expanded)
}
/** 按运行独立维护展开状态，切换检查器焦点时保留其他轮的阅读位置。
 * @param runId 运行编号
 * @param open 指定目标状态，省略时切换
 * @returns 无返回值
 */
export function toggleTurn(runId: string, open?: boolean) {
  workspace.setState(({ expandedTurns }) => ({
    expandedTurns: { ...expandedTurns, [runId]: open ?? !expandedTurns[runId] },
  }))
}
/** 创建隔离会话。
 * @returns 新会话地址
 */
export async function newSession() {
  const { session_id } = await api.createSession({})
  void client.invalidateQueries({ queryKey: ['sessions'] })
  return '/sessions/' + encodeURIComponent(session_id)
}
/** 订阅当前会话，先重建快照再从严格后一条补发。
 * @param sessionId 会话编号
 * @param preferred 从详情页返回的焦点
 * @returns 快照查询
 */
export function useSessionWorkspace(sessionId: string, preferred = '') {
  const q = useQuery({
    queryKey: ['session', sessionId],
    enabled: !!sessionId,
    queryFn: () => api.getSessionSnapshot(sessionId),
    gcTime: 0,
  })
  useEffect(() => {
    if (!sessionId || !q.data) return
    const session = restoreSession(q.data)
    workspace.setState({ session, focusedTurnId: '', draft: '', expandedTurns: {} })
    ui.setState({
      drawer: false,
      right: innerWidth >= 1280,
      left: true,
      selected: 0,
      tab: '详情',
      file: '',
    })
    const id = session.turns.find((t) => t.run_id === preferred)?.run_id ?? session.turns.at(-1)?.run_id
    if (id) focusTurn(id, session.status === 'running')
    const off = api.subscribeSession(
      sessionId,
      { lastEventId: q.data.last_seq },
      (ev) => {
        const { session: before, focusedTurnId } = workspace.getState()
        const after = reduceSessionEvent(before, ev)
        if (after === before) return
        workspace.setState({ session: after })
        if (ev.type === 'turn.started' && !replay.getState().pos) focusTurn(ev.run_id, true)
        else if (ev.run_id === focusedTurnId) {
          const turn = after.turns.find((t) => t.run_id === focusedTurnId)
          if (turn) live.setState({ s: turn.run })
          if (!replay.getState().pos) {
            if (ev.type === 'audit.started') ui.setState({ tab: '审计', right: true })
            if (ev.type === 'approval.requested' || ev.type === 'clarification.requested')
              toggleTurn(ev.run_id, false)
          }
        }
        if (ev.type === 'session.status') {
          void client.invalidateQueries({ queryKey: ['sessions'] })
          void client.invalidateQueries({ queryKey: ['approvals'] })
        }
      },
      (connection) => ui.setState({ connection }),
    )
    return () => {
      off()
      leave()
      workspace.setState({ session: emptySession, focusedTurnId: '', draft: '', expandedTurns: {} })
      live.setState({ s: initial })
      ui.setState({ connection: 'open' })
    }
  }, [q.data, sessionId, preferred])
  return q
}
/** 复用原运行回放前缀，详情、文件和 Trace 使用同一投影。
 * @returns 聚焦轮的可见状态
 */
export function useFocusedTurnView() {
  return useView()
}
