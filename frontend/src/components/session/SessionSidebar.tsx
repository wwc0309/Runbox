/** 历史会话和共享工作区。文件点击时按产物版本切换到可预览的轮次。 */
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  ChevronUp,
  ChevronDown,
  Plus,
  Search,
  FolderOpen,
  FileText,
  Brain,
  MessageSquare,
} from 'lucide-react'
import { toast } from 'sonner'
import { focusTurn, workspace, newSession, useSessions } from '../../stores/sessionStore'
import { inspect } from '../../stores/uiStore'
import { replay } from '../../stores/replayStore'
import { relative, time } from '../../lib/format'
import { Load, Empty } from '../ui/common'
import PlanBoard from '../plan/PlanBoard'
import type { SessionStatus, ArtifactRef } from '../../domain/types'
const states: Record<SessionStatus, string> = {
  idle: '空闲',
  running: '执行中',
  waiting_clarification: '待澄清',
  pending_approval: '待审批',
  error: '异常',
}
/** 可搜索的会话列表与跨轮记忆视图。
 * @returns 左侧会话栏
 */
export default function SessionSidebar() {
  const q = useSessions(),
    session = workspace((x) => x.session),
    [search, find] = useState(''),
    [collapsed, collapse] = useState(false),
    [plan, show] = useState(false),
    go = useNavigate(),
    pos = replay((x) => x.pos)
  const list =
    q.data?.filter((x) =>
      (x.title + x.session_id).toLowerCase().includes(search.trim().toLowerCase()),
    ) ?? []
  const files = new Map<string, { id: string; f: ArtifactRef }>()
  for (const t of session.turns)
    for (const f of t.run.files)
      if (files.get(f.path)?.f.sha256 !== f.sha256) files.set(f.path, { id: t.run_id, f })
  return (
    <aside className="sessionSidebar" aria-label="会话边栏">
      <div className="p-3 grid gap-3">
        <button
          className="primary"
          disabled={!!pos}
          onClick={() =>
            void newSession()
              .then(go)
              .catch((e) => toast.error(String(e)))
          }
        >
          <Plus />
          新建会话
        </button>
        <label className="sessionSearch">
          <Search />
          <input
            aria-label="搜索会话"
            placeholder="搜索标题或会话 ID"
            value={search}
            onChange={(e) => find(e.target.value)}
          />
        </label>
        <div className="between">
          <b className="row">
            <MessageSquare />
            最近会话
          </b>
          <small>{list.length}</small>
        </div>
      </div>
      <div className="historyList scroll">
        <Load q={q}>
          {list.map((x) => {
            const current = x.session_id === session.session_id,
              item = current ? session : x
            return (
              <Link
                key={x.session_id}
                aria-current={current ? 'page' : undefined}
                className="historyItem"
                to={'/sessions/' + x.session_id}
              >
                <div className="row">
                  <i
                    className={'dot ' + item.status}
                    title={states[item.status]}
                    aria-label={states[item.status]}
                  />
                  <span className="truncate grow">{x.title}</span>
                  <small>{item.turn_count} 轮</small>
                </div>
                <div className="between">
                  <code className="truncate" title={item.workspace_path}>
                    {item.workspace_path}
                  </code>
                  <small title={time(item.updated_at)}>{relative(item.updated_at)}</small>
                </div>
              </Link>
            )
          })}
          {!list.length && <Empty text="未找到会话" action={() => find('')} label="清空搜索" />}
        </Load>
      </div>
      <div className="tabs rule p-2 justify-center">
        {['记忆与产物', '本轮计划'].map((x, i) => (
          <button
            aria-selected={plan === !!i}
            key={x}
            onClick={() => {
              show(!!i)
              collapse(false)
            }}
          >
            {x}
          </button>
        ))}
        <button
          className="icon"
          aria-label={collapsed ? '展开会话资料' : '收起会话资料'}
          aria-expanded={!collapsed}
          onClick={() => collapse(!collapsed)}
        >
          {collapsed ? <ChevronUp /> : <ChevronDown />}
        </button>
      </div>
      <div hidden={collapsed} className="scroll sessionResources">
        {plan ? (
          <PlanBoard />
        ) : (
          <>
            <section className="pad stack rule">
              <div className="between">
                <h3 className="row">
                  <Brain className="plan" />
                  会话记忆
                </h3>
              </div>
              {Object.entries(session.session_memory).map(
                ([k, values]) =>
                  !!values.length && (
                    <div key={k} className="memoryBlock">
                      <small>{k}</small>
                      {values.map((v) => (
                        <p key={v}>{v}</p>
                      ))}
                    </div>
                  ),
              )}
            </section>
            <section className="pad">
              <h3 className="row mb-2">
                <FolderOpen className="exec" />
                共享工作区 <small>{files.size}</small>
              </h3>
              {[...files.values()].map(({ id, f }) => (
                <button
                  key={f.path}
                  className="ghost w-full justify-start! text-xs!"
                  disabled={!!pos}
                  title={f.path}
                  onClick={() => {
                    focusTurn(id)
                    inspect(f.path, 0, 0, f.sha256)
                  }}
                >
                  <FileText />
                  <span className="truncate">{f.path.split('/').pop()}</span>
                </button>
              ))}
              {!files.size && <small>任务开始后在此查看输入和产物</small>}
            </section>
          </>
        )}
      </div>
    </aside>
  )
}
