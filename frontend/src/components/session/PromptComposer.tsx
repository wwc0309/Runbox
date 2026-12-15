/** 按会话状态路由用户消息。文本发送路径不具备审批能力。 */
import { useEffect, useRef, useState } from 'react'
import {
  ArrowUp,
  LockKeyhole,
  LocateFixed,
  Square,
  CornerDownLeft,
  ListPlus,
  MessageCircleQuestion,
} from 'lucide-react'
import { toast } from 'sonner'
import { focusTurn, workspace } from '../../stores/sessionStore'
import { leave, replay } from '../../stores/replayStore'
import { composerMode } from '../../core/reducer/sessionReducer'
import { api } from '../../core/transport'
import { ConfirmModal } from '../ui/common'
const labels = {
  idle: '继续追问、要求修订补丁或发起受控回归…（Enter 发送，Shift+Enter 换行）',
  running: '运行中：发送的指令将先排队，待当前原子工具回合完成后安全注入…',
  waiting_clarification: '请说明本次的优先级或选择上方建议',
  pending_approval: '可以继续输入问题。发送文本不会批准回归。',
  replay: '退出回放后可继续对话',
}
/** 跳转到最新活跃轮，避免在历史视图中误操作。
 * @returns 无返回值
 */
export function locateActive() {
  const s = workspace.getState().session
  const id = s.active_run_id ?? s.turns.at(-1)?.run_id
  if (id) focusTurn(id, s.status === 'running' ? true : undefined)
  requestAnimationFrame(() => {
    const node = document.getElementById('session-stream')
    if (node) node.scrollTop = node.scrollHeight
  })
}
/** 五态输入区。回车遵守输入法组合状态，失败重投沿用原消息键。
 * @returns 输入栏
 */
export default function PromptComposer() {
  const { session: s, draft } = workspace(),
    pos = replay((x) => x.pos)
  const { state, mode, disabled } = composerMode(s.status, pos),
    [busy, lock] = useState(false)
  const input = useRef<HTMLTextAreaElement>(null),
    composing = useRef(false),
    attempt = useRef<{ key: string; id: string } | null>(null)
  useEffect(() => {
    if (state === 'waiting_clarification') input.current?.focus()
  }, [state])
  async function send() {
    const content = draft.trim()
    if (!content || busy || disabled || replay.getState().pos) return
    const key = JSON.stringify([s.session_id, s.active_run_id, mode, content])
    if (attempt.current?.key !== key) attempt.current = { key, id: crypto.randomUUID() }
    lock(true)
    try {
      const result = await api.sendSessionMessage(s.session_id, {
        client_msg_id: attempt.current.id,
        content,
        mode,
        target_run_id: s.active_run_id,
      })
      if (!result.accepted) throw Error('消息未被接收，请检查当前状态')
      if (workspace.getState().session.session_id !== s.session_id) return
      attempt.current = null
      workspace.setState({ draft: '' })
      locateActive()
    } catch (e) {
      toast.error(String(e))
    } finally {
      lock(false)
    }
  }
  return (
    <div className="composerWrap">
      <section className={'composer ' + state} aria-label="会话输入">
        <div role="status">
          {state === 'pending_approval' && (
            <div className="between signal composerHint">
              <LockKeyhole />
              <span className="grow">存在待审批动作，口头同意无法绕过 HMAC；请在待审卡按住批准</span>
              <button onClick={locateActive}>
                <LocateFixed />
                定位待审卡
              </button>
            </div>
          )}
          {state === 'waiting_clarification' && (
            <div className="row plan composerHint">
              <MessageCircleQuestion />
              Agent 正在等待你的澄清回复（已挂起释放线程）
            </div>
          )}
          {state === 'replay' && (
            <div className="between plan composerHint">
              离线回放模式（0 Token）已锁定会话输入<button onClick={leave}>退出回放</button>
            </div>
          )}
        </div>
        <textarea
          ref={input}
          aria-label="会话消息"
          placeholder={labels[state]}
          value={draft}
          disabled={disabled || busy}
          rows={2}
          onChange={(e) => workspace.setState({ draft: e.target.value })}
          onCompositionStart={() => (composing.current = true)}
          onCompositionEnd={() => (composing.current = false)}
          onKeyDown={(e) => {
            if (
              e.key === 'Enter' &&
              !e.shiftKey &&
              !e.nativeEvent.isComposing &&
              !composing.current &&
              e.nativeEvent.keyCode !== 229
            ) {
              e.preventDefault()
              void send()
            }
          }}
        />
        <div className="between">
          <div className="row sub">
            {state === 'running' ? (
              <>
                <ListPlus className="plan" />
                安全点注入
              </>
            ) : (
              <>{s.dataset}</>
            )}
          </div>
          <div className="row">
            {state === 'running' && (
              <ConfirmModal
                key={s.active_run_id}
                className="danger"
                title="停止本轮？"
                description="未执行的动作和排队指令将被冻结，已生成的产物仍可查看。"
                action="确认停止"
                confirmAction={() => api.cancelRun(s.active_run_id!)}
              >
                <Square />
                停止本轮
              </ConfirmModal>
            )}
            {state === 'idle' && (
              <small className="row">
                <CornerDownLeft />
                Enter 发送
              </small>
            )}
            <button
              className="primary"
              disabled={disabled || busy || !draft.trim()}
              onClick={() => void send()}
            >
              <ArrowUp />
              {state === 'running'
                ? '排队发送'
                : state === 'waiting_clarification'
                  ? '回复澄清'
                  : '发送'}
            </button>
          </div>
        </div>
      </section>
    </div>
  )
}
