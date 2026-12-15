/** 基于 Radix 的本地 shadcn 风格控件与数据状态。 */
import * as D from '@radix-ui/react-dialog'
import * as T from '@radix-ui/react-tooltip'
import { Inbox, X, Copy, ArrowRight } from 'lucide-react'
import { toast } from 'sonner'
import { Link } from 'react-router-dom'
import { useState, type ReactNode } from 'react'
import { statuses } from '../../design/semantic'
import { replay } from '../../stores/replayStore'
import { mock } from '../../core/transport'
import type { Source, RunStatus, RunPhase } from '../../domain/types'
/** 可聚焦说明。
 * @param p 触发器与提示
 * @returns 提示浮层
 */
export function Tip(p: { text: string; children: ReactNode }) {
  return (
    <T.Root>
      <T.Trigger asChild>{p.children}</T.Trigger>
      <T.Portal>
        <T.Content className="popup" sideOffset={6}>
          {p.text}
        </T.Content>
      </T.Portal>
    </T.Root>
  )
}
/** 数据来源不可省略。
 * @param p 真实传输来源
 * @returns 来源徽标
 */
export function SourceBadge({ source }: { source?: Source }) {
  const pos = replay((x) => x.pos),
    v = pos ? 'replay' : (source ?? (mock ? 'mock' : 'offline'))
  return (
    <span
      tabIndex={0}
      title={
        {
          mock: '演示数据，基于 evalops_v1 夹具改写，不代表真实效果',
          offline: '离线确定性管线',
          live: '真实模型调用',
          replay: '离线回放 · 0 Token',
        }[v]
      }
      className={'source ' + { mock: '', offline: 'exec', live: 'success', replay: 'plan' }[v]}
    >
      {v.toUpperCase()}
    </span>
  )
}
/** 复制全值并反馈。
 * @param value 原始文本
 * @param label 类型
 * @returns 复制任务
 */
export async function copy(value: string, label = '') {
  try {
    await navigator.clipboard.writeText(value)
    toast.success('已复制 ' + label)
  } catch {
    toast.error('剪贴板不可用，请手动复制')
  }
}
/** 提供完整值与缩写。
 * @param p 标识和类型
 * @returns 复制按钮
 */
export function Id({ v, hash = false }: { v: string; hash?: boolean }) {
  return (
    <Tip text={v}>
      <button
        className="ghost mono inline-flex! min-h-0! p-0!"
        onClick={(e) => {
          e.stopPropagation()
          void copy(v, hash ? 'SHA-256' : 'ID')
        }}
      >
        {hash ? v.slice(0, 6) + '…' + v.slice(-5) : v}
        <Copy className="size-3!" />
      </button>
    </Tip>
  )
}
/** 生命周期及当前阶段。
 * @param p 状态和阶段
 * @returns 文本标签
 */
export function Status({ status, phase }: { status: RunStatus; phase?: RunPhase }) {
  const [name, c, I] = statuses[status]
  return (
    <span aria-live="polite" className={'pill ' + c} title={status}>
      <I />
      {name}
      {status === 'running' && phase ? ' · ' + phase : ''}
    </span>
  )
}
/** 带焦点陷阱的对话框。
 * @param p 标题和内容
 * @returns 模态框
 */
export function Modal(p: { title: string; close: () => void; children: ReactNode }) {
  return (
    <D.Root open onOpenChange={(v) => !v && p.close()}>
      <D.Portal>
        <D.Overlay className="overlay" />
        <D.Content className="dialog stack" aria-describedby={undefined}>
          <div className="between">
            <D.Title>{p.title}</D.Title>
            <D.Close aria-label="关闭" className="icon">
              <X />
            </D.Close>
          </div>
          {p.children}
        </D.Content>
      </D.Portal>
    </D.Root>
  )
}
/** 统一空态与错误恢复。
 * @param p 提示和恢复操作
 * @returns 反馈面板
 */
export function Empty({
  text = '尚无数据',
  action,
  label = '重试',
}: {
  text?: string
  action?: () => void
  label?: string
}) {
  return (
    <div className="empty stack">
      <Inbox />
      {text}
      {action ? (
        <button onClick={action}>{label}</button>
      ) : (
        <Link className="btn" to="/runs">
          返回运行 <ArrowRight />
        </Link>
      )}
    </div>
  )
}
/** 异步查询边界。
 * @param p 查询与正常内容
 * @returns 加载及重试状态
 */
export function Load({
  q,
  children,
}: {
  q: { isPending: boolean; error: Error | null; refetch: () => unknown }
  children: ReactNode
}) {
  return q.error ? (
    <Empty text={q.error.message} action={() => q.refetch()} />
  ) : q.isPending ? (
    <div aria-label="加载中" className="stack pad">
      {[1, 2, 3, 4, 5].map((i) => (
        <div key={i} className="skeleton" />
      ))}
    </div>
  ) : (
    children
  )
}
/** 标记不可信文本，始终由 React 转义。
 * @param p 受隔离的内容
 * @returns 隔离区域
 */
export function Untrusted({ children }: { children: ReactNode }) {
  return (
    <div className="isolateText">
      <small className="untrusted">不可信数据 · 已隔离</small>
      {children}
    </div>
  )
}

/** 展示订正后的审批状态，保留原值供悬浮核验。
 * @param p 审批状态码
 * @returns 中文标签
 */
export function ApprovalStatus({
  value,
}: {
  value: import('../../domain/types').ApprovalRequest['status']
}) {
  const names = {
    pending: '待审批',
    approved: '已批准',
    rejected: '已拒绝',
    expired: '已过期',
    superseded: '已作废',
    consumed: '已消费',
  }
  return (
    <span title={value} className={'pill ' + (value === 'pending' ? 'signal' : 'muted')}>
      {names[value]}
    </span>
  )
}
/** 复用桌面模态框确认不可撤销的操作。弹窗只在触发后挂载，阻止二次点击重复派发。
 * @param p 触发按钮属性、说明与已绑定目标的异步操作
 * @returns 操作入口及确认弹窗
 */
export function ConfirmModal({
  title,
  description,
  action,
  confirmAction,
  ...trigger
}: Omit<import('react').ButtonHTMLAttributes<HTMLButtonElement>, 'onClick'> & {
  title: string
  description: string
  action: string
  confirmAction: () => Promise<void>
}) {
  const [open, set] = useState(false),
    [busy, lock] = useState(false)
  async function accept() {
    if (busy || trigger.disabled || replay.getState().pos) return
    lock(true)
    try {
      await confirmAction()
      set(false)
    } catch (e) {
      toast.error(String(e))
    } finally {
      lock(false)
    }
  }
  return (
    <>
      <button {...trigger} onClick={() => set(true)} />
      {open && (
        <Modal title={title} close={() => !busy && set(false)}>
          <p className="sub">{description}</p>
          <div className="row justify-end">
            <button disabled={busy} onClick={() => set(false)}>
              取消
            </button>
            <button
              className="dangerAction"
              disabled={busy || trigger.disabled}
              onClick={() => void accept()}
            >
              {action}
            </button>
          </div>
        </Modal>
      )}
    </>
  )
}
