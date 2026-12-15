/** 会话主路由。每轮复用原有检查器、时间线和离线回放。 */
import { useEffect, useState, lazy, Suspense } from 'react'
import { Navigate, useNavigate, useParams } from 'react-router-dom'
import { MotionConfig } from 'motion/react'
import { PanelGroup, Panel, PanelResizeHandle } from 'react-resizable-panels'
import { ChartNoAxesGantt, ChevronUp, X } from 'lucide-react'
import { toast } from 'sonner'
import { ui, prefs } from '../stores/uiStore'
import { workspace, newSession, useSessions, useFocusedTurnView } from '../stores/sessionStore'
import { Empty, Load } from '../components/ui/common'
import SessionSidebar from '../components/session/SessionSidebar'
import SessionHeader from '../components/session/SessionHeader'
import SessionStream from '../components/session/SessionStream'
import PromptComposer from '../components/session/PromptComposer'
import Inspector from '../components/inspector/Inspector'
import '../styles/session.css'
const ReplayBar = lazy(() => import('../components/trace/ReplayBar'))
function Recent() {
  const q = useSessions(),
    go = useNavigate()
  return (
    <Load q={q}>
      {q.data?.length ? (
        <Navigate replace to={'/sessions/' + q.data[0]!.session_id} />
      ) : (
        <Empty
          text="建立第一段评测会话"
          label="新建会话"
          action={() =>
            void newSession()
              .then(go)
              .catch((e) => toast.error(String(e)))
          }
        />
      )}
    </Load>
  )
}
function Workspace() {
  const { left, right, drawer } = ui(),
    [wide, set] = useState(innerWidth >= 1280),
    reduce = prefs((x) => x.reduce)
  const turn = workspace((x) => x.session.turns.find((t) => t.run_id === x.focusedTurnId)),
    s = useFocusedTurnView()
  useEffect(() => {
    const resize = () => {
      const next = innerWidth >= 1280
      if (wide !== next) {
        set(next)
        ui.setState({ right: next })
      }
    }
    window.addEventListener('resize', resize)
    return () => window.removeEventListener('resize', resize)
  }, [wide])
  const detail = (
    <div className="sessionInspector">
      <div className="between rule px-3 py-2">
        <b>检查器 · Turn #{turn?.turn_index}</b>
        <code>{s.run_id}</code>
        {!wide && (
          <button className="icon" aria-label="关闭检查器" onClick={() => ui.setState({ right: false })}>
            <X />
          </button>
        )}
      </div>
      <div className="grow min-h-0">
        <Inspector key={s.run_id} />
      </div>
    </div>
  )
  return (
    <MotionConfig reducedMotion={reduce ? 'always' : 'user'}>
      <div className="sessionPage">
        <div className="grow min-h-0 relative">
          <PanelGroup direction="horizontal" autoSaveId={'session-' + left + right + wide}>
            {left && (
              <>
                <Panel order={1} id="sessions" defaultSize={19} minSize={17} maxSize={29}>
                  <SessionSidebar />
                </Panel>
                <PanelResizeHandle className="handle" />
              </>
            )}
            <Panel order={2} id="conversation" minSize={43} className="sessionCenter">
              <SessionHeader />
              <SessionStream />
              <PromptComposer />
            </Panel>
            {wide && right && turn && (
              <>
                <PanelResizeHandle className="handle" />
                <Panel order={3} id="inspector" defaultSize={29} minSize={24} maxSize={37}>
                  {detail}
                </Panel>
              </>
            )}
          </PanelGroup>
          {!wide && right && turn && <div className="inspectorOverlay">{detail}</div>}
        </div>
        {turn && (
          <div className="traceDrawer" style={{ height: drawer ? 240 : 36 }}>
            <button
              className="ghost w-full justify-start! px-4!"
              aria-expanded={drawer}
              onClick={() => ui.setState({ drawer: !drawer })}
            >
              <ChartNoAxesGantt />
              Trace · Turn #{turn.turn_index} · {s.run_id} · {s.spans.length} Spans
              <span className="grow" />
              回放
              <ChevronUp />
            </button>
            {drawer && (
              <Suspense>
                <ReplayBar key={turn.run_id} mini />
              </Suspense>
            )}
          </div>
        )}
      </div>
    </MotionConfig>
  )
}
/** 无编号时解析最近活跃会话。
 * @returns 会话工作台
 */
export default function SessionPage() {
  const { sessionId } = useParams()
  return sessionId ? <Workspace key={sessionId} /> : <Recent />
}
