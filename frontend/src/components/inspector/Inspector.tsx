/** 详情与证据、上下文预算的联动检查器。 */
import { lazy, Suspense } from 'react'
import { ui } from '../../stores/uiStore'
import { useView } from '../../stores/runStore'
import { timeline } from '../../core/reducer/selectors'
import { num } from '../../lib/format'
import { sha } from '../../lib/sha'
import { baselinePath, compression } from '../../lib/observations'
import { EventDetails } from '../ui/Details'
import { Empty, Id } from '../ui/common'
import AuditReportView from '../audit/AuditReportView'
import PatchDiff from '../diff/PatchDiff'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../core/transport'
import { parse } from 'yaml'
import { Load } from '../ui/common'
/** 按回放时确定的字节版本比较，避免将后续补丁提前展示。 */
function BoundPatch() {
  const s = useView(),
    path = 'candidate_patch.yaml',
    version = s.files.find((f) => f.path === path)?.sha256
  const q = useQuery({
    queryKey: ['patch', s.run_id, version],
    queryFn: async () => {
      const [base, next] = await Promise.all([
        api.readFile(s.run_id, await baselinePath(s.files, () => api.listFiles(s.run_id))),
        api.readFile(s.run_id, path, undefined, version),
      ])
      return { base: parse(base.content), next: parse(next.content) }
    },
  })
  return <Load q={q}>{q.data && <PatchDiff {...q.data} />}</Load>
}
const Preview = lazy(() => import('../files/FilePreview'))
function ContextBudget() {
  const s = useView(),
    v = s.status === 'budget_exhausted' ? 'runbox-harness-v1.0' : 'runbox-harness-v2.0'
  const parts = [
    ['静态前缀', 'plan', 2048],
    ['历史消息', 'workspace', Math.floor(s.context * 0.7)],
    ['工具结果', 'exec', Math.ceil(s.context * 0.3)],
    ['外置指针', 'mcp', s.files.length * 32],
    ['Skills 正文', 'skill', s.skills.length * 960],
  ] as const
  return (
    <div className="stack">
      <h3>上下文预算 · 估算</h3>
      <div className="flex h-3 rounded overflow-hidden">
        {parts.map(([k, c, n]) => (
          <i key={k} style={{ flex: n, background: 'var(--' + c + ')' }} />
        ))}
      </div>
      {parts.map(([k, c, n]) => (
        <div className={'between ' + c} key={k}>
          {k}
          <code>{num(n)}</code>
        </div>
      ))}
      <code>PROMPT_VERSION · {v}</code>
      {s.source === 'mock' && (
        <div className="between">
          模拟前缀稳定
          <Id hash v={sha('runbox.static.v1')} />
        </div>
      )}
      {s.events.map((e) =>
        e.type === 'context.compressed' ? (
          <small key={e.seq}>
            #{e.seq} {compression(e.payload)}
          </small>
        ) : null,
      )}
    </div>
  )
}
/** 文件标签与当前事件保持同一运行和版本。
 * @returns 检查器
 */
export default function Inspector() {
  const s = useView(),
    { tab, file, line, end, sha: hash, selected } = ui()
  const rows = timeline(s),
    row = rows.find((r) => r.ev.seq === selected) ?? rows.at(-1)
  const path = file || s.files.at(-1)?.path
  return (
    <div className="h-full flex flex-col bg-[var(--s)]">
      <div className="tabs rule p-2">
        {['详情', '产物', '审计', '补丁', '上下文'].map((x) => (
          <button key={x} aria-selected={x === tab} onClick={() => ui.setState({ tab: x })}>
            {x}
          </button>
        ))}
      </div>
      <div className="pad scroll grow stack">
        <div className="between">
          <h3>{tab === '详情' ? '事件详情' : tab}</h3>
        </div>
        {tab === '详情' ? (
          row ? (
            <EventDetails parts={row.parts} />
          ) : (
            <Empty />
          )
        ) : tab === '审计' ? (
          <AuditReportView />
        ) : tab === '产物' ? (
          path && s.files.some((f) => f.path === path) ? (
            <Suspense fallback={<div className="skeleton" />}>
              <Preview key={path + line + hash} path={path} line={line} end={end} hash={hash} />
            </Suspense>
          ) : (
            <Empty text="当前步骤尚未生成文件" />
          )
        ) : tab === '补丁' ? (
          s.files.some((f) => f.path === 'candidate_patch.yaml') ? (
            <BoundPatch />
          ) : (
            <Empty text="当前步骤尚未生成补丁" />
          )
        ) : (
          <ContextBudget />
        )}
      </div>
    </div>
  )
}
