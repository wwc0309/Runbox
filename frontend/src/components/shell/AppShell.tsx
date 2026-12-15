/** 桌面导航、全局命令和工作区订阅边界。 */
import { useEffect, lazy, Suspense } from 'react'
import { Link, NavLink, useMatch, useNavigate, useLocation } from 'react-router-dom'
import {
  MessageSquare,
  Layers3,
  Settings2,
  ShieldCheck,
  Database,
  SunMoon,
  Search,
  Keyboard,
  ChevronRight,
  Radio,
} from 'lucide-react'
import Router from '../../router'
import { ui, toggle } from '../../stores/uiStore'
import { live, useRunStream, useApprovals } from '../../stores/runStore'
import { replay, leave } from '../../stores/replayStore'
import { Modal, Load, SourceBadge } from '../ui/common'
import { workspace, useSessionWorkspace } from '../../stores/sessionStore'
const Commands = lazy(() => import('./Commands'))
const nav = [
  ['sessions', '会话', MessageSquare],
  ['runs', '运行', Layers3],
  ['approvals', '审批', ShieldCheck],
  ['registry', '实验台账', Database],
  ['settings', '设置', Settings2],
] as const
const open = (dialog: string) => ui.setState({ dialog })
/** 按运行或会话路由订阅事件，跨页释放。
 * @returns 工作台外壳
 */
export default function AppShell() {
  const match = useMatch('/runs/:runId/*'),
    id = match?.params.runId ?? '',
    q = useRunStream(id),
    sid = useMatch('/sessions/:sessionId')?.params.sessionId ?? '',
    navTo = useNavigate(),
    loc = useLocation()
  const sessionQuery = useSessionWorkspace(sid, new URLSearchParams(loc.search).get('turn') ?? '')
  const sessionReady = workspace((x) => x.session.session_id === sid)
  const { dialog, connection } = ui(),
    pos = replay((x) => x.pos),
    ready = live((x) => x.s.run_id === id)
  const current = live((x) => x.s),
    sessionSource = workspace((x) => x.session.source)
  const source = sid && !current.run_id ? sessionSource : current.source
  const count = useApprovals().data?.filter((a) => a.status === 'pending').length ?? 0
  useEffect(() => {
    let g = 0
    function handler(e: KeyboardEvent) {
      const k = e.key.toLowerCase()
      if ((e.ctrlKey || e.metaKey) && k === 'k') {
        e.preventDefault()
        open('命令')
        return
      }
      if (
        document.querySelector('[role=dialog]') ||
        (e.target as HTMLElement)?.closest('input,select,textarea,[contenteditable]')
      )
        return
      if (k === 'g') g = Date.now()
      if (k === 'a' && Date.now() - g < 1000) navTo('/approvals')
      if (k === 's' && Date.now() - g < 1000) navTo('/sessions')
      if (k === '?') open('快捷键')
      if ((id || sid) && k === '[') ui.setState((x) => ({ left: !x.left }))
      if ((id || sid) && k === ']') ui.setState((x) => ({ right: !x.right }))
      if (
        (id || (sid && live.getState().s.lastSeq)) &&
        k === ' ' &&
        !(e.target as HTMLElement).closest('button,a,summary')
      ) {
        e.preventDefault()
        replay.setState((x) => ({ playing: !x.playing, pos: x.pos || 1 }))
        ui.setState({ drawer: true })
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [id, sid, navTo])
  const label = nav.find(([k]) => loc.pathname.startsWith('/' + k))?.[1]
  return (
    <>
      <nav className="rail stack">
        <div className="brand">
          <img width={28} height={28} alt="" src="/runbox.svg" />
          Runbox
        </div>
        {nav.slice(0, 4).map(([k, t, I]) => (
          <NavLink key={k} to={'/' + k} aria-label={t}>
            <I />
            {t}
            {k === 'approvals' && count > 0 && <i>{count}</i>}
          </NavLink>
        ))}
        <div className="grow" />
        <NavLink to="/settings">
          <Settings2 />
          设置
        </NavLink>
        <button className="ghost" onClick={toggle} aria-label="切换主题">
          <SunMoon />
          切换主题
        </button>
        <div className="row px-3 py-2">
          <Radio
            className={connection === 'open' ? 'success' : connection === 'closed' ? 'danger' : 'signal'}
          />
          <span className="ml-2 whitespace-nowrap">
            {{ open: '已连接', closed: '断开', reconnecting: '重连中' }[connection]}
          </span>
        </div>
      </nav>
      <main className="ml-14 h-screen flex flex-col">
        <header className="top">
          <b>Runbox</b>
          <ChevronRight className="muted" />
          <Link to={'/' + loc.pathname.split('/')[1]} className="sub">
            {label}
          </Link>
          {sid && (
            <>
              <ChevronRight className="muted" />
              <span className="mono">{sid}</span>
            </>
          )}
          {id && (
            <>
              <ChevronRight className="muted" />
              <Link to={'/runs/' + id} className="mono">
                {id}
              </Link>
            </>
          )}
          <div className="grow" />
          <button className="ghost" onClick={() => open('命令')}>
            <Search />
            搜索或执行命令 <kbd>Ctrl K</kbd>
          </button>
          <button className="icon" onClick={() => open('快捷键')} aria-label="快捷键">
            <Keyboard />
          </button>
          <SourceBadge source={id || sid ? source : undefined} />
        </header>
        {!!pos && (
          <div className="between plan px-5 py-1 bg-[var(--plan-bg)]">
            离线回放 · 0 Token<button onClick={leave}>退出回放</button>
          </div>
        )}
        {connection === 'reconnecting' && (
          <div className="signal px-5">
            {sid
              ? '正在从会话事件 #' + workspace.getState().session.lastSeq + ' 重建…'
              : '正在从事件 #' + live.getState().s.lastSeq + ' 重建…'}
          </div>
        )}
        <div className="grow scroll">
          {sid ? (
            <Load q={sessionQuery}>{sessionReady ? <Router /> : <div className="skeleton" />}</Load>
          ) : id ? (
            <Load q={q}>{ready ? <Router /> : <div className="skeleton" />}</Load>
          ) : (
            <Router />
          )}
        </div>
      </main>
      {dialog === '快捷键' ? (
        <Modal title="快捷键" close={() => open('')}>
          {[
            'Ctrl / ⌘ K · 搜索命令',
            'J / K · 下移 / 上移事件',
            'Enter · 展开或收起',
            '[ / ] · 切换左右栏',
            'Space · 播放或暂停回放',
            'G A · 审批中心',
            'G S · 会话工作台',
            '? · 快捷键',
          ].map((x) => (
            <div key={x}>{x}</div>
          ))}
        </Modal>
      ) : (
        dialog && (
          <Suspense>
            <Commands />
          </Suspense>
        )
      )}
    </>
  )
}
