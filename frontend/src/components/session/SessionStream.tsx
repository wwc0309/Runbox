/** 按轮组织持续对话。历史只展示关键结果，展开后直接复用虚拟执行时间线。 */
import { useLayoutEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import {
  ChevronDown,
  ChevronRight,
  Paperclip,
  ListPlus,
  LockKeyhole,
  MessageCircleQuestion,
} from 'lucide-react'
import type { TurnState, SessionMessage, ClarificationRequest } from '../../domain/types'
import { workspace, focusTurn, useFocusedTurnView } from '../../stores/sessionStore'
import { prefs, ui } from '../../stores/uiStore'
import { replay } from '../../stores/replayStore'
import { fx } from '../../design/motion'
import { duration, num, time, pct } from '../../lib/format'
import { timeline } from '../../core/reducer/selectors'
import { ApprovalActions } from '../approval/ApprovalReview'
import { ApprovalStatus, SourceBadge, Status, Id, copy } from '../ui/common'
import MarkdownText from '../ui/MarkdownText'
import Timeline from '../timeline/Timeline'
function UserMessageBubble({ m }: { m: SessionMessage }) {
  const label =
    m.mode === 'queue_steering'
      ? '安全点 Steering'
      : m.mode === 'clarification_reply'
        ? '澄清回复'
        : m.turn_index === 1
          ? '首次发起'
          : '追问 Follow-up'
  return (
    <div className="userBubble">
      <div className="row justify-end">
        <small>{label}</small>
        <button
          title={m.client_msg_id}
          className="ghost mono"
          onClick={() => copy(m.client_msg_id, 'client_msg_id')}
        >
          {m.client_msg_id.slice(0, 8)}
        </button>
        <small title={time(m.ts)}>{time(m.ts).split(' ').pop()}</small>
      </div>
      <p>{m.content}</p>
    </div>
  )
}
/** 澄清只接受用户回复，永远不复用批准控件。 */
function ClarificationCard({ q }: { q: ClarificationRequest }) {
  const pos = replay((x) => x.pos)
  return (
    <div className="clarifyCard stack">
      <div className="between">
        <b className="row">
          <MessageCircleQuestion className="plan" />
          主动澄清
        </b>
      </div>
      <p>{q.question}</p>
      {q.status === 'pending' ? (
        <>
          <div className="row flex-wrap">
            {q.options?.map((x) => (
              <button
                key={x}
                disabled={!!pos}
                onClick={() => {
                  workspace.setState({ draft: x })
                  document.querySelector<HTMLTextAreaElement>('.composer textarea')?.focus()
                }}
              >
                {x}
              </button>
            ))}
          </div>
          <small>图执行已挂起并释放 Worker（interrupt()），等待用户澄清恢复</small>
        </>
      ) : (
        <small>{q.status === 'answered' ? '已澄清恢复 · ' + time(q.ts) : '澄清已取消'}</small>
      )}
    </div>
  )
}
/** 跨轮总结引用已有结果，单轮回放期间禁止提前泄漏后续结论。 */
function TurnSection({ turn }: { turn: TurnState }) {
  const { focusedTurnId, expandedTurns, session } = workspace(),
    view = useFocusedTurnView(),
    pos = replay((x) => x.pos)
  const focused = turn.run_id === focusedTurnId,
    open = !!expandedTurns[turn.run_id] || (focused && !!pos),
    s = focused ? view : turn.run
  const os = useReducedMotion(),
    minimal = prefs((x) => x.reduce) || os
  const isReplay = !!pos && focused
  const active = session.active_run_id === turn.run_id
  const latest = s.events.findLast((e) => e.type === 'run.status')
  const report = s.reports.at(-1),
    approval = s.approval
  const toolCount = timeline(s).filter(({ ev }) =>
    [
      'tool.started',
      'tool.finished',
      'mcp.call',
      'skill.loaded',
      'audit.started',
      'sandbox.exec',
    ].includes(ev.type),
  ).length
  const produced = new Set(
    s.events
      .filter(
        (e) =>
          e.type === 'artifact.created' &&
          e.payload.modified >= turn.user_message.ts &&
          e.payload.step > 0,
      )
      .map((e) => (e.type === 'artifact.created' ? e.payload.path : '')),
  )
  const answer = latest?.type === 'run.status' && latest.payload.summary
  const extra = turn.messages.slice(1).filter((x) => x.status === 'delivered')
  const notice = s.events.findLast((e) => e.type === 'notice' && e.payload.kind === 'approval_required')
  function select(details?: boolean) {
    focusTurn(turn.run_id, details)
    if (innerWidth >= 1280) ui.setState({ right: true })
  }
  return (
    <section
      className={'turnSection ' + (focused ? 'focused' : '')}
      data-testid={'turn-' + turn.turn_index}
      aria-label={'第 ' + turn.turn_index + ' 轮'}
    >
      <UserMessageBubble m={turn.user_message} />
      <div className="row turnMeta">
        <span className={'turnNumber' + (active && session.status === 'running' ? ' liveTurn' : '')}>
          T{turn.turn_index}
        </span>
        <button
          className="ghost"
          aria-label={'聚焦 Turn #' + turn.turn_index}
          aria-pressed={focused}
          onClick={() => select()}
        >
          <b>Turn #{turn.turn_index}</b>
          <code>{s.run_id}</code>
        </button>
        {turn.clarification?.status === 'pending' && !isReplay ? (
          <span className="pill plan">待澄清</span>
        ) : (
          <Status {...s} />
        )}
        <small>
          {s.steps} 步 · {num(s.usage.total_tokens)} tokens · {duration(s.elapsed)}
        </small>
        {isReplay && <SourceBadge source="replay" />}
      </div>
      <div className="turnContent">
        <div className="row flex-wrap">
          <button
            className="ghost disclosure"
            disabled={isReplay}
            onClick={(e) => {
              e.currentTarget.dispatchEvent(new Event('hold-reading', { bubbles: true }))
              select(!open)
            }}
            aria-expanded={open}
          >
            {open ? <ChevronDown /> : <ChevronRight />}
            {open ? '收起' : '展开'}
            {toolCount ? ' ' + toolCount + ' 条工具调用与沙箱轨迹' : '执行明细'}
          </button>
          {!!produced.size && (
            <button
              className="ghost"
              onClick={() => {
                select()
                ui.setState({ tab: '产物', right: true })
              }}
            >
              <Paperclip />
              {produced.size} 份产物
            </button>
          )}
          {report && (
            <button
              className={'ghost ' + (report.verdict === 'pass' ? 'success' : 'danger')}
              onClick={() => {
                select()
                ui.setState({ tab: '审计', right: true })
              }}
            >
              独立审计 · {report.verdict}
            </button>
          )}
          {approval && approval.status !== 'pending' && <ApprovalStatus value={approval.status} />}
          {s.gate && (
            <Link
              className={'pill ' + (s.gate.gate_passed ? 'success' : 'danger')}
              to={'/registry/' + s.gate.registry_run_id}
            >
              {s.gate.gate_passed ? '晋级' : '阻断'} · {pct(s.gate.candidate)} ↗
            </Link>
          )}
        </div>
        {open && (
          <motion.div
            key={s.run_id}
            className="turnDetails"
            initial={{ opacity: 0, height: minimal ? 'auto' : 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            transition={minimal ? fx.fade : fx.panel}
          >
            <Timeline embedded run={s} />
          </motion.div>
        )}
        {!isReplay && turn.clarification && <ClarificationCard q={turn.clarification} />}
        {!isReplay && extra.map((m) => <UserMessageBubble key={m.message_id} m={m} />)}
        {!isReplay &&
          !open &&
          turn.injected_messages.map((m) => (
            <div className="steeringReceipt" key={m.message_id}>
              <div className="between flex-wrap">
                <small>安全点注入用户指令 · 已追加为 HumanMessage</small>
                <small title={m.client_msg_id}>
                  Steering · {m.client_msg_id.slice(0, 8)} · {time(m.ts).split(' ').pop()}
                </small>
              </div>
              <p>{m.content}</p>
            </div>
          ))}
        {!isReplay && turn.steering_queue.length > 0 && (
          <div className="steeringQueue" role="status">
            <div className="row">
              <ListPlus />
              已排队 · 等待当前原子工具回合结束后注入
            </div>
            {turn.steering_queue.map((m, i) => (
              <div className="row flex-wrap" key={m.message_id}>
                <code>#{i + 1}</code>
                <Id v={m.client_msg_id.slice(0, 8)} />
                {m.content}
              </div>
            ))}
          </div>
        )}
        {approval && !isReplay && (approval.status === 'pending' || active || focused) && (
          <div className="approvalSlot stack" data-testid="session-approval">
            <div className="between">
              <b className="row">
                <LockKeyhole className="signal" />
                受控回归 · {approval.mode}
              </b>
              <Link
                className="link"
                to={
                  '/approvals?id=' +
                  encodeURIComponent(approval.id) +
                  '&from_session=' +
                  encodeURIComponent(session.session_id)
                }
              >
                审查完整 Diff ↗
              </Link>
            </div>
            {approval.status === 'pending' && notice?.type === 'notice' && (
              <p className="signal">{notice.payload.text}</p>
            )}
            <div className="between">
              <span className="sub">补丁 SHA-256</span>
              <Id v={approval.patch_sha256} hash />
            </div>
            <ApprovalActions key={approval.id} a={approval} />
          </div>
        )}
        {answer && (
          <div className="finalReply">
            <MarkdownText text={answer} />
          </div>
        )}
      </div>
    </section>
  )
}
/** 仅停留底部时追随增量事件，展开历史时保留阅读位置。
 * @returns 会话滚动区
 */
export default function SessionStream() {
  const { session: s, focusedTurnId } = workspace(),
    ref = useRef<HTMLDivElement>(null),
    follow = useRef(true)
  const pos = replay((x) => x.pos)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    function scroll() {
      if (el && follow.current) el.scrollTop = el.scrollHeight
    }
    scroll()
    const ob = new ResizeObserver(scroll)
    const hold = () => {
      follow.current = false
    }
    el.addEventListener('hold-reading', hold)
    ob.observe(el.firstElementChild!)
    return () => {
      ob.disconnect()
      el.removeEventListener('hold-reading', hold)
    }
  }, [s.session_id])
  useLayoutEffect(() => {
    if (pos)
      ref.current
        ?.querySelector('.focused .embeddedTimeline > [data-seq]:last-of-type')
        ?.scrollIntoView({ block: 'nearest' })
  }, [pos, focusedTurnId])
  return (
    <div
      id="session-stream"
      ref={ref}
      className="scroll grow conversation"
      onScroll={(e) => {
        const el = e.currentTarget
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
      }}
    >
      <div>
        {s.turns.map((t) => (
          <TurnSection key={t.run_id} turn={t} />
        ))}
        {!s.turns.length && (
          <div className="empty stack">
            <img src="/runbox.svg" width="44" alt="Runbox" />
            <h2>从评测数据开始</h2>
            <p>输入任务目标，或选择一条指令作为起点。</p>
            {[
              '分析 evalops_v1 评测轨迹并生成归因报告',
              '检索漏召回为什么会触发？',
              '修订候选补丁并提交独立审计',
            ].map((x) => (
              <button key={x} onClick={() => workspace.setState({ draft: x })}>
                {x}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
