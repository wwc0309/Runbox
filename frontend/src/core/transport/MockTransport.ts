/** 本地事件时钟。只保存最小场景描述，刷新后可重建相同事件和审批。 */
import { SessionHost } from './SessionHost'
import type { RunboxTransport } from './RunboxTransport'
import type {
  ApprovalDecisionInput,
  ApprovalQuery,
  CreateRunInput,
  RunQuery,
  RunSnapshot,
} from '../../domain/api'
import type { ApprovalRequest, RunStatus } from '../../domain/types'
import type { RunboxEvent } from '../../domain/events'
import { build, content, kind, type Seed } from '../../mocks/scenarios'
import { initial, reduceEvent, type RunState } from '../reducer/runReducer'
import { terminal } from '../reducer/selectors'
import { missing } from '../../domain/patch'
const key = 'runbox.sessions.v1'
function seeds() {
  const rows: [Seed['name'], string, string, number, RunStatus?][] = [
    ['s1-task1-live', 'a91f', '分析最新评测轨迹并生成失败分布', 3],
    ['s3-regression', 'e54c', '验证候选补丁 v2 的回归安全性', 42],
    ['s1-task1-live', 'bd82', '定位失败簇并交付归因报告', 840],
    ['s2-audit-revision', '68e7', '复核检索漏召回证据与修订范围', 2550],
    ['s1f-task1-first', 'd047', '检查可视化脚本与沙箱兼容性', 4900],
    ['s2x-deny-violation', 'c316', '核对候选补丁的冻结禁项', 8500],
    ['s1-task1-live', '67aa', '重建中断的沙箱执行记录', 86400, 'interrupted'],
    ['s1-task1-live', 'fc46', '复查结构化输出截断', 170000, 'model_error'],
  ]
  return rows.map(([name, id, goal, age, stop]) => ({
    name,
    id: 'run_' + id,
    start: Date.now() - age * 1000,
    speed: 1,
    stop,
    input: { task_kind: kind(name), goal, dataset: 'evalops_v1' as const, config: initial.config },
  }))
}
/** 本地模拟宿主，审批结果按版本持久化，订阅只推送游标之后的事件。
 */
export class MockTransport extends SessionHost implements RunboxTransport {
  rows: Seed[] = JSON.parse(localStorage.getItem(key) ?? 'null') ?? seeds()
  cache = new Map<string, { data: ReturnType<typeof build>; state: RunState }>()

  /** 初始化本地场景索引。
   */
  constructor() {
    super()
    this.save()
  }
  private save() {
    localStorage.setItem(key, JSON.stringify(this.rows))
  }
  private seed(id: string): Seed {
    if (id === 'run_41b2') {
      // 历史实验独立建模，不把当前待审申请误用作已批准证据。
      const pending = this.seed('run_e54c')
      const row: Seed = {
        ...pending,
        id,
        start: pending.start - 86400000,
        decisions: undefined,
        cancel: undefined,
      }
      const ev = build(row).find((x) => x.event.type === 'approval.requested')!.event
      if (ev.type === 'approval.requested')
        row.decisions = [
          {
            ...ev.payload,
            status: 'approved',
            issued_at: new Date(row.start + 6000).toISOString(),
            nonce_tail: '129c70',
          },
        ]
      return row
    }
    const row = this.rows.find((x) => x.id === id)
    if (!row) throw Error('404 · 找不到运行')
    return row
  }
  private lookup(id: string) {
    return this.sessionRun(id) ?? this.state(this.seed(id))
  }
  private state(row: Seed): RunState {
    let cached = this.cache.get(row.id)
    if (!cached) {
      cached = { data: build(row), state: initial }
      this.cache.set(row.id, cached)
    }
    const elapsed = row.cancel ?? (row.stop ? 6650 : (Date.now() - row.start) * row.speed)
    while (cached.data[cached.state.lastSeq] && cached.data[cached.state.lastSeq]!.at_ms <= elapsed)
      cached.state = reduceEvent(cached.state, cached.data[cached.state.lastSeq]!.event)
    let s = cached.state
    const a = s.approval
    if ((row.stop || row.cancel !== undefined) && !terminal(s.status)) {
      const add = (e: RunboxEvent) => {
        s = reduceEvent(s, e)
      }
      const end = {
        run_id: row.id,
        event_schema: 1,
        ts: new Date(row.start + elapsed).toISOString(),
        source: 'mock',
      } as const
      if (a?.status === 'pending')
        add({
          ...end,
          type: 'approval.resolved',
          seq: s.lastSeq + 1,
          payload: { ...a, status: 'superseded', reason: '运行取消，审批冻结' },
        })
      add({
        ...end,
        type: 'run.status',
        seq: s.lastSeq + 1,
        payload: {
          status: row.stop ?? 'cancelled',
          summary:
            row.stop === 'model_error'
              ? '模型请求失败，已停止重试。'
              : row.stop
                ? '宿主重启，执行中断。'
                : '用户取消，后续动作已冻结。',
        },
      })
    } else if (a?.status === 'pending' && Date.parse(a.expires_at) <= Date.now()) {
      row.decisions = [{ ...a, status: 'expired', reason: '已过期 · 需重新发起' }]
      this.save()
      this.cache.delete(row.id)
      return this.state(row)
    }
    return s
  }
  /** 查询运行摘要。
   * @param q 可选筛选条件
   * @returns 运行列表
   */
  async listRuns(q: RunQuery = {}) {
    return this.rows
      .map((row) => this.state(row))
      .filter((s) => (!q.kind || q.kind === s.task_kind) && (!q.status || q.status === s.status))
      .slice(0, q.limit)
  }
  /** 创建独立运行。
   * @param input 运行输入
   * @param name 场景名称
   * @param fault 故障类型
   * @returns 新的运行标识
   */
  async createRun(
    input: CreateRunInput,
    name: Seed['name'] = input.task_kind === 'attribution'
      ? 's1-task1-live'
      : input.task_kind === 'regression'
        ? 's3-regression'
        : 's2-audit-revision',
    fault?: string,
  ) {
    const id = 'run_' + crypto.randomUUID().slice(0, 8)
    this.rows.unshift({ input, name, fault, id, speed: this.speed, start: Date.now() })
    this.save()
    if (fault === '断线重建') this.offlineUntil = Date.now() + 5000
    return { run_id: id }
  }
  /** 读取游标和运行快照。
   * @param id 运行标识
   * @returns 可恢复快照
   */
  async getRunSnapshot(id: string): Promise<RunSnapshot> {
    const s = this.lookup(id)
    return {
      ...s,
      last_seq: s.lastSeq,
      pending_id: s.approval?.status === 'pending' ? s.approval.id : undefined,
    }
  }
  /** 从上次游标后接收有序事件。
   * @param args 运行标识、游标、事件与连接回调
   * @returns 释放订阅的函数
   */
  subscribe(...args: Parameters<RunboxTransport['subscribe']>) {
    const [id, opts, event, status] = args
    let last = opts.lastEventId ?? 0,
      connected: boolean | undefined
    const tick = () => {
      const ok = Date.now() >= this.offlineUntil
      if (connected !== ok) {
        connected = ok
        status(ok ? 'open' : 'reconnecting')
      }
      if (ok)
        for (const e of this.lookup(id).events.slice(last)) {
          if (e.seq > last) {
            event(e)
            last = e.seq
          }
        }
    }
    tick()
    const timer = setInterval(tick, 50)
    return () => clearInterval(timer)
  }
  /** 冻结未执行的动作。
   * @param id 运行标识
   * @returns 完成通知
   */
  async cancelRun(id: string) {
    if (this.stopSessionRun(id)) return
    const row = this.seed(id)
    if (!terminal(this.state(row).status)) {
      row.cancel = (Date.now() - row.start) * row.speed
      this.save()
    }
  }
  /** 以原始输入新建运行。
   * @param id 原运行标识
   * @returns 新运行标识
   */
  async retryRun(id: string) {
    const { task_kind, goal, dataset, config } = this.lookup(id)
    return this.createRun({ task_kind, goal, dataset, config })
  }
  /** 读取当前工作区。
   * @param id 运行标识
   * @returns 文件索引
   */
  async listFiles(id: string) {
    return this.lookup(id).files
  }
  /** 按行和证据版本查询文件。
   * @param id 运行标识
   * @param path 文件位置
   * @param range 行范围
   * @param hash 文件摘要
   * @returns 当前分块
   */
  async readFile(
    id: string,
    path: string,
    range?: { start_line: number; end_line: number },
    hash?: string,
  ) {
    const s = this.lookup(id)
    const f = hash
      ? s.events
          .flatMap((e) => (e.type === 'artifact.created' ? [e.payload] : []))
          .find((x) => x.path === path && x.sha256 === hash)
      : s.files.find((x) => x.path === path)
    if (!f) throw Error('404 · 该版本不存在')
    return content(f, range?.start_line, range?.end_line)
  }
  /** 按处理状态查找申请。
   * @param q 可选筛选
   * @returns 审批列表
   */
  async listApprovals(q: ApprovalQuery = {}) {
    const map = new Map<string, ApprovalRequest>()
    for (const row of this.rows)
      for (const e of this.state(row).events)
        if (e.type === 'approval.requested' || e.type === 'approval.resolved')
          map.set(e.payload.id, e.payload)
    for (const r of this.sessionRuns()) if (r.approval) map.set(r.approval.id, r.approval)
    return [...map.values()].filter((x) => !q.status || x.status === q.status)
  }
  /** 提交版本绑定决定，禁止盲目重试。
   * @param id 申请标识
   * @param d 版本与决定
   * @returns 审批结果
   */
  async decideApproval(id: string, d: ApprovalDecisionInput) {
    const a = (await this.listApprovals()).find((x) => x.id === id)
    if (!a) throw Error('404 · 审批不存在')

    if (
      d.approval_version !== a.approval_version ||
      d.canonical_args_sha256 !== a.canonical_args_sha256 ||
      d.idempotency_key !== a.idempotency_key
    )
      return { ...a, status: 'superseded' as const }
    const prior =
      this.priorDecision(a.run_id) ??
      this.rows.find((row) => row.id === a.run_id)?.decisions?.find((x) => x.id === id)
    if (prior) return prior
    if (a.status !== 'pending') return a
    if (d.decision === 'reject' && !d.reason?.trim()) throw Error('请填写原因')
    if (
      d.decision === 'approve' &&
      (!a.valid ||
        a.audit.verdict !== 'pass' ||
        a.audit.audited_artifacts['candidate_patch.yaml'] !== a.patch_sha256 ||
        missing(a.baseline, a.candidate).length)
    )
      throw Error('403 · 前置核验失败')
    const result: ApprovalRequest = {
      ...a,
      status: d.decision === 'approve' ? 'approved' : 'rejected',
      issued_at: new Date().toISOString(),
      nonce_tail: d.decision === 'approve' ? crypto.randomUUID().slice(-6) : undefined,
      reason: d.reason,
    }
    if (this.recordDecision(result)) return result
    const row = this.seed(a.run_id)
    row.decisions = [result]
    this.save()
    this.cache.delete(row.id)
    return result
  }
  /** 读取实验台账。
   * @returns 可对比实验
   */
  async listRegistryRuns() {
    const list = this.rows.flatMap((row) => this.state(row).gate ?? [])
    list.push(...this.sessionRuns().flatMap((r) => r.gate ?? []))
    const s = this.rows.find((x) => x.id === 'run_e54c')
    if (s) {
      const history = this.state(this.seed('run_41b2'))
      if (history.gate) list.push({ ...history.gate, registry_run_id: 'reg_41b2' })
    }
    return list
  }
  /** 查询基线与候选对照。
   * @param id 候选实验
   * @param base 基线标识
   * @returns 逐例对照
   */
  async compareRegistryRuns(id: string, base: string) {
    const g = (await this.listRegistryRuns()).find(
      (x) => x.registry_run_id === id && x.baseline_id === base,
    )
    if (!g) throw Error('404 · 未找到实验')
    return g
  }
  /** 读取可观测区间。
   * @param id 运行标识
   * @returns 调用区间列表
   */
  async getTrace(id: string) {
    return this.lookup(id).spans
  }
}
