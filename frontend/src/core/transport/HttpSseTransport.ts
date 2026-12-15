/** 预留 HTTP 与浏览器原生 SSE 传输，默认不启用。 */
import type { RunboxTransport } from './RunboxTransport'
import type * as S from '../../domain/session'
import type * as A from '../../domain/api'
import type { ApprovalRequest, RegistryRun, Span } from '../../domain/types'
import { eventTypes, type RunboxEvent } from '../../domain/events'
const enc = encodeURIComponent
function qs(o: object) {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(o)) if (v != null) q.set(k, String(v))
  return q.size ? '?' + q : ''
}
/** 接入具名事件和单调游标，自动重连沿用浏览器 Last-Event-ID。
 */
export class HttpSseTransport implements RunboxTransport {
  /** 查询会话摘要。
   * @param q 可选筛选项
   * @returns 会话列表
   */
  listSessions(q: S.SessionQuery = {}) {
    return this.req<S.SessionSummary[]>('/sessions' + qs(q))
  }
  /** 新建会话。
   * @param input 会话选项
   * @returns 会话标识
   */
  createSession(input: S.CreateSessionInput) {
    return this.req<{ session_id: string; run_id?: string }>('/sessions', input)
  }
  /** 获取持久化前缀。
   * @param id 会话编号
   * @returns 会话快照
   */
  getSessionSnapshot(id: string) {
    return this.req<S.SessionSnapshot>('/sessions/' + enc(id))
  }
  /** 按幂等键发送普通消息，不能调用审批端点。
   * @param id 会话编号
   * @param input 消息请求
   * @returns 接收回执
   */
  sendSessionMessage(id: string, input: S.SendMessageInput) {
    return this.req<S.SendMessageResult>('/sessions/' + enc(id) + '/messages', input)
  }
  /** 订阅会话游标，浏览器自动重连时会附带 Last-Event-ID。
   * @param args 会话编号、断点与回调
   * @returns 释放连接的函数
   */
  subscribeSession(...args: Parameters<RunboxTransport['subscribeSession']>) {
    const [id, opts, send, status] = args
    let cursor = opts.lastEventId ?? 0
    const es = new EventSource(this.base + '/api/sessions/' + enc(id) + '/events?after_seq=' + cursor)
    es.onopen = () => status('open')
    es.onerror = () => status(es.readyState === 2 ? 'closed' : 'reconnecting')
    function receive(m: MessageEvent) {
      try {
        const e: S.SessionStreamEvent = JSON.parse(m.data)
        const next = e.session_seq ?? e.seq
        if (e.event_schema !== 1 || (e.session_id && e.session_id !== id) || next <= cursor) return
        send(e)
        cursor = next
      } catch {
        es.close()
        status('closed')
      }
    }
    for (const k of eventTypes) es.addEventListener(k, receive as EventListener)
    es.onmessage = receive
    es.addEventListener('end', () => es.close())
    return () => es.close()
  }

  /** 绑定宿主接口前缀。
   * @param base 服务根地址
   */
  constructor(private base = '') {}
  private async req<T>(path: string, body?: object): Promise<T> {
    const r = await fetch(
      this.base + '/api' + path,
      body
        ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
        : undefined,
    )
    if (r.status === 204) return undefined as T
    const data = await r.json()
    if (!r.ok) {
      const e = data.error
      throw Object.assign(
        Error([e?.code ?? r.status, e?.message, e?.hint].filter(Boolean).join(' · ')),
        { status: r.status },
      )
    }
    return data
  }
  /** 查询运行摘要。
   * @param q 可选筛选条件
   * @returns 运行列表
   */
  listRuns(q: A.RunQuery = {}) {
    return this.req<A.RunSummary[]>('/runs' + qs(q))
  }
  /** 创建独立运行。
   * @param input 运行输入
   * @returns 新的运行标识
   */
  createRun(input: A.CreateRunInput) {
    return this.req<{ run_id: string }>('/runs', input)
  }
  /** 读取游标和运行快照。
   * @param id 运行标识
   * @returns 可恢复快照
   */
  getRunSnapshot(id: string) {
    return this.req<A.RunSnapshot>('/runs/' + enc(id))
  }
  /** 从上次游标后接收有序事件。
   * @param args 运行标识、游标、事件与连接回调
   * @returns 释放订阅的函数
   */
  subscribe(...args: Parameters<RunboxTransport['subscribe']>) {
    const [id, opts, event, status] = args
    let last = opts.lastEventId ?? 0
    const es = new EventSource(this.base + '/api/runs/' + enc(id) + '/events?after_seq=' + last)
    es.onopen = () => status('open')
    es.onerror = () => status(es.readyState === 2 ? 'closed' : 'reconnecting')
    function receive(m: MessageEvent) {
      try {
        const e: RunboxEvent = JSON.parse(m.data)
        if (e.run_id === id && e.event_schema === 1 && e.seq > last) {
          event(e)
          last = e.seq
        }
      } catch {
        es.close()
        status('closed')
      }
    }
    for (const k of eventTypes) es.addEventListener(k, receive as EventListener)
    es.onmessage = receive
    es.addEventListener('end', () => es.close())
    return () => es.close()
  }
  /** 冻结未执行的动作。
   * @param id 运行标识
   * @returns 完成通知
   */
  cancelRun(id: string) {
    return this.req<void>('/runs/' + enc(id) + '/cancel', {})
  }
  /** 以原始输入新建运行。
   * @param id 原运行标识
   * @returns 新运行标识
   */
  retryRun(id: string) {
    return this.req<{ run_id: string }>('/runs/' + enc(id) + '/retry', {})
  }
  /** 读取当前工作区。
   * @param id 运行标识
   * @returns 文件索引
   */
  listFiles(id: string) {
    return this.req<A.FileNode[]>('/runs/' + enc(id) + '/files')
  }
  /** 按行和证据版本查询文件。
   * @param id 运行标识
   * @param path 文件位置
   * @param range 行范围
   * @param sha256 文件摘要
   * @returns 当前分块
   */
  readFile(id: string, path: string, range?: { start_line: number; end_line: number }, sha256?: string) {
    return this.req<A.FileContent>(
      '/runs/' + enc(id) + '/files/content' + qs({ path, ...range, sha256 }),
    )
  }
  /** 读取外置结果。
   * @param id 运行标识
   * @param artifact 产物标识
   * @param offset 起点
   * @param limit 行数
   * @returns 分块数据
   */
  readArtifact(id: string, artifact: string, offset = 0, limit = 200) {
    return this.req<A.FileContent>(
      '/runs/' + enc(id) + '/artifacts/' + enc(artifact) + qs({ offset, limit }),
    )
  }
  /** 按处理状态查找申请。
   * @param q 可选筛选
   * @returns 审批列表
   */
  listApprovals(q: A.ApprovalQuery = {}) {
    return this.req<ApprovalRequest[]>('/approvals' + qs(q))
  }
  /** 刷新指定的审批。
   * @param id 申请标识
   * @returns 当前版本
   */
  getApproval(id: string) {
    return this.req<ApprovalRequest>('/approvals/' + enc(id))
  }
  /** 提交版本绑定决定，禁止盲目重试。
   * @param id 申请标识
   * @param d 版本与决定
   * @returns 审批结果
   */
  async decideApproval(id: string, d: A.ApprovalDecisionInput) {
    try {
      return await this.req<ApprovalRequest>('/approvals/' + enc(id) + '/decision', d)
    } catch (e) {
      const code = (e as { status: number }).status
      if (code !== 409 && code !== 410) throw e
      return {
        ...(await this.getApproval(id)),
        status: code === 409 ? ('superseded' as const) : ('expired' as const),
      }
    }
  }
  /** 读取实验台账。
   * @returns 可对比实验
   */
  listRegistryRuns() {
    return this.req<RegistryRun[]>('/registry/runs')
  }
  /** 查询基线与候选对照。
   * @param id 候选实验
   * @param base 基线标识
   * @returns 逐例对照
   */
  compareRegistryRuns(id: string, base: string) {
    return this.req<RegistryRun>('/registry/runs/' + enc(id) + '/compare' + qs({ baseline: base }))
  }
  /** 读取可观测区间。
   * @param id 运行标识
   * @returns 调用区间列表
   */
  getTrace(id: string) {
    return this.req<Span[]>('/runs/' + enc(id) + '/trace')
  }
}
