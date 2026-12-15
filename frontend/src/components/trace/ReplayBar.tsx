/** 回放控制与小型瀑布共用运行内的同一事件游标。 */
import { useEffect } from 'react'
import { Play, Pause, SkipBack, SkipForward } from 'lucide-react'
import { live } from '../../stores/runStore'
import { replay } from '../../stores/replayStore'
import { ui } from '../../stores/uiStore'
import { duration } from '../../lib/format'
/** 单步定位，清空未来的检查器选区。
 * @param pos 事件序号
 * @returns 无返回值
 */
export function seek(pos: number) {
  replay.setState({ pos: Math.max(1, Math.min(live.getState().s.lastSeq, pos)), playing: false })
  ui.setState({ selected: 0, file: '', tab: '详情' })
}
/** 根据事件时间差播放，事件游标同步所有投影视图。
 * @param p 是否显示迷你瀑布
 * @returns 回放控制栏
 */
export default function ReplayBar({ mini = false }: { mini?: boolean }) {
  const s = live((x) => x.s),
    { pos, playing, speed } = replay(),
    max = s.lastSeq
  const i = pos || max,
    elapsed = Math.max(s.elapsed, 1),
    active = s.spans.findLast((x) => x.seq <= i)
  useEffect(() => {
    if (!playing) return
    if (pos >= max) {
      replay.setState({ playing: false })
      return
    }
    const next = s.events[pos]!,
      prev = s.events[pos - 1] ?? next
    const t = setTimeout(
      () => {
        ui.setState({ selected: 0 })
        replay.setState({ pos: pos + 1 })
      },
      Math.max(16, Math.min(1200, Date.parse(next.ts) - Date.parse(prev.ts)) / speed),
    )
    return () => clearTimeout(t)
  }, [playing, pos, speed, max, s.events])
  return (
    <div className="pad stack">
      {mini && (
        <div className="relative h-24 overflow-y-auto">
          {s.spans.map((x) => (
            <button
              key={x.id}
              className={'spanBar ' + (active === x ? 'current' : '')}
              title={x.name + ' ' + duration((x.end ?? elapsed) - x.start)}
              aria-label={x.name}
              style={{
                marginLeft: (x.start / elapsed) * 100 + '%',
                width: (((x.end ?? elapsed) - x.start) / elapsed) * 100 + '%',
                background:
                  'var(--' +
                  {
                    tool: 'workspace',
                    llm: 'skill',
                    approval: 'signal',
                    sandbox: 'exec',
                    plan: 'plan',
                    audit: 'audit',
                    mcp: 'mcp',
                  }[x.kind] +
                  ')',
              }}
              onClick={() => seek(x.seq)}
            />
          ))}
        </div>
      )}
      <div className="row">
        <button aria-label="上一事件" disabled={i === 1} onClick={() => seek(i - 1)}>
          <SkipBack />
        </button>
        <button
          aria-label={playing ? '暂停' : '播放'}
          onClick={() => replay.setState({ pos: i === max ? 1 : i, playing: !playing })}
        >
          {playing ? <Pause /> : <Play />}
        </button>
        <button aria-label="下一事件" disabled={i === max} onClick={() => seek(i + 1)}>
          <SkipForward />
        </button>
        <code>
          {i} / {max}
        </code>
        <div className="relative grow">
          <input
            className="w-full accent-violet-500"
            type="range"
            aria-label="回放进度"
            min={1}
            max={max}
            value={i}
            onChange={(e) => seek(+e.target.value)}
          />
          {s.events.map((e) =>
            e.type === 'approval.requested' ||
            e.type === 'audit.report' ||
            ('ok' in e.payload && e.payload.ok === false) ? (
              <i
                className="absolute bottom-0 h-2 w-px"
                key={e.seq}
                style={{
                  left: (e.seq / max) * 100 + '%',
                  background: e.type.startsWith('audit')
                    ? 'var(--audit)'
                    : e.type.startsWith('approval')
                      ? 'var(--signal)'
                      : 'var(--danger)',
                }}
              />
            ) : null,
          )}
        </div>
        <select
          aria-label="回放倍速"
          value={speed}
          onChange={(e) => replay.setState({ speed: +e.target.value })}
        >
          {[0.5, 1, 2, 4].map((x) => (
            <option key={x} value={x}>
              {x}×
            </option>
          ))}
        </select>
      </div>
    </div>
  )
}
