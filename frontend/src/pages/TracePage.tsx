/** 可缩放、可平移的分层执行瀑布与单 Span 检查器。 */
import { useState, useRef, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams, Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { Activity, Box, Brain, Workflow, Lock, Shield, Terminal, ChevronDown } from 'lucide-react'
import { scaleLinear } from 'd3-scale'
import { live } from '../stores/runStore'
import { prefs } from '../stores/uiStore'
import { api } from '../core/transport'
import { replay } from '../stores/replayStore'
import { fx } from '../design/motion'
import { duration } from '../lib/format'
import { Facts, Raw } from '../components/ui/Details'
import { spanHint, ttft } from '../lib/observations'
import { Id, Load, Empty } from '../components/ui/common'
import ReplayBar from '../components/trace/ReplayBar'
const map = {
  plan: ['plan', Workflow],
  llm: ['skill', Brain],
  tool: ['workspace', Terminal],
  sandbox: ['exec', Box],
  mcp: ['mcp', Activity],
  approval: ['signal', Lock],
  audit: ['audit', Shield],
} as const
/** 按时间绘制 Span 并高亮当前回放位置。
 * @returns 完整 Trace
 */
export default function TracePage() {
  const s = live((x) => x.s),
    pos = replay((x) => x.pos),
    [params] = useSearchParams()
  const q = useQuery({ queryKey: ['trace', s.run_id], queryFn: () => api.getTrace(s.run_id) })
  const spans = s.spans.length ? s.spans : (q.data ?? []),
    [selected, select] = useState(params.get('span') ?? ''),
    [collapsed, toggle] = useState(false),
    [zoom, set] = useState(1)
  const os = useReducedMotion(),
    reduce = prefs((x) => x.reduce) || os
  const active =
    (pos ? spans.findLast((x) => x.seq <= pos) : spans.find((x) => x.id === selected)) ?? spans[0]
  const ref = useRef<HTMLDivElement>(null),
    drag = useRef(0)
  const scale = scaleLinear()
    .domain([0, Math.max(1, s.elapsed)])
    .range([0, 100])
  useEffect(() => {
    const el = ref.current
    if (!el) return
    function wheel(e: WheelEvent) {
      if (e.ctrlKey) {
        e.preventDefault()
        set((z) => Math.min(10, Math.max(1, z - e.deltaY * 0.01)))
      }
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [q.isPending])
  useEffect(() => {
    ref.current?.querySelector('.selectedSpan')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [active?.id])
  return (
    <div className="page h-full stack">
      <div className="between">
        <h1>
          Trace <small>执行瀑布 · {spans.length} Spans</small>
        </h1>
        <div className="row">
          <small>Ctrl + 滚轮缩放 · 拖动平移</small>
          <button onClick={() => set(Math.max(1, zoom - 1))}>−</button>
          <button onClick={() => set(1)}>{zoom.toFixed(1)}×</button>
          <button onClick={() => set(Math.min(10, zoom + 1))}>+</button>
          <Link
            className="btn"
            to={
              params.has('from_session')
                ? '/sessions/' + encodeURIComponent(params.get('from_session')!) + '?turn=' + s.run_id
                : '/runs/' + s.run_id
            }
          >
            {params.has('from_session') ? '返回会话' : '返回工作台'}
          </Link>
        </div>
      </div>
      <Load q={q}>
        {active ? (
          <div className="grid grid-cols-[minmax(0,1fr)_300px] gap-4 grow min-h-0">
            <div className="card flex flex-col min-h-0">
              <div className="pad row">
                <button onClick={() => toggle(!collapsed)}>
                  <ChevronDown />
                  {collapsed ? '展开' : '折叠'} Span 树
                </button>
                <div className="grow relative h-9 bg-[var(--t)]">
                  {spans.map((x, i) => (
                    <button
                      key={x.id}
                      onClick={() => select(x.id)}
                      aria-label={'定位 ' + x.id}
                      className="absolute spanBar"
                      style={{
                        background: 'var(--' + map[x.kind][0] + ')',
                        left: scale(x.start) + '%',
                        width: scale((x.end ?? s.elapsed) - x.start) + '%',
                        top: (i % 4) * 8,
                      }}
                    />
                  ))}
                </div>
              </div>
              <div
                className="scroll"
                ref={ref}
                onPointerDown={(e) => {
                  if (!(e.target as HTMLElement).closest('button')) {
                    e.currentTarget.setPointerCapture(e.pointerId)
                    drag.current = e.clientX + e.currentTarget.scrollLeft
                  }
                }}
                onPointerMove={(e) => {
                  if (e.currentTarget.hasPointerCapture(e.pointerId))
                    e.currentTarget.scrollLeft = drag.current - e.clientX
                }}
              >
                <div style={{ width: zoom * 100 + '%' }}>
                  <div className="flex justify-between ml-[278px] sub px-2">
                    {scale.ticks(6).map((n) => (
                      <code key={n}>{duration(n)}</code>
                    ))}
                  </div>
                  {spans
                    .filter((x) => !collapsed || !x.parent)
                    .map((x, i) => {
                      const [color, I] = map[x.kind],
                        end = x.end ?? s.elapsed
                      return (
                        <div
                          key={x.id}
                          className={'row rule ' + (active === x ? 'selectedSpan chosen' : '')}
                        >
                          <button
                            className={
                              'sticky left-0 z-10 bg-[var(--s)]! ghost w-[272px] justify-start! ' + color
                            }
                            onClick={() => select(x.id)}
                          >
                            <I />
                            <span className="truncate">
                              {x.parent ? '└ ' : ''}
                              {x.name}
                            </span>
                            <small className="truncate ml-auto" title={spanHint(x)}>
                              {spanHint(x)}
                            </small>
                          </button>
                          <div className="grow relative h-5">
                            <motion.button
                              initial={{ scaleX: reduce ? 1 : 0, opacity: 0 }}
                              animate={{ scaleX: 1, opacity: 1 }}
                              transition={
                                reduce
                                  ? fx.fade
                                  : { ...fx.panel, delay: (Math.min(i, 30) * fx.flip) / 2000 }
                              }
                              className="spanBar absolute"
                              style={{
                                transformOrigin: 'left',
                                left: scale(x.start) + '%',
                                width: scale(end - x.start) + '%',
                                background: 'var(--' + color + ')',
                              }}
                              aria-label={x.id}
                              title={duration(end - x.start)}
                              onClick={() => select(x.id)}
                            />
                          </div>
                        </div>
                      )
                    })}
                </div>
              </div>
            </div>
            <section className="card pad stack scroll">
              <div className="between">
                <h3>Span 详情</h3>
              </div>
              <b>{active.name}</b>
              <Id v={active.id} />
              <Facts
                items={[
                  ['父节点', active.parent ?? '根节点'],
                  ['耗时', duration((active.end ?? s.elapsed) - active.start)],
                  [
                    '状态',
                    active.attrs.status ??
                      (active.attrs.error_code ? '失败' : active.end == null ? '运行中' : '已完成'),
                  ],
                  [
                    '首字延迟',
                    active.kind === 'llm'
                      ? active.attrs.ttft_observed === false
                        ? '非流式（未观测首字延迟）'
                        : ttft(active.attrs.ttft_ms ?? active.attrs.ttft)
                      : null,
                  ],
                  ['输入 Token', active.attrs.input_tokens],
                  ['缓存 Token', active.attrs.cached_tokens],
                  ['输出 Token', active.attrs.output_tokens],
                  [
                    '推理 Token',
                    active.kind === 'llm' ? (active.attrs.reasoning_tokens ?? '供应商未单列') : null,
                  ],
                  ['总 Token', active.attrs.total_tokens],
                  ['目标', active.attrs.path],
                  ['审计', active.attrs.verdict],
                  ['错误码', active.attrs.error_code],
                  [
                    '失败来源',
                    active.attrs.failure_origin === 'query'
                      ? '状态查询失败'
                      : active.attrs.failure_origin === 'execution'
                        ? '执行阶段失败'
                        : null,
                  ],
                  ['退出码', active.attrs.oom_evidence === 'suspected' ? null : active.attrs.exit_code],
                ]}
              />
              {active.attrs.oom_evidence === 'suspected' && (
                <div className="signal">退出码 137 · 疑似 OOM（无独立 cgroup 证实）</div>
              )}
              <Raw label="原始属性 attrs JSON" value={active.attrs} />
            </section>
          </div>
        ) : (
          <Empty text="尚无可用 Span" />
        )}
      </Load>
      <div className="card">
        <ReplayBar />
      </div>
    </div>
  )
}
