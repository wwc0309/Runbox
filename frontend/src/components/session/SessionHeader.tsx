/** 会话标题与聚焦轮用量、文件、Trace 入口。 */
import { Link } from 'react-router-dom'
import { PanelLeft, PanelRight, Folder, ChartNoAxesGantt } from 'lucide-react'
import { workspace, useFocusedTurnView } from '../../stores/sessionStore'
import { ui } from '../../stores/uiStore'
import { PhaseRail, RunUsage } from '../run/RunHeader'
import { Id, Status } from '../ui/common'

/** 将当前轮缓存统计与会话总量并列，跳转始终携带来源。
 * @returns 会话工具栏
 */
export default function SessionHeader() {
  const s = workspace((x) => x.session),
    run = useFocusedTurnView()
  const t = s.turns.find((x) => x.run_id === run.run_id)
  const back = '?from_session=' + encodeURIComponent(s.session_id)
  const base = '/runs/' + encodeURIComponent(run.run_id)
  return (
    <header className="sessionHeader rule">
      <div className="between">
        <button
          className="icon"
          aria-label="切换会话边栏"
          onClick={() => ui.setState((x) => ({ left: !x.left }))}
        >
          <PanelLeft />
        </button>
        <div className="row grow min-w-0">
          <h2 className="truncate">{s.title}</h2>
          <div className="row sessionPath">
            <Id v={s.session_id} />
            <small className="truncate pill" title={s.workspace_path}>
              {s.workspace_path}
            </small>
          </div>
        </div>

        {t && (
          <>
            <Link className="btn" to={base + '/files' + back}>
              <Folder />
              工作区
            </Link>
            <Link className="btn" to={base + '/trace' + back}>
              <ChartNoAxesGantt />
              Trace
            </Link>
          </>
        )}
        <button
          className="icon"
          aria-label="切换检查器"
          onClick={() => ui.setState((x) => ({ right: !x.right }))}
        >
          <PanelRight />
        </button>
      </div>
      {t && (
        <>
          <div className="between sessionMetrics">
            <div className="row turnIdentity">
              <b>Turn #{t.turn_index}</b>
              <Id v={run.run_id} />
              {t.clarification?.status === 'pending' && run.source !== 'replay' ? (
                <span className="pill plan">待澄清</span>
              ) : (
                <Status {...run} />
              )}
            </div>
            <PhaseRail />
            <div className="row">
              <RunUsage total={s.total_usage} />
            </div>
          </div>
        </>
      )}
    </header>
  )
}
