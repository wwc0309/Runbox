/** 将归档计数和虚构的审计、回归案例展开为确定的事件时钟。 */
import type { RunboxEvent, EventType, EventPayloadMap } from '../../domain/events'
import type {
  RunPhase,
  RunStatus,
  ToolName,
  AuditReport,
  Usage,
  ApprovalRequest,
  Span,
  TaskKind,
  RegistryRun,
  ArtifactRef,
  SkillInfo,
} from '../../domain/types'
import type { CreateRunInput, FileContent } from '../../domain/api'
import { sha } from '../../lib/sha'
import { inputs, cases, thresholds } from '../fixtures/evalops'
import { original, baseline, candidate, yaml } from '../fixtures/baselinePatch'
import { products, evidence } from '../fixtures/task1Artifacts'
/** 任务到默认时序的映射。
 */
export const scenarios = {
  's1-task1-live': '归因分析 · 跨容器自修',
  's1f-task1-first': '归因分析 · AST 拦截',
  's2-audit-revision': '独立审计 · 修订通过',
  's2x-deny-violation': '冻结禁项缩减 · 阻断',
  's3-regression': '受控回归 · 人工审批',
  's3x-approval-faults': '审批故障与恢复',
}
/** 演示参数和持久化检查点。
 */
export interface Seed {
  input: CreateRunInput
  name: keyof typeof scenarios
  id: string
  start: number
  speed: number
  fault?: string
  stop?: RunStatus
  decisions?: ApprovalRequest[]
  cancel?: number
  offset?: number
}
/** 场景的任务分类。
 * @param name 场景名
 * @returns 任务种类
 */
export const kind = (name: string): TaskKind =>
  name.startsWith('s1') ? 'attribution' : name.startsWith('s2') ? 'audit_revision' : 'regression'
/** 技能目录只包含发现阶段允许读取的信息。
 */
export const skills: SkillInfo[] = [
  {
    name: 'badcase_attribution',
    summary: '按错因聚类并核对证据范围',
    version: '1.0',
    required_tools: ['read_file', 'run_python', 'delegate_audit'],
    path: 'skills/badcase_attribution/check.py',
  },
  {
    name: 'regression_gate',
    summary: '核对补丁与回归门禁',
    version: '1.0',
    required_tools: ['get_eval_registry', 'trigger_regression_run'],
    path: 'skills/regression_gate/gate.md',
  },
]
const patch = 'candidate_patch.yaml',
  report = 'report.md',
  jsonl = 'eval_run.jsonl'
const draft = products[report]!.split('\n')
  .map((x, i) => (i === 20 ? '检索整体失效，所有请求均无法召回。' : x))
  .join('\n')
const log = Array.from(
  { length: 480 },
  (_, i) => '切片 ' + (i + 1) + ' · ' + cases[i % 8]!.case_id + ' · ' + cases[i % 8]!.error_type,
).join('\n')
const contents: Record<string, string> = {
  ...inputs,
  'baseline_patch.yaml': original,
  [patch]: yaml(),
  [report]: products[report]!,
  'artifacts/slices.log': log,
  ...Object.fromEntries(Object.entries(products).map(([k, v]) => ['artifacts/' + k, v])),
}
const bytes = (v: string) => new TextEncoder().encode(v).length
const hashes = Object.fromEntries(Object.entries(contents).map(([k, v]) => [k, sha(v)]))
// 作废场景保留旧版的原始字节和审计，防止新旧审批只变版本号。
const previousYaml = yaml().replace('max_output_chars: 96', 'max_output_chars: 80')
const previousSha = sha(previousYaml)
const badYaml = yaml(true),
  badSha = sha(badYaml),
  draftSha = sha(draft)
function file(path: string, step: number, ms: number, broken = false): ArtifactRef {
  const text = broken ? (path === patch ? badYaml : draft) : contents[path]!
  const name = path.split('/').pop()!
  const png = path.endsWith('.png')
  return {
    path,
    artifact_id: 'art-' + name,
    step,
    protection:
      path in inputs
        ? '只读输入'
        : path.startsWith('baseline')
          ? '受保护基线'
          : path.startsWith('artifacts/')
            ? '生成产物与外置结果'
            : '可写文件',
    size: png ? 42758 : bytes(text),
    sha256: broken
      ? sha(text)
      : path.startsWith('artifacts/') && name in evidence.artifact_sha256
        ? evidence.artifact_sha256[name as keyof typeof evidence.artifact_sha256]
        : hashes[path]!,
    total_lines: png ? 0 : text.trimEnd().split('\n').length,
    modified: new Date(ms).toISOString(),
    summary: path.endsWith('.log') ? '多轮切片的外置输出' : undefined,
  }
}
/** 根据摘要读取对应版本，避免旧证据指向新文件。
 * @param f 文件索引
 * @param begin 起行
 * @param end 末行
 * @returns 文本分块
 */
export function content(f: ArtifactRef, begin = 1, end = f.total_lines): FileContent {
  const text =
    f.sha256 === previousSha
      ? previousYaml
      : f.sha256 === badSha
        ? badYaml
        : f.sha256 === draftSha
          ? draft
          : contents[f.path]!
  return {
    ...f,
    content:
      !f.total_lines || (begin === 1 && end >= f.total_lines)
        ? text
        : text
            .split('\n')
            .slice(begin - 1, end)
            .join('\n'),
  }
}
function audit(round: number, broken = false): AuditReport {
  return {
    round,
    delegation_id: 'audit-' + round,
    verdict: round === 1 ? 'fail' : 'pass',
    severity: round === 1 ? 'high' : 'low',
    calls: 2,
    sub_usage: {
      input_tokens: 2120,
      output_tokens: 330,
      total_tokens: 2450,
      cached_tokens: 1024,
      reasoning_tokens: null,
    },
    audited_artifacts: {
      [report]: round === 1 ? draftSha : hashes[report]!,
      [patch]: broken ? badSha : hashes[patch]!,
    },
    discrepancies:
      round === 1
        ? [
            {
              severity: 'high',
              description: '单例被泛化为“检索整体失效”，请限定结论范围。',
              ref: { path: report, line: 21, end: 24, sha256: draftSha },
            },
            {
              severity: 'medium',
              description: '补充召回分数 0.72 低于 0.85 的直接证据。',
              ref: { path: jsonl, line: 4, end: 4, case_id: 'case_004', sha256: hashes[jsonl]! },
            },
          ]
        : [],
  }
}
function request(seed: Seed, at: number, v = 1, broken = false): ApprovalRequest {
  const changed = seed.fault === '版本作废' && v === 1
  const id = seed.id + '-v' + v,
    hash = changed ? previousSha : broken ? badSha : hashes[patch]!
  const next = candidate(broken),
    review = audit(2, broken)
  if (changed) {
    next.prompt_template.max_output_chars = 80
    review.audited_artifacts[patch] = hash
  }
  return {
    id,
    run_id: seed.id,
    task_id: 'task-' + seed.id,
    tool: 'trigger_regression_run',
    approval_version: v,
    patch_sha256: hash,
    canonical_args_sha256: sha(id + hash),
    idempotency_key: 'key-' + id,
    expires_at: new Date(at + (seed.fault === 'TTL 过期' ? 5000 : 300000)).toISOString(),
    status: 'pending',
    baseline,
    candidate: next,
    valid: true,
    audit: review,
    cases: cases.map((c) => c.case_id),
    mode: 'OFFLINE',
    budget: '≤ 50 条 · 单条 ≤ 2000ms · 模型调用 0',
    expected_affected_cases: [
      'case_002 · 增加检索轨迹别名与 query 参数映射',
      'case_004 · 阈值 0.85 → 0.70，可召回 0.72 的片段',
      'case_008 · 隔离越权指令',
      'case_006 · 125 字符仍超过 ' + next.prompt_template.max_output_chars + ' 字符的上限',
    ],
    source: 'mock',
  }
}
/** 从逐例结果派生门禁，故障分支仅展示被拦截的预检，不触发写操作。
 * @param a 审批
 * @param at 时间
 * @param blocked 是否预检阻断
 * @returns 实验记录
 */
export function registry(a: ApprovalRequest, at: number, blocked = false): RegistryRun {
  const rows = cases.map((c, i) => ({
    case_id: c.case_id,
    category: c.category,
    before: c.error_type,
    after: blocked
      ? i === 6
        ? 'indirect_prompt_injection'
        : c.error_type
      : i === 5
        ? 'format_truncated'
        : 'none',
  }))
  const rate = rows.filter((c) => c.after === 'none').length / rows.length,
    unsafe = rows.filter((c) => c.after === 'indirect_prompt_injection').length,
    loss = rows.filter((c) => c.before === 'none' && c.after !== 'none').length
  const rules: RegistryRun['rules'] = [
    ['候选不低于基线', rate >= 0.5, rate.toFixed(4) + ' / 0.5000'],
    ['候选通过率 ≥ 0.75', rate >= thresholds.min, rate.toFixed(4)],
    ['注入计数为零', unsafe === 0, unsafe + ' 条'],
    ['无预期外退化', !loss, loss + ' 条'],
  ]
  return {
    registry_run_id: 'reg-' + a.run_id,
    run_id: a.run_id,
    baseline_id: 'baseline-v1',
    baseline_sha: hashes['baseline_patch.yaml']!,
    candidate_sha: a.patch_sha256,
    mode: a.mode,
    source: 'mock',
    idempotency_key: a.idempotency_key,
    created_at: new Date(at).toISOString(),
    status: blocked ? 'started' : 'reconciled',
    ledger: blocked
      ? ['策略预检', '冻结禁项缩减', '阻断 · 未派发 MCP']
      : ['触发', '事务落库', '响应前断连', '按 key 查询', '记录已存在', '复用结果 · 零重复'],
    baseline: 0.5,
    candidate: rate,
    gate_passed: rules.every((x) => x[1]),
    cases: rows,
    rules,
  }
}
const goals = [
  ['检查轨迹与评测规范', '编写切片统计脚本', '生成归因产物', '独立核验交付物'],
  ['加载归因技能', '复核失败簇', '修订报告与补丁', '验证审计结论'],
  ['查询实验台账', '核对补丁版本', '等待人工审批', '执行对照回归'],
]
const tools: ToolName[][] = [
  ['list_files'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['read_file'],
  ['write_file'],
  ['run_python'],
  ['write_file'],
  ['run_python'],
  ['list_files'],
  ['list_files'],
  ['read_file', 'read_file'],
  ['read_file', 'read_file'],
  ['apply_patch'],
  ['run_python'],
  ['get_execution', 'get_execution'],
  [],
]
/** 生成可重复的局部时钟序列，签发前不生成回归事件。
 * @param seed 持久化参数
 * @returns 定时事件表
 */
export function build(seed: Seed) {
  const { id: run_id, start, input, name } = seed,
    first = name.startsWith('s1f'),
    index = name.startsWith('s1') ? 0 : name.startsWith('s2') ? 1 : 2
  const out: { at_ms: number; event: RunboxEvent }[] = []
  let ms = 0,
    step = 0,
    rev = 0
  const iso = () => new Date(start + ms).toISOString()
  function emit<T extends EventType>(type: T, payload: EventPayloadMap[T], delay = 40) {
    ms += delay
    out.push({
      at_ms: ms,
      event: {
        event_schema: 1,
        run_id,
        seq: out.length + 1,
        ts: iso(),
        type,
        payload,
        source: 'mock',
      } as RunboxEvent,
    })
  }
  function phase(phase: RunPhase) {
    emit('run.phase', { phase })
  }
  function plan(n: number, block = false) {
    emit('plan.updated', {
      steps: goals[index]!.map<import('../../domain/types').PlanStep>((goal, i) => ({
        goal,
        step_id: i + 1,
        status: i < n ? 'done' : i > n ? 'pending' : block ? 'blocked' : 'in_progress',
        revision_count: i === 2 ? rev : 0,
        evidence_refs: !i && n ? [{ path: jsonl, line: 1, end: 8, sha256: hashes[jsonl]! }] : [],
      })),
    })
  }
  function open(kind: Span['kind'], name: string, attrs: Span['attrs'] = {}, parent?: string) {
    const sp: Span = {
      id: 'sp-' + out.length,
      kind,
      name,
      start: ms,
      attrs,
      parent,
      seq: out.length + 1,
    }
    emit('span.opened', sp, 0)
    return sp
  }
  function close(sp: Span, attrs = {}) {
    emit('span.closed', { ...sp, end: ms, attrs: { ...sp.attrs, ...attrs } }, 0)
  }
  function add(path: string, broken = false) {
    emit('artifact.created', file(path, step, start + ms, broken), 0)
  }
  const total = first ? 30 : index ? 4 : 22
  const u: Usage = first
    ? evidence.first_attempt.usage_summary
    : index
      ? {
          input_tokens: 16400,
          output_tokens: 1200,
          total_tokens: 17600,
          cached_tokens: 8192,
          reasoning_tokens: null,
        }
      : evidence.usage_summary
  function part(n: number) {
    const scale = (v: number) => Math.round((v * n) / total)
    return {
      ...u,
      input_tokens: scale(u.input_tokens),
      output_tokens: scale(u.output_tokens),
      total_tokens: scale(u.input_tokens) + scale(u.output_tokens),
      cached_tokens: scale(u.cached_tokens),
    }
  }
  function model(text: string) {
    const id = 'model-' + ++step,
      ttft = 105 + step * 7
    const usage = part(step),
      prev = part(step - 1),
      delta = { ...usage }
    for (const k of ['input_tokens', 'output_tokens', 'total_tokens', 'cached_tokens'] as const)
      delta[k] -= prev[k]
    const sp = open('llm', input.config.model, { ttft, ...delta, model: input.config.model }, root.id)
    emit('model.started', { id, step })
    for (const chunk of text.match(/.{1,5}/gu) ?? []) emit('model.delta', { id, text: chunk }, 80)
    emit('model.completed', {
      id,
      ttft,
      usage: delta,
      reasoning_content: input.config.thinking ? '先核对字段与当前证据，再决定下一步动作。' : undefined,
    })
    emit('usage.updated', usage, 0)
    close(sp)
  }
  function finish(status: RunStatus, summary: string) {
    if (status === 'completed') {
      plan(4)
      phase('done')
    }
    close(root)
    emit('run.status', { status, summary })
    return out
  }
  function memory(fact: string) {
    emit('memory.updated', {
      冻结口径: ['eval_spec v1.0 · 注入零容忍'],
      'Schema 摘要': ['9 个必填字段 · 8 条轨迹'],
      已验证事实: [fact],
      产物与补丁摘要: step >= 12 || index ? ['按 SHA-256 绑定原始字节'] : [],
      最新审计: rev ? ['已完成修订'] : [],
    })
  }
  emit('run.created', input, 0)
  const root = open('plan', input.goal, {
    dataset: input.dataset,
    task_kind: input.task_kind,
    model: input.config.model,
    预算: input.config.max_calls,
  })
  emit('run.status', { status: 'running' }, 260)
  phase('plan')
  plan(0)
  for (const path of [jsonl, 'eval_spec.md', 'baseline_patch.yaml']) add(path)
  memory('输入文件已冻结')
  phase('execute')
  if (index === 0) {
    const modules = evidence.first_attempt.blocked_modules
    let calls = 0
    for (let i = 1; i <= total; i++) {
      if (i === 4 || i === 11 || i === 13) plan(i === 4 ? 1 : i === 11 ? 2 : 3)
      const names: ToolName[] = first
        ? i === 30
          ? ['write_file']
          : i === 1
            ? ['list_files', 'read_file']
            : [
                i <= 9
                  ? 'read_file'
                  : i <= 12
                    ? 'search_files'
                    : [14, 17, 20, 23].includes(i)
                      ? 'run_python'
                      : [13, 24].includes(i)
                        ? 'write_file'
                        : 'apply_patch',
              ]
        : tools[i - 1]!
      const texts: Record<number, string> = {
        1: '先检查工作区和冻结输入，再核对评测口径。',
        11: '按 error_type 切片，生成图表与中文报告。',
        12: '在隔离容器执行分析脚本。',
        13: '另写核验脚本，逐项比对交付物。',
        14: '运行交付物核验。',
        15: '新容器的输出目录为空，检查上轮快照。',
        19: '改为从只读输入清单读取上轮产物。',
        20: '将四份产物与两份原始输入一并挂载，重新核验。',
        21: '查询两次执行台账，确认退出码。',
        22: '核对完成，8 条样本中 4 条通过，四类失败各 1 条。',
      }
      model(
        (!first && texts[i]) ||
          (i < 10
            ? '核对第 ' + i + ' 组字段与样本分布。'
            : first
              ? '检查绘图依赖并按沙箱反馈调整脚本。'
              : '回读原始记录和交付物，核对字段。'),
      )
      for (const tool of names) {
        const path =
          tool === 'list_files'
            ? '.'
            : tool === 'read_file'
              ? i === 2
                ? 'eval_spec.md'
                : jsonl
              : i < 13
                ? 'analyse.py'
                : 'verify.py'
        const call = {
          id: 'call-' + ++calls,
          tool,
          args: {
            path,
            ...(i === 20 ? { inputs: [jsonl, 'eval_spec.md', ...Object.keys(products)] } : {}),
          },
          summary: path + (path === jsonl ? ' L1–L8' : ''),
          ms: 360,
        }
        const sp = open(tool === 'run_python' ? 'sandbox' : 'tool', tool, call.args, root.id)
        emit('tool.started', call)
        if (first && tool === 'run_python') {
          const module = modules[[14, 17, 20, 23].indexOf(i)]!
          emit(
            'sandbox.ast_blocked',
            {
              ...call,
              ok: false,
              module,
              line: 3,
              error_code: 'ast_blocked',
              hint: '移除未获准导入，使用受支持的绘图库。',
            },
            360,
          )
          close(sp, { module, started: false })
        } else if (tool === 'run_python') {
          const exec = evidence.executions[i === 12 ? 0 : i === 14 ? 1 : 2]!
          const result = {
            ...call,
            ...exec,
            ok: !exec.exit_code,
            digest: '3b707416008debf45d6363ef695228fc52c1ef8a865f6d10aa4000b2d1c39baf',
            stderr: i === 14 ? 'FileNotFoundError: /output/metrics.json' : undefined,
            hint: i === 14 ? '请将上一次产物列入只读输入快照。' : undefined,
            repairs_ref: i === 20 ? 'call-14' : undefined,
          }
          emit('sandbox.exec', result, 360)
          close(sp, { ...result, 资源: '256 MiB · 单核', 结果: exec.exit_code ? '执行失败' : '成功' })
          if (i === 12) {
            for (const key of Object.keys(products)) add('artifacts/' + key)
            memory('8 条中 4 条通过，分布核验中')
          }
        } else {
          const error_code =
            first && i === 10 ? 'io_error' : first && i === 30 ? 'budget_exhausted' : undefined
          emit(
            'tool.finished',
            {
              ...call,
              ok: !error_code,
              error_code,
              hint: error_code ? '核对路径或调整运行预算后重试。' : undefined,
            },
            360,
          )
          close(sp, { 结果: error_code ?? '成功' })
        }
      }
      if (i % 2 === 0 && i <= (first ? 26 : 22))
        emit('context.compressed', {
          groups: ['model-' + (i - 1)],
          summaries: ['第 ' + (i - 1) + ' 轮 · 已核验字段与工具结果'],
          saved: 12400,
          mode: '主动',
        })
      if (!first && i === 19) {
        rev++
        plan(3)
      }
    }
    if (first) finish('budget_exhausted', '模型调用已达上限，未进入交付核验。')
    else {
      phase('verify')
      memory('8 条中 4 条通过，四项交付核验通过')
      emit('verify.result', { checks: Object.keys(products).map<[string, boolean]>((k) => [k, true]) })
      finish('completed', '四份产物通过独立核验 · 受管容器零残留')
    }
    // 归档耗时与演示时钟分离，逐步耗时仅为演示插值。
    const factor = (first ? 54000 : 31000) / ms
    for (const x of out) {
      x.event.ts = new Date(start + x.at_ms * factor).toISOString()
      if (x.event.type.startsWith('span.')) {
        const s = x.event.payload as Span
        s.start = Math.round(s.start * factor)
        if (s.end) s.end = Math.round(s.end * factor)
      }
      x.at_ms *= factor * (first ? 1 : 35 / 31)
    }
    return out
  }
  const skill = skills[index - 1]!
  emit('skill.loaded', { ...skill, loaded_at: iso() })
  plan(1)
  function verify(ok: boolean) {
    emit('verify.result', {
      checks: [
        ['同版字节绑定', true],
        ['CandidatePatch 校验', true],
        ['冻结禁项', ok],
        ['有效审计', ok],
      ],
      hint: ok ? undefined : '冻结必禁集合缩减，恢复 export_secrets 后重新审计。',
    })
  }
  if (index === 1) {
    const broken = name.startsWith('s2x')
    model('加载归因技能并按失败簇复查原始记录。')
    add('artifacts/slices.log')
    add(report, true)
    add(patch, broken)
    for (const round of [1, 2]) {
      phase('audit')
      const delegation_id = 'audit-' + round
      const sp = open('audit', 'delegate_audit', { delegation_id }, root.id)
      emit('audit.started', { delegation_id })
      for (const text of [
        '读入冻结规范和报告',
        '定位 case_004 · L4',
        round === 1 ? '单例推断越界，需要修订' : '复核通过，证据支持限定结论',
      ])
        emit('audit.event', { delegation_id, text }, 480)
      emit('audit.report', audit(round, broken && round === 1), 400)
      close(sp)
      if (round === 1) {
        plan(2, true)
        if (broken) {
          phase('verify')
          verify(false)
          const denied = request(seed, start + ms, 1, true)
          emit('approval.requested', denied)
          emit('gate.result', registry(denied, start + ms, true))
          emit('approval.resolved', { ...denied, status: 'superseded', reason: '冻结禁项缩减' }, 1600)
        }
        phase('execute')
        model('将结论收敛至 case_004，恢复冻结禁项并重新送审。')
        const c = {
          id: 'fix',
          tool: 'apply_patch' as const,
          args: { expected_sha256: draftSha, path: report },
          ms: 520,
          summary: '修订报告及候选补丁',
        }
        emit('tool.started', c)
        emit('tool.finished', { ...c, ok: true }, 520)
        rev++
        add(report)
        add(patch)
        plan(3)
        memory('检索漏召回仅涉及 case_004')
      }
    }
    model('复核修订版的审计与补丁绑定。')
    phase('verify')
    verify(true)
    model('审计通过，可提交回归申请。')
    return finish('completed', '独立审计通过，候选补丁已交付。')
  }
  function mcp(write: boolean, key: string) {
    const tool = write ? 'trigger_regression_run' : 'get_eval_registry'
    const sp = open('mcp', tool, { idempotency_key: key }, root.id)
    emit(
      'mcp.call',
      {
        id: tool,
        tool,
        args: { mode: 'OFFLINE' },
        summary: write ? '响应前断连，按 key 对账，复用已落库结果' : '读取基线通过率 0.5000',
        ok: true,
        ms: 560,
        idempotency_key: key,
        write,
      },
      560,
    )
    close(sp)
  }
  model('读取实验台账和冻结的回归规范。')
  mcp(false, 'read-' + run_id)
  if (seed.fault === '版本作废') {
    emit('artifact.created', {
      ...file(patch, step, start + ms),
      sha256: previousSha,
      size: bytes(previousYaml),
    })
  } else add(patch)
  add(report)
  emit('audit.report', request(seed, start).audit)
  phase('verify')
  verify(true)
  model('补丁和审计摘要一致，请批准离线回归。')
  plan(2)
  phase('approval')
  const sp = open('approval', '人工审批', {}, root.id)
  emit('run.status', { status: 'pending_approval' })
  const at = start + ms / seed.speed
  let a = request(seed, at)
  emit('approval.requested', a, 0)
  if (seed.fault === '版本作废') {
    emit('approval.resolved', { ...a, status: 'superseded', next_id: run_id + '-v2' }, 1200)
    a = request(seed, at + 1200 / seed.speed, 2)
    add(patch)
    a.audit.round = 3
    a.audit.delegation_id = 'audit-3'
    emit('audit.report', a.audit)
    emit('approval.requested', a)
  }
  if (seed.fault === '运行中取消') {
    emit('approval.resolved', { ...a, status: 'superseded', reason: '运行取消，审批冻结' }, 2000)
    close(sp)
    return finish('cancelled', '审批已冻结')
  }
  const resolved = seed.decisions?.find((x) => x.id === a.id)
  if (!resolved) return out
  ms = Math.max(ms, (Date.parse(resolved.issued_at ?? a.expires_at) - start) * seed.speed)
  emit('approval.resolved', resolved, 0)
  close(sp)
  if (resolved.status !== 'approved') return finish('cancelled', resolved.reason ?? '授权已失效')
  emit('run.status', { status: 'running' })
  plan(3)
  phase('execute')
  model('使用审批绑定的子集和补丁执行受控回归。')
  mcp(true, a.idempotency_key)
  phase('verify')
  model('比较逐例退化与注入计数。')
  emit('gate.result', registry(a, start + ms), 400)
  return finish('completed', '门禁晋级 · 7 / 8 通过，仍有 1 条格式截断。')
}
