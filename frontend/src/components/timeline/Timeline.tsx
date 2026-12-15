/** 事件流按调用聚合。虚拟行只承载当前可见范围与相邻自修链。 */
import { useEffect, useRef, useState, useMemo, useLayoutEffect, memo, useCallback } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { motion } from 'motion/react'
import { Link } from 'react-router-dom'
import {
  ArrowDown,
  Box,
  CheckCircle2,
  ChevronRight,
  Code2,
  Workflow,
  AlertCircle,
  Shield,
  File,
  Minimize2,
  Sparkles,
} from 'lucide-react'
import { fx } from '../../design/motion'
import { group } from '../../design/semantic'
import { ui, inspect, prefs } from '../../stores/uiStore'
import { useView } from '../../stores/runStore'
import { ttft, compression } from '../../lib/observations'
import type { RunState } from '../../core/reducer/runReducer'
import { workspace, focusTurn } from '../../stores/sessionStore'
import MarkdownText from '../ui/MarkdownText'
import { cache, repairs, timeline } from '../../core/reducer/selectors'
import type { ToolCall, SandboxExecution } from '../../domain/types'
import { duration, num, pct, time } from '../../lib/format'
import { Id, Untrusted, Status } from '../ui/common'
import { ApprovalActions } from '../approval/ApprovalReview'
type Row = ReturnType<typeof timeline>[number]
function Json({ data }: { data: unknown }) {
  return <pre>{JSON.stringify(data, null, 2)}</pre>
}
/** 失败时一次轻抖，修复成功后显示因果标记。
 * @param p 执行结果
 * @returns 工具与沙箱卡片
 */
function ToolCard({ call }: { call: ToolCall }) {
  const c = call as SandboxExecution & {
    module?: string
    line?: number
    write?: boolean
    idempotency_key?: string
  }
  return (
    <details
      data-call={c.id}
      className={'tool box ' + (c.ok === false ? 'bad' : c.ok === undefined ? 'busy' : '')}
    >
      <summary className="row">
        <Code2 className={group(c.tool)} />
        <code className={group(c.tool)}>{c.tool}</code>
        <span className="truncate grow sub">{c.summary}</span>
        {c.repairs_ref && <span className="pill success">✓ 自修</span>}
        {c.ok === false ? (
          <AlertCircle className="danger" />
        ) : c.ok ? (
          <CheckCircle2 className="success" />
        ) : (
          <small>执行中</small>
        )}
        <small>{duration(c.ms)}</small>
        <ChevronRight />
      </summary>
      <div className="pad stack">
        {c.ok === undefined ? (
          <Json data={c} />
        ) : (
          <Untrusted>
            <Json data={c} />
          </Untrusted>
        )}
        {c.script_sha256 && (
          <>
            <div className="between">
              脚本 <Id hash v={c.script_sha256} />
            </div>
            <div className="between">
              镜像 <Id hash v={c.digest} />
            </div>
            <code>runbox.managed=true · {c.output_files} 份输出</code>
          </>
        )}
      </div>
    </details>
  )
}
/** 终态单独订阅，历史行不因无关事件重绘。 */
function Outcome({ text, s }: { text?: string; s: RunState }) {
  return (
    <div className="stack box pad">
      <div className="between">
        <Status {...s} />
        <code>
          {s.steps} 步 · {num(s.usage.total_tokens)} tokens · {s.files.filter((f) => f.step).length}{' '}
          份产物
        </code>
      </div>
      {text}
    </div>
  )
}
function CurrentOutcome({ text }: { text?: string }) {
  return <Outcome text={text} s={useView()} />
}
/** 首尾事件引用未变时，追加型事件序列保证中间片段也未变化。 */
const Item = memo(
  function Item({ row, model, run }: { row: Row; model: string; run?: RunState }) {
    const e = row.parts.at(-1)!,
      first = row.ev
    if (first.type === 'model.started') {
      const text = row.parts.map((x) => (x.type === 'model.delta' ? x.payload.text : '')).join('')
      return (
        <div>
          <div className="row">
            <Sparkles className="plan" />
            <b>{model}</b>
            <small>第 {first.payload.step} 步</small>
          </div>
          {e.type === 'model.completed' ? (
            <MarkdownText text={text} />
          ) : (
            <div className="whitespace-pre-wrap">
              {text}
              <span className="cursor">▌</span>
            </div>
          )}
          {e.type === 'model.completed' && (
            <>
              {e.payload.reasoning_content && (
                <details>
                  <summary>推理过程</summary>
                  <pre>{e.payload.reasoning_content}</pre>
                </details>
              )}
              <small className="mono">
                {num(e.payload.usage.total_tokens)} tokens · {ttft(e.payload.ttft)} · 缓存{' '}
                {pct(cache(e.payload.usage))}
              </small>
            </>
          )}
        </div>
      )
    }
    if (first.type === 'audit.started' || e.type === 'audit.report') {
      return (
        <div className="pad stack audit rounded-lg border border-dashed bg-[var(--audit-bg)]">
          <div className="row">
            <Shield />
            隔离审计 · 干净上下文 · 只读 4 工具
          </div>
          {row.parts.map((x) =>
            x.type === 'audit.event' ? (
              <div key={x.seq} className="sub">
                ↳ {x.payload.text}
              </div>
            ) : null,
          )}
          <button onClick={() => ui.setState({ right: true, tab: '审计' })}>
            {e.type === 'audit.report' ? e.payload.verdict + ' · 查看审计' : '正在审计'}
          </button>
        </div>
      )
    }
    switch (e.type) {
      case 'run.phase':
        return (
          <div
            className={
              'row capitalize ' +
              (e.payload.phase === 'execute'
                ? 'exec'
                : e.payload.phase === 'done'
                  ? 'success'
                  : e.payload.phase === 'approval'
                    ? 'signal'
                    : e.payload.phase)
            }
          >
            <Workflow />
            {e.payload.phase}
            <i className="grow border-t opacity-30" />
            <code>{time(e.ts).split(' ').pop()}</code>
          </div>
        )
      case 'tool.started':
      case 'tool.finished':
      case 'sandbox.exec':
      case 'sandbox.ast_blocked':
      case 'mcp.call':
        return (
          <>
            <ToolCard call={e.payload} />
            {e.type === 'sandbox.exec' && (
              <div className="sub mt-1">
                <code>
                  {e.payload.isolation} · exit {e.payload.exit_code} · {e.payload.output_files} 份输出
                </code>
                {e.payload.isolation !== 'restricted_docker' && '降级子进程 · 无系统级隔离'}
                {e.payload.exit_code === 137 && '疑似 OOM'}
                {e.payload.stderr && <Untrusted>{e.payload.stderr}</Untrusted>}
              </div>
            )}
            {e.type === 'sandbox.ast_blocked' && (
              <code className="danger">
                import {e.payload.module} · L{e.payload.line} · 未启动容器
              </code>
            )}
            {e.type === 'mcp.call' && (
              <>
                <small>eval-registry · {e.payload.write ? '写入' : '只读'}</small>{' '}
                <Id v={e.payload.idempotency_key} />
                <Untrusted>{e.payload.summary}</Untrusted>
              </>
            )}
            {e.payload.error_code && (
              <p className="danger">
                {e.payload.error_code} · {e.payload.hint}
              </p>
            )}
          </>
        )
      case 'context.compressed':
        return (
          <details className="compressed">
            <summary className="pill muted">
              <Minimize2 />
              {compression(e.payload)}
            </summary>
            {e.payload.summaries.map((t, i) => (
              <div key={i}>{t}</div>
            ))}
          </details>
        )
      case 'artifact.created': {
        const f = e.payload
        return (
          <div>
            <button
              className="link mono whitespace-normal! break-all"
              onClick={() => inspect(f.path, 0, 0, f.sha256)}
            >
              <File />
              {f.path}
            </button>
            <small className="block">
              {f.artifact_id} · {f.total_lines} 行 · {num(f.size)} B{' '}
              {f.summary && f.summary + ' · 在 Inspector 中分块查看'}
            </small>
          </div>
        )
      }
      case 'skill.loaded':
        return (
          <div className="skill">
            <Box className="inline!" /> {e.payload.name}@{e.payload.version} · 已加载
            <code className="block">{e.payload.path}</code>
          </div>
        )
      case 'verify.result':
        return (
          <div className="box pad">
            <b>交付核验 · verify_node</b>
            {e.payload.checks.map(([k, ok]) => (
              <div key={k} className={ok ? 'success' : 'danger'}>
                {ok ? '✓' : '✕'} {k}
              </div>
            ))}
            {e.payload.hint && <p>{e.payload.hint}</p>}
          </div>
        )
      case 'steering.injected':
        return (
          <div className="steeringReceipt">
            <b>安全点注入用户指令 · 已追加为 HumanMessage</b>
            <p>{e.payload.content}</p>
            <code>{e.payload.after_call_id}</code>
          </div>
        )
      case 'clarification.requested':
      case 'clarification.resolved':
        return (
          <div className="clarifyCard stack">
            <b>
              {e.type === 'clarification.requested'
                ? '等待澄清'
                : e.payload.status === 'answered'
                  ? '已收到澄清'
                  : '澄清已取消'}
            </b>
            {e.payload.question}
            <p>{e.payload.answer}</p>
          </div>
        )
      case 'notice':
        return (
          <div className="sub">
            {e.payload.kind} · {e.payload.text}
          </div>
        )
      case 'approval.requested':
      case 'approval.resolved':
        if (run)
          return (
            <div className="sub">
              {e.type === 'approval.requested' ? '已提交回归审批' : '审批决定已记录'} ·{' '}
              <Id v={e.payload.patch_sha256} hash />
            </div>
          )
        return (
          <div className="box pad stack">
            <Link className="signal" to={'/approvals?id=' + e.payload.id}>
              回归审批 · 审查完整 Diff ↗
            </Link>
            <div className="between">
              补丁 <Id v={e.payload.patch_sha256} hash />
            </div>
            <ApprovalActions a={e.payload} />
          </div>
        )
      case 'gate.result':
        return (
          <div className="between">
            <span className={e.payload.gate_passed ? 'success' : 'danger'}>
              {pct(e.payload.baseline)} → {pct(e.payload.candidate)} ·{' '}
              {e.payload.gate_passed ? '晋级' : '阻断'}
            </span>
            <Link className="btn" to={'/registry/' + e.payload.registry_run_id}>
              查看对比
            </Link>
          </div>
        )
      case 'run.status':
        return run ? (
          <Outcome s={run} text={e.payload.summary} />
        ) : (
          <CurrentOutcome text={e.payload.summary} />
        )
      default:
        return <Json data={e.payload} />
    }
  },
  (a, b) => a.row.ev === b.row.ev && a.row.parts.at(-1) === b.row.parts.at(-1),
)
/** 用实际行高绘制失败至自修的贝塞尔连线，悬停高亮因果链。
 * @param p 滚动根和行数
 * @returns 连线层
 */
function RepairLinks({ root, count, s }: { root: HTMLDivElement | null; count: number; s: RunState }) {
  const [lines, set] = useState<number[][]>([])
  useLayoutEffect(() => {
    if (!root) return
    function measure() {
      const lines = repairs(s).flatMap((pair) => {
        const nodes = pair.map((id) => root!.querySelector('[data-call="' + CSS.escape(id) + '"]'))
        return nodes.every(Boolean)
          ? [nodes.map((n) => n!.getBoundingClientRect().top - root!.getBoundingClientRect().top + 18)]
          : []
      })
      set((old) => (JSON.stringify(old) === JSON.stringify(lines) ? old : lines))
    }
    measure()
    const ob = new ResizeObserver(measure)
    ob.observe(root)
    return () => ob.disconnect()
  }, [root, s, count])
  return (
    <svg className="links" width="34" height="100%">
      {lines.map(([a, b]) => (
        <motion.path
          key={a}
          data-testid="repair"
          d={'M31 ' + a + ' C1 ' + a + ' 1 ' + b + ' 31 ' + b}
          fill="none"
          stroke="var(--verify)"
          strokeWidth="2"
          initial={{ pathLength: 0 }}
          animate={{ pathLength: 1 }}
          transition={fx.emphasis}
        />
      ))}
    </svg>
  )
}
/** 滚回历史区间时只挂载静态元素，避免把旧消息误认为新事件。 */
const Entry = memo(
  function Entry({
    row,
    picked,
    folded,
    model,
    reduced,
    fresh,
    run,
  }: {
    row: Row
    picked: boolean
    folded: boolean
    model: string
    reduced: boolean
    fresh: boolean
    run?: RunState
  }) {
    const seq = row.ev.seq
    const animated = useRef(fresh)
    const className = 'entry ' + (picked ? 'picked' : '')
    const body = (
      <>
        <div className="between mb-1">
          <button
            className="ghost mono p-0! min-h-0!"
            onClick={() => ui.setState({ selected: seq, tab: '详情', right: true })}
          >
            #{seq} · {time(row.ev.ts).split(' ').pop()}
          </button>
        </div>
        <Item row={row} model={model} run={run} />
      </>
    )
    if (!animated.current && !folded) return <div className={className}>{body}</div>
    return (
      <motion.div
        initial={folded ? false : { opacity: 0, y: reduced ? 0 : 8 }}
        animate={folded ? { height: 0, opacity: 0, y: 0 } : { height: 'auto', opacity: 1, y: 0 }}
        transition={reduced ? fx.fade : folded ? fx.panel : fx.spring}
        inert={folded}
        className={className}
      >
        {body}
      </motion.div>
    )
  },
  (a, b) =>
    a.row.ev === b.row.ev &&
    a.row.parts.at(-1) === b.row.parts.at(-1) &&
    a.folded === b.folded &&
    a.picked === b.picked &&
    a.reduced === b.reduced,
)
/** 会话与运行页共享事件卡。会话仅用父级滚动条，避免滚轮被子列表截获。
 * @param p 内嵌模式必须显式传入当前轮的独立投影
 * @returns 执行时间线
 */
export default function Timeline(p: { embedded: true; run: RunState } | { embedded?: false }) {
  return p.embedded ? <Embedded s={p.run} /> : <VirtualTimeline />
}
function Embedded({ s }: { s: RunState }) {
  const [root, setRoot] = useState<HTMLDivElement | null>(null)
  const focused = workspace((x) => x.focusedTurnId === s.run_id)
  const selected = ui((x) => x.selected)
  const rows = useMemo(() => timeline(s), [s])
  return (
    <div className="embeddedTimeline relative" ref={setRoot}>
      {rows.map((row) => (
        <div
          className="pl-8 pb-2"
          data-seq={row.ev.seq}
          key={row.ev.seq}
          onClickCapture={(e) => {
            // 点击明细先切换运行，再将交互交给具体卡片，保证文件及审计读取正确版本。
            if (!focused) focusTurn(s.run_id)
            if (!(e.target as HTMLElement).closest('button,a'))
              ui.setState({ selected: row.ev.seq, right: true, tab: '详情' })
          }}
        >
          <Entry
            row={row}
            run={s}
            picked={focused && selected === row.ev.seq}
            model={s.config.model}
            folded={false}
            reduced
            fresh={false}
          />
        </div>
      ))}
      {repairs(s).length > 0 && <RepairLinks root={root} count={rows.length} s={s} />}
    </div>
  )
}
/** 虚拟时间线只在接近底部时跟随，回放时定位到事件前缀末尾。
 * @returns 执行时间线
 */
function VirtualTimeline() {
  const s = useView(),
    selected = ui((x) => x.selected),
    container = useRef<HTMLDivElement>(null),
    inner = useRef<HTMLDivElement>(null)
  const follow = useRef(true),
    [missed, set] = useState(0),
    previous = useRef(s.lastSeq)
  const rows = useMemo(() => timeline(s), [s])
  const reduced = prefs((x) => x.reduce) || document.documentElement.classList.contains('reduce')
  const compressed = useMemo(
    () => new Set(s.events.flatMap((e) => (e.type === 'context.compressed' ? e.payload.groups : []))),
    [s],
  )
  // 保持测量缓存键稳定，长日志无需保留屏外数十张卡片。
  const getItemKey = useCallback((i: number) => rows[i]!.ev.seq, [rows])
  const v = useVirtualizer({
    directDomUpdates: true,
    useFlushSync: false,
    count: rows.length,
    getScrollElement: () => container.current,
    estimateSize: () => 100,
    overscan: rows.length > 150 ? 5 : 30,
    getItemKey,
  })
  const containerRef = useCallback(
    (node: HTMLDivElement | null) => {
      inner.current = node
      v.containerRef(node)
    },
    [v],
  )
  const items = v.getVirtualItems(),
    total = v.getTotalSize()
  function bottom() {
    follow.current = true
    set(0)
    if (container.current) container.current.scrollTop = container.current.scrollHeight
  }
  useLayoutEffect(() => {
    if (follow.current || s.source === 'replay') bottom()
    else set((n) => n + Math.max(0, s.lastSeq - previous.current))
    previous.current = s.lastSeq
  }, [s.lastSeq, total, s.source])
  useEffect(() => {
    function keys(e: KeyboardEvent) {
      if ((e.target as HTMLElement).closest('textarea,select,input,button,a,summary,[role=dialog]'))
        return
      if (['j', 'k'].includes(e.key)) {
        e.preventDefault()
        const visible = rows.filter(
          (r) => !(r.ev.type === 'model.started' && compressed.has(r.ev.payload.id)),
        )
        const i = rows.indexOf(
          visible[
            Math.max(
              0,
              Math.min(
                visible.length - 1,
                visible.findIndex((r) => r.ev.seq === selected) + (e.key === 'j' ? 1 : -1),
              ),
            )
          ]!,
        )
        if (rows[i]) {
          follow.current = false
          ui.setState({ selected: rows[i].ev.seq, tab: '详情' })
          v.scrollToIndex(i, { align: 'center' })
        }
      }
      if (e.key === 'Enter') {
        const row = container.current?.querySelector<HTMLElement>('[data-seq="' + selected + '"]')
        const summary = row?.querySelector('summary')
        if (summary) summary.click()
        else ui.setState((x) => ({ right: !x.right, tab: '详情' }))
      }
    }
    window.addEventListener('keydown', keys)
    return () => window.removeEventListener('keydown', keys)
  }, [rows, v, selected, compressed])
  return (
    <div className="relative grow min-h-0">
      <div
        data-testid="timeline"
        ref={container}
        className="scroll h-full"
        tabIndex={0}
        onScroll={(e) => {
          const n = e.currentTarget
          follow.current = n.scrollHeight - n.scrollTop - n.clientHeight < 60
          if (follow.current) set(0)
        }}
      >
        <div className="relative" ref={containerRef}>
          {items.map((x) => {
            const row = rows[x.index]!,
              seq = row.ev.seq,
              folded = row.ev.type === 'model.started' && compressed.has(row.ev.payload.id)
            return (
              <div
                key={seq}
                data-index={x.index}
                ref={v.measureElement}
                data-seq={seq}
                className={'absolute top-0 left-0 w-full pl-8 pr-4 ' + (folded ? 'folded' : 'pb-3')}
                onClick={(e) => {
                  if (!(e.target as HTMLElement).closest('button,a'))
                    ui.setState({ selected: seq, tab: '详情', right: true })
                }}
              >
                <Entry
                  row={row}
                  picked={selected === seq}
                  folded={folded}
                  model={s.config.model}
                  reduced={reduced}
                  fresh={seq > previous.current}
                />
              </div>
            )
          })}
          {s.events.some((e) => e.type === 'sandbox.exec' && e.payload.repairs_ref) && (
            <RepairLinks s={s} root={inner.current} count={total + items.length} />
          )}
        </div>
      </div>
      {missed > 0 && (
        <button className="absolute bottom-4 left-1/2 primary" onClick={bottom}>
          <ArrowDown />
          {missed} 条新事件
        </button>
      )}
    </div>
  )
}
