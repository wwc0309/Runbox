/** 可调三栏工作区与底部回放抽屉。 */
import { PanelGroup, Panel, PanelResizeHandle } from 'react-resizable-panels'
import { PanelLeft, PanelRight, ChartNoAxesGantt, ChevronUp } from 'lucide-react'
import { useEffect, useState, lazy, Suspense, useRef } from 'react'
import { MotionConfig, useReducedMotion, animate } from 'motion/react'
import { fx } from '../design/motion'
import { ui, prefs } from '../stores/uiStore'
import { useView } from '../stores/runStore'
import { num } from '../lib/format'
import Header from '../components/run/RunHeader'
import Plan from '../components/plan/PlanBoard'
import Timeline from '../components/timeline/Timeline'
import Inspector from '../components/inspector/Inspector'
const Mini = lazy(() => import('../components/trace/ReplayBar'))
/** 压缩仅减少上下文占用，绝不回减已计费的累计 Token。 */
function ContextNumber({ value, reduce }: { value: number; reduce: boolean }) {
  const node = useRef<HTMLElement>(null),
    prior = useRef(value)
  useEffect(() => {
    const from = prior.current
    prior.current = value
    if (reduce || from <= value) {
      if (node.current) node.current.textContent = num(value)
      return
    }
    const animation = animate(from, value, {
      ...fx.panel,
      onUpdate: (n) => {
        if (node.current) node.current.textContent = num(Math.round(n))
      },
    })
    return () => animation.stop()
  }, [value, reduce])
  return (
    <span className="sub">
      上下文 <code ref={node} />
    </span>
  )
}
/** 三栏布局随窗口收缩为覆盖式抽屉。
 * @returns 运行工作台
 */
export default function RunPage() {
  const { left, right, drawer } = ui(),
    s = useView(),
    [wide, set] = useState(innerWidth >= 1280),
    reduce = prefs((x) => x.reduce),
    os = useReducedMotion()
  useEffect(() => {
    const resize = () => {
      set(innerWidth >= 1280)
      ui.setState({ right: innerWidth >= 1280 })
    }
    window.addEventListener('resize', resize)
    return () => window.removeEventListener('resize', resize)
  }, [])
  return (
    <MotionConfig reducedMotion={reduce ? 'always' : 'user'}>
      <div className="flex flex-col h-full">
        <Header />
        <div className="relative min-h-0 grow">
          <PanelGroup direction="horizontal" autoSaveId={'runbox-layout-' + left + right + wide}>
            {left && (
              <>
                <Panel
                  id="plan"
                  order={1}
                  defaultSize={21}
                  minSize={17}
                  maxSize={32}
                  className="bg-[var(--s)]"
                >
                  <Plan />
                </Panel>
                <PanelResizeHandle className="handle" />
              </>
            )}
            <Panel id="events" order={2} minSize={32} className="flex flex-col">
              <div className="between pad">
                <button
                  className="icon"
                  aria-label="切换计划"
                  onClick={() => ui.setState({ left: !left })}
                >
                  <PanelLeft />
                </button>
                <h3 className="grow">执行时间线</h3>
                <ContextNumber value={s.context} reduce={!!os || reduce} />
                <button
                  className="icon"
                  aria-label="切换检查器"
                  onClick={() => ui.setState({ right: !right })}
                >
                  <PanelRight />
                </button>
              </div>
              <Timeline />
            </Panel>
            {wide && right && (
              <>
                <PanelResizeHandle className="handle" />
                <Panel order={3} id="inspector" defaultSize={31} minSize={26} maxSize={46}>
                  <Inspector />
                </Panel>
              </>
            )}
          </PanelGroup>
          {!wide && right && (
            <div className="absolute z-20 inset-y-0 right-0 w-[420px] card">
              <button className="absolute right-1 top-1" onClick={() => ui.setState({ right: false })}>
                关闭
              </button>
              <Inspector />
            </div>
          )}
        </div>
        <div className="traceDrawer" style={{ height: drawer ? 240 : 36 }}>
          <button
            className="ghost w-full justify-start! px-4!"
            onClick={() => ui.setState({ drawer: !drawer })}
          >
            <ChartNoAxesGantt />
            Trace · {s.spans.length} Spans <span className="grow" />
            回放 <ChevronUp />
          </button>
          {drawer && (
            <Suspense>
              <Mini mini />
            </Suspense>
          )}
        </div>
      </div>
    </MotionConfig>
  )
}
