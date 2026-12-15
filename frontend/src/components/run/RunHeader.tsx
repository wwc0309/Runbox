/** 运行顶栏、用量与阶段状态转换。 */
import { useState, useEffect } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { ArrowLeft, Ellipsis, RotateCcw, Square, Folder, ChartNoAxesGantt } from 'lucide-react'
import * as Menu from '@radix-ui/react-dropdown-menu'
import { prefs } from '../../stores/uiStore'
import { api } from '../../core/transport'
import { fx } from '../../design/motion'
import { useView } from '../../stores/runStore'
import { cache, terminal } from '../../core/reducer/selectors'
import { ConfirmModal, Id, Status, Tip, copy } from '../ui/common'
import { duration, num, pct, reasoning } from '../../lib/format'
import type { RunPhase } from '../../domain/types'
const phases: RunPhase[] = ['plan', 'execute', 'audit', 'verify', 'approval', 'done']
/** 阶段光轨指示当前图节点，审批优先呼吸。
 * @returns 阶段导航
 */
export function PhaseRail() {
  const s = useView(),
    reduce = prefs((x) => x.reduce),
    os = useReducedMotion()
  return (
    <div className="phases row">
      {phases.map((k, i) => (
        <span
          key={k}
          className={
            'relative capitalize ' +
            (k === s.phase
              ? k === 'approval'
                ? 'signal'
                : k === 'execute'
                  ? 'exec'
                  : k === 'done'
                    ? 'verify'
                    : k
              : 'muted')
          }
        >
          {k === s.phase && (
            <motion.i
              layoutId="phase"
              transition={reduce || os ? fx.fade : fx.panel}
              className={
                s.status === 'pending_approval' ? 'breath' : s.status === 'running' ? 'sweep' : ''
              }
            />
          )}
          <em title={k}>{i + 1}</em> <strong>{k}</strong>
        </span>
      ))}
    </div>
  )
}
function Clock() {
  const s = useView(),
    [now, set] = useState(Date.now())
  useEffect(() => {
    const t = setInterval(() => set(Date.now()), 500)
    return () => clearInterval(t)
  }, [])
  return (
    <code>
      {duration(
        !terminal(s.status) && s.source !== 'replay'
          ? Math.max(s.elapsed, now - Date.parse(s.events[0]!.ts))
          : s.elapsed,
      )}
    </code>
  )
}
/** 用量透明显示并冻结回放写操作。
 * @returns 运行顶栏
 */
export default function RunHeader() {
  const s = useView(),
    go = useNavigate(),
    [params] = useSearchParams(),
    from = params.get('from_session'),
    back = from ? '?from_session=' + encodeURIComponent(from) : '',
    base = '/runs/' + s.run_id
  return (
    <div className="stack pad rule gap-3!">
      <div className="between">
        <div className="row grow">
          <Link
            className="btn"
            aria-label={from ? '返回会话' : '返回运行'}
            to={
              from
                ? '/sessions/' + encodeURIComponent(from) + '?turn=' + encodeURIComponent(s.run_id)
                : '/runs'
            }
          >
            <ArrowLeft />
          </Link>
          <h2 className="truncate">{s.goal}</h2>
          <Id v={s.run_id} />
          <Status {...s} />
        </div>
        <Link className="btn" to={base + '/files' + back}>
          <Folder />
          工作区
        </Link>
        <Link className="btn" to={base + '/trace' + back}>
          <ChartNoAxesGantt />
          Trace
        </Link>
        {terminal(s.status) ? (
          <button
            disabled={s.source === 'replay'}
            onClick={async () => go('/runs/' + (await api.retryRun(s.run_id)).run_id)}
          >
            <RotateCcw />
            重试
          </button>
        ) : (
          <ConfirmModal
            key={s.run_id}
            disabled={s.source === 'replay'}
            title="取消运行？"
            description={'将停止 ' + s.run_id + ' 并冻结未执行的审批。'}
            action="确认取消"
            confirmAction={() => api.cancelRun(s.run_id)}
          >
            <Square />
            取消
          </ConfirmModal>
        )}
        <Menu.Root>
          <Menu.Trigger aria-label="更多菜单">
            <Ellipsis />
          </Menu.Trigger>
          <Menu.Portal>
            <Menu.Content className="popup">
              <Menu.Item onSelect={() => copy(location.href, '链接')}>复制链接</Menu.Item>
              <Menu.Item
                onSelect={() => {
                  const a = document.createElement('a')
                  a.href = URL.createObjectURL(
                    new Blob([JSON.stringify(s.events, null, 2)], { type: 'application/json' }),
                  )
                  a.download = s.run_id + '.json'
                  a.click()
                  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
                }}
              >
                导出事件 JSON
              </Menu.Item>
            </Menu.Content>
          </Menu.Portal>
        </Menu.Root>
      </div>
      <div className="between">
        <PhaseRail />
        <div className="row gap-4!">
          <RunUsage /> <Clock />
        </div>
      </div>
    </div>
  )
}
/** 运行与会话共用的缓存环和调用预算条。
 * @param props 会话累计用量，可省略
 * @returns 当前运行的缓存与调用明细
 */
export function RunUsage({ total }: { total?: import('../../domain/types').Usage }) {
  const s = useView(),
    u = s.usage,
    ratio = cache(u)
  return (
    <>
      {' '}
      <Tip
        text={
          '输入 ' +
          num(u.input_tokens) +
          ' · 输出 ' +
          num(u.output_tokens) +
          '\n缓存 ' +
          num(u.cached_tokens) +
          ' · 推理 ' +
          reasoning(u.reasoning_tokens) +
          (total
            ? '\n会话累计 · 输入 ' +
              num(total.input_tokens) +
              ' · 输出 ' +
              num(total.output_tokens) +
              ' · 缓存 ' +
              num(total.cached_tokens) +
              ' · 推理 ' +
              reasoning(total.reasoning_tokens)
            : '')
        }
      >
        <div tabIndex={0} className="row">
          <div
            className="ring"
            style={{ background: 'conic-gradient(var(--verify) ' + pct(ratio) + ',var(--b) 0)' }}
          >
            <span>{total ? '' : pct(ratio)}</span>
          </div>
          {total ? (
            <small className="usageText">
              缓存 {pct(ratio)} · 本轮 {num(u.total_tokens)} / 累计 {num(total.total_tokens)} tok ·{' '}
              {s.steps}/{s.config.max_calls}
            </small>
          ) : (
            <div>
              <code>{num(u.total_tokens)}</code>
              <small className="block">总 Token</small>
            </div>
          )}
        </div>
      </Tip>
      {!total && (
        <div>
          <code>
            {s.steps} / {s.config.max_calls}
          </code>
          <div className="track plan w-16">
            <i style={{ width: pct(s.steps / s.config.max_calls) }} />
          </div>
        </div>
      )}
    </>
  )
}
