/** 运行首页展示真实聚合口径，卡片微图按北京时间分桶。 */
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Activity,
  ShieldCheck,
  Boxes,
  Database,
  Plus,
  ArrowDownUp,
  Search,
  RotateCcw,
  Copy,
  Square,
  Filter,
} from 'lucide-react'
import { ui } from '../stores/uiStore'
import { useRuns, client } from '../stores/runStore'
import { ConfirmModal, Status, Load, Empty, copy } from '../components/ui/common'
import { statuses, kinds } from '../design/semantic'
import { cache, terminal } from '../core/reducer/selectors'
import { num, pct, time, relative, duration } from '../lib/format'
import { api } from '../core/transport'
import type { RunSummary } from '../domain/api'
const create = () => ui.setState({ dialog: '新建运行' })
const hit = (list: RunSummary[]) =>
  list.reduce((n, r) => n + r.usage.cached_tokens, 0) /
  (list.reduce((n, r) => n + r.usage.input_tokens, 0) || 1)
function Metrics({ rows }: { rows: RunSummary[] }) {
  const day = (ts: number) => Math.floor((ts + 28800000) / 86400000)
  const today = day(Date.now()),
    days = Array.from({ length: 7 }, (_, i) =>
      rows.filter((r) => day(Date.parse(r.updated_at)) === today - 6 + i),
    )
  const now = days[6]!,
    week = days.flat()
  const panels = [
    ['运行中', 'workspace', Activity, rows.filter((r) => r.status === 'running').length, '并发任务'],
    [
      '待审批',
      'signal',
      ShieldCheck,
      rows.filter((r) => r.status === 'pending_approval').length,
      '需人工确认',
    ],
    [
      '今日 Token',
      'plan',
      Boxes,
      num(now.reduce((n, r) => n + r.usage.total_tokens, 0)),
      '缓存命中 ' + pct(hit(now)),
    ],
    ['7 日平均缓存命中率', 'verify', Database, pct(hit(week)), '按输入量加权'],
  ] as const
  return (
    <div className="grid grid-cols-4 gap-4">
      {panels.map(([title, color, I, value, desc], i) => (
        <section className={'card metric ' + color} key={title}>
          <div className="between">
            <div className="row">
              <I />
              <span className="sub">{title}</span>
            </div>
          </div>
          <div className="between">
            <strong>{value}</strong>
            {i < 2 ? (
              <div className="ticks">
                {rows.map((x) => (
                  <i
                    key={x.run_id}
                    style={{
                      background:
                        x.status === (i ? 'pending_approval' : 'running')
                          ? 'currentColor'
                          : 'var(--border-strong)',
                    }}
                  />
                ))}
              </div>
            ) : (
              <svg viewBox="0 0 80 32" width="80" height="32" aria-label="最近七天">
                {days.map((d, j) => (
                  <rect
                    key={j}
                    x={j * 11}
                    rx="2"
                    width="7"
                    y={
                      30 -
                      (i === 3
                        ? hit(d) * 28
                        : Math.min(28, Math.sqrt(d.reduce((n, r) => n + r.usage.total_tokens, 0)) / 30))
                    }
                    height={
                      2 +
                      (i === 3
                        ? hit(d) * 28
                        : Math.min(28, Math.sqrt(d.reduce((n, r) => n + r.usage.total_tokens, 0)) / 30))
                    }
                    fill="currentColor"
                    opacity={d.length ? 1 : 0.25}
                  />
                ))}
              </svg>
            )}
          </div>
          <small>{desc}</small>
        </section>
      ))}
    </div>
  )
}
/** 对照运行状态、任务和用量。
 * @returns 运行总览
 */
export default function RunsPage() {
  const q = useRuns(),
    rows = q.data ?? [],
    go = useNavigate()
  const [status, set] = useState(''),
    [task, filter] = useState(''),
    [search, find] = useState(''),
    [sort, by] = useState('更新时间'),
    [asc, flip] = useState(false)
  const value = (r: RunSummary) =>
    sort === '耗时'
      ? r.elapsed
      : sort === 'Token'
        ? r.usage.total_tokens
        : sort === '缓存命中率'
          ? cache(r.usage)
          : sort === '步数'
            ? r.steps
            : Date.parse(r.updated_at)
  const runs = rows
    .filter(
      (r) =>
        (!status || status === r.status) &&
        (!task || task === r.task_kind) &&
        (r.goal + r.run_id).toLowerCase().includes(search.toLowerCase()),
    )
    .sort((a, b) => (value(a) - value(b)) * (asc ? 1 : -1))
  return (
    <div className="page stack">
      <div className="between">
        <h1>运行</h1>
        <button className="primary" onClick={create}>
          <Plus />
          新建运行
        </button>
      </div>
      <Load q={q}>
        <Metrics rows={rows} />
        <div className="card overflow-hidden">
          <div className="between pad">
            <div className="row">
              <h3>全部运行</h3>
              <span className="pill muted">{runs.length}</span>
            </div>
            <div className="row">
              <label className="row">
                <Search className="muted" />
                <input
                  aria-label="搜索运行"
                  placeholder="搜索目标或运行 ID"
                  value={search}
                  onChange={(e) => find(e.target.value)}
                />
              </label>
              <Filter className="muted" />
              <select aria-label="状态筛选" value={status} onChange={(e) => set(e.target.value)}>
                <option value="">全部状态</option>
                {Object.entries(statuses).map(([k, [v]]) => (
                  <option value={k} key={k}>
                    {v}
                  </option>
                ))}
              </select>
              <select aria-label="类型筛选" value={task} onChange={(e) => filter(e.target.value)}>
                <option value="">全部任务</option>
                {Object.entries(kinds).map(([k, v]) => (
                  <option value={k} key={k}>
                    {v}
                  </option>
                ))}
              </select>
            </div>
          </div>
          {runs.length ? (
            <div className="scroll">
              <table className="runs">
                <thead>
                  <tr>
                    {[
                      '状态',
                      '任务类型',
                      '目标',
                      '阶段',
                      '模型',
                      '步数',
                      'Token',
                      '缓存命中率',
                      '耗时',
                      '更新时间',
                    ].map((h, i) => (
                      <th key={h}>
                        {i >= 5 ? (
                          <button
                            className="ghost p-0! min-h-0!"
                            onClick={() => {
                              by(h)
                              flip(sort === h ? !asc : false)
                            }}
                          >
                            {h}
                            {h === sort ? (
                              <span className="plan">{asc ? '↑' : '↓'}</span>
                            ) : (
                              <ArrowDownUp className="size-3!" />
                            )}
                          </button>
                        ) : (
                          h
                        )}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr
                      key={r.run_id}
                      tabIndex={0}
                      onClick={() => go('/runs/' + r.run_id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && e.target === e.currentTarget) go('/runs/' + r.run_id)
                      }}
                    >
                      <td>
                        <Status {...r} />
                      </td>
                      <td>{kinds[r.task_kind]}</td>
                      <td>
                        <div className="truncate max-w-[17vw] font-medium" title={r.goal}>
                          {r.goal}
                        </div>
                        <small className="mono">{r.run_id}</small>
                      </td>
                      <td className="capitalize">{r.phase}</td>
                      <td className="sub">{r.config.model}</td>
                      <td>
                        {r.steps} / {r.config.max_calls}
                      </td>
                      <td className="mono">{num(r.usage.total_tokens)}</td>
                      <td>
                        <div className="row">
                          <div className="track w-8 verify">
                            <i style={{ width: pct(cache(r.usage)) }} />
                          </div>
                          {pct(cache(r.usage))}
                        </div>
                      </td>
                      <td>{duration(r.elapsed)}</td>
                      <td className="relative">
                        <small title={time(r.updated_at)}>{relative(r.updated_at)}</small>
                        <div className="actions row" onClick={(e) => e.stopPropagation()}>
                          <button
                            className="icon"
                            aria-label="复制运行 ID"
                            onClick={() => copy(r.run_id)}
                          >
                            <Copy />
                          </button>
                          {terminal(r.status) ? (
                            <button
                              className="icon"
                              aria-label="重试"
                              onClick={async () => go('/runs/' + (await api.retryRun(r.run_id)).run_id)}
                            >
                              <RotateCcw />
                            </button>
                          ) : (
                            <ConfirmModal
                              className="icon"
                              aria-label="取消"
                              title="取消运行？"
                              description={'将停止 ' + r.run_id + ' 并冻结未执行的审批。'}
                              action="确认取消"
                              confirmAction={async () => {
                                await api.cancelRun(r.run_id)
                                void client.invalidateQueries()
                              }}
                            >
                              <Square />
                            </ConfirmModal>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty
              text="没有匹配的运行"
              action={() => {
                find('')
                filter('')
                set('')
              }}
              label="清空筛选"
            />
          )}
        </div>
      </Load>
    </div>
  )
}
