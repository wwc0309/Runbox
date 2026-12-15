/** 业务层唯一传输边界。 */
import type {
  RunQuery,
  RunSummary,
  RunSnapshot,
  CreateRunInput,
  ApprovalQuery,
  ApprovalDecisionInput,
  ApprovalDecisionResult,
  FileNode,
  FileContent,
  GateComparison,
  ConnectionStatus,
} from '../../domain/api'
import type { ApprovalRequest, RegistryRun, Span } from '../../domain/types'
import type { RunboxEvent } from '../../domain/events'
/** 事件游标在单个运行内有效，取消订阅释放全部资源。
 */
import type * as S from '../../domain/session'
/** 会话与单轮运行共享一套传输实例。 */
export interface RunboxTransport {
  listSessions(q?: S.SessionQuery): Promise<S.SessionSummary[]>
  createSession(input: S.CreateSessionInput): Promise<{ session_id: string; run_id?: string }>
  getSessionSnapshot(sessionId: string): Promise<S.SessionSnapshot>
  sendSessionMessage(sessionId: string, input: S.SendMessageInput): Promise<S.SendMessageResult>
  subscribeSession(
    sessionId: string,
    opts: { lastEventId?: number },
    onEvent: (e: S.SessionStreamEvent) => void,
    onStatus: (s: ConnectionStatus) => void,
  ): () => void
  listRuns(q?: RunQuery): Promise<RunSummary[]>
  createRun(input: CreateRunInput): Promise<{ run_id: string }>
  getRunSnapshot(runId: string): Promise<RunSnapshot>
  subscribe(
    runId: string,
    opts: { lastEventId?: number },
    onEvent: (e: RunboxEvent) => void,
    onStatus: (s: ConnectionStatus) => void,
  ): () => void
  cancelRun(runId: string): Promise<void>
  retryRun(runId: string): Promise<{ run_id: string }>
  listFiles(runId: string): Promise<FileNode[]>
  readFile(
    runId: string,
    path: string,
    range?: { start_line: number; end_line: number },
  ): Promise<FileContent>
  listApprovals(q?: ApprovalQuery): Promise<ApprovalRequest[]>
  decideApproval(id: string, d: ApprovalDecisionInput): Promise<ApprovalDecisionResult>
  listRegistryRuns(): Promise<RegistryRun[]>
  compareRegistryRuns(candidateId: string, baselineId: string): Promise<GateComparison>
  getTrace(runId: string): Promise<Span[]>
}
