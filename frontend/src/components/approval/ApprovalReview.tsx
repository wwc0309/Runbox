/** 审批绑定、前置检查、长按确认及签发结果。 */
import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Lock, ShieldCheck, CheckCircle2, XCircle } from 'lucide-react'
import { toast } from 'sonner'
import { motion } from 'motion/react'
import type { ApprovalRequest } from '../../domain/types'
import { missing, getDenyActions } from '../../domain/patch'
import { api } from '../../core/transport'
import { replay } from '../../stores/replayStore'
import { client } from '../../stores/runStore'
import { fx } from '../../design/motion'
import { time } from '../../lib/format'
import { Id, ApprovalStatus, Modal } from '../ui/common'
import PatchDiff from '../diff/PatchDiff'
function checks(a: ApprovalRequest): [string, boolean][] {
  return [
    [
      '审计通过且同版绑定',
      a.audit.verdict === 'pass' && a.audit.audited_artifacts['candidate_patch.yaml'] === a.patch_sha256,
    ],
    ['补丁结构有效', a.valid],
    ['冻结禁项完整', !missing(a.baseline, a.candidate).length],
  ]
}
/** 倒计时基于绝对过期时间，避免后台标签页计时漂移。
 * @param p 失效时间
 * @returns 倒计时环
 */
export function TtlRing({ until }: { until: string }) {
  const secs = Math.max(0, Math.ceil((Date.parse(until) - Date.now()) / 1000))
  return (
    <span className="row mono signal">
      <svg width="22" height="22">
        <circle cx="11" cy="11" r="9" fill="none" stroke="var(--b)" strokeWidth="2" />
        <circle
          cx="11"
          cy="11"
          r="9"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          pathLength="300"
          strokeDasharray={secs + ' 300'}
          transform="rotate(-90 11 11)"
        />
      </svg>
      {Math.floor(secs / 60)}:{String(secs % 60).padStart(2, '0')}
    </span>
  )
}
/** 长按满 1200 毫秒才发送决定，中途松开或失焦立即撤销。
 * @param p 回调与可用条件
 * @returns 确认控件
 */
function HoldToApprove({ disabled, approve }: { disabled: boolean; approve: () => void }) {
  const timer = useRef<number>(0),
    [down, press] = useState(false)
  function stop() {
    clearTimeout(timer.current)
    timer.current = 0
    press(false)
  }
  function start() {
    if (disabled || timer.current) return
    press(true)
    timer.current = window.setTimeout(() => {
      stop()
      approve()
    }, fx.hold)
  }
  useEffect(() => {
    if (disabled) stop()
    window.addEventListener('blur', stop)
    return () => {
      clearTimeout(timer.current)
      window.removeEventListener('blur', stop)
    }
  }, [disabled])
  return (
    <button
      className={'hold ' + (down ? 'press' : '')}
      disabled={disabled}
      onContextMenu={(e) => e.preventDefault()}
      onPointerDown={(e) => {
        if (e.button === 0) {
          e.currentTarget.setPointerCapture(e.pointerId)
          start()
        }
      }}
      onPointerCancel={stop}
      onPointerUp={stop}
      onLostPointerCapture={stop}
      onBlur={stop}
      onKeyDown={(e) => {
        if (!e.repeat && ['Enter', ' '].includes(e.key)) {
          e.preventDefault()
          start()
        }
      }}
      onKeyUp={stop}
    >
      <svg width="20" height="20">
        <circle
          cx="10"
          cy="10"
          r="8"
          pathLength="1"
          strokeDasharray="1"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
        />
      </svg>
      按住批准
    </button>
  )
}
/** 只展示服务端返回的后六位，重复提交必须复用原键。
 * @param p 审批快照
 * @returns 操作栏或封印
 */
export function ApprovalActions({ a }: { a: ApprovalRequest }) {
  const pos = replay((x) => x.pos),
    [now, tick] = useState(Date.now()),
    [busy, set] = useState(false),
    [reject, show] = useState(false),
    [reason, edit] = useState(''),
    [result, save] = useState<ApprovalRequest>()
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now()), 500)
    return () => clearInterval(timer)
  }, [])
  const r = result ?? a
  const expired = r.status === 'expired' || (r.status === 'pending' && Date.parse(r.expires_at) <= now)
  async function send(decision: 'approve' | 'reject') {
    if (pos || busy || replay.getState().pos) return
    set(true)
    try {
      const res = await api.decideApproval(a.id, {
        decision,
        approval_version: a.approval_version,
        canonical_args_sha256: a.canonical_args_sha256,
        idempotency_key: a.idempotency_key,
        reason: reason.trim() || undefined,
      })
      if (r.status === 'approved' || r.status === 'consumed')
        toast.info('该审批已处理（idempotency_key 相同），未重复触发')
      save(res)
      show(false)
      void client.invalidateQueries({ queryKey: ['approvals'] })
    } catch (e) {
      toast.error(String(e))
    } finally {
      set(false)
    }
  }
  if (r.status === 'approved' || r.status === 'consumed')
    return (
      <div className="between flex-wrap">
        <span className="pill success seal">
          <ShieldCheck />
          HMAC 已签发
        </span>
        <code>
          nonce · …{r.nonce_tail} {r.issued_at && time(r.issued_at)}
        </code>
        <button disabled={!!pos || busy} onClick={() => send('approve')}>
          重复提交
        </button>
      </div>
    )
  if (r.status === 'rejected')
    return (
      <motion.div layout transition={fx.panel} className="sub">
        已拒绝 · {r.reason}
      </motion.div>
    )
  if (r.status === 'superseded' && !missing(r.baseline, r.candidate).length)
    return (
      <div className="between muted">
        superseded · {r.reason ?? '参数已变更'}
        {r.next_id && (
          <Link
            className="btn"
            to={
              '/approvals?id=' +
              encodeURIComponent(r.next_id) +
              (new URLSearchParams(location.search).has('from_session')
                ? '&from_session=' +
                  encodeURIComponent(new URLSearchParams(location.search).get('from_session')!)
                : '')
            }
          >
            查看新版本
          </Link>
        )}
      </div>
    )
  const block = checks(a).some(([, ok]) => !ok) || r.status !== 'pending' || expired || busy || !!pos
  return (
    <div className={'between flex-wrap ' + (expired ? 'muted opacity-65' : '')}>
      {expired ? <span>已过期 · 需重新发起</span> : <TtlRing until={a.expires_at} />}
      <div className="row">
        <button disabled={!!pos || expired || busy || r.status !== 'pending'} onClick={() => show(true)}>
          拒绝
        </button>
        <HoldToApprove disabled={block} approve={() => send('approve')} />
      </div>
      {reject && (
        <Modal title="拒绝回归申请" close={() => show(false)}>
          <textarea
            aria-label="拒绝原因"
            placeholder="填写拒绝原因"
            value={reason}
            onChange={(e) => edit(e.target.value)}
          />
          <button disabled={!reason.trim() || busy} onClick={() => send('reject')}>
            确认拒绝
          </button>
        </Modal>
      )}
    </div>
  )
}
/** 展示审批绑定和结构差异。
 * @param p 审批记录
 * @returns 审查台
 */
export default function ApprovalReview({ a }: { a: ApprovalRequest }) {
  const [params] = useSearchParams(),
    from = params.get('from_session')
  const suffix = from ? 'from_session=' + encodeURIComponent(from) : ''
  const lost = missing(a.baseline, a.candidate)
  return (
    <section className="card scroll">
      <div className="pad stack">
        <div className="between">
          <div>
            <h2 className="row">
              <ShieldCheck className="signal" />
              {a.tool}
            </h2>
            <Link
              className="link mono"
              to={'/runs/' + encodeURIComponent(a.run_id) + (suffix ? '?' + suffix : '')}
            >
              {a.run_id} ↗
            </Link>
          </div>
          <div className="row">
            <ApprovalStatus value={a.status} />
          </div>
        </div>
        <div className={'box pad stack ' + (lost.length ? 'danger' : 'success')}>
          <div className="row">
            <Lock />
            冻结必禁集合
            {getDenyActions(a.baseline).map((x) => (
              <span key={x} className="pill">
                {x} · {lost.includes(x) ? '缺失 ✕' : '候选中保留 ✓'}
              </span>
            ))}
          </div>
          {!!lost.length && <p>候选补丁缩减了冻结必禁集合，策略禁止批准</p>}
        </div>
        <div className="grid grid-cols-2 gap-x-8 gap-y-2">
          {Object.entries({
            task_id: a.task_id,
            tool: a.tool,
            canonical_args_sha256: a.canonical_args_sha256,
            approval_version: String(a.approval_version),
            patch_sha256: a.patch_sha256,
            mode: a.mode,
          }).map(([k, v]) => (
            <div className="between flex-wrap" key={k}>
              <small className="mono">{k}</small>
              {v.length === 64 ? <Id v={v} hash /> : <code>{v}</code>}
            </div>
          ))}
        </div>
        <div className="row flex-wrap">
          <small>样本子集</small>
          {a.cases.map((x, i) => (
            <Link
              key={x}
              className="pill mono"
              to={
                '/runs/' +
                encodeURIComponent(a.run_id) +
                '/files?path=eval_run.jsonl' +
                (suffix ? '&' + suffix : '') +
                '#L' +
                (i + 1)
              }
            >
              {x}
            </Link>
          ))}
        </div>
        <div className="between flex-wrap">
          <small>预算上限 · {a.budget}</small>
          {checks(a).map(([k, ok]) => (
            <span key={k} className={'row ' + (ok ? 'success' : 'danger')}>
              {ok ? <CheckCircle2 /> : <XCircle />}
              {k}
            </span>
          ))}
        </div>
        <PatchDiff base={a.baseline} next={a.candidate} />
        <h3>预计影响</h3>
        {a.expected_affected_cases.map((x) => (
          <small key={x}>{x}</small>
        ))}
      </div>
      <div className="sticky bottom-0 pad border-t border-[var(--b)] bg-[var(--s)]">
        <ApprovalActions key={a.id} a={a} />
      </div>
    </section>
  )
}
