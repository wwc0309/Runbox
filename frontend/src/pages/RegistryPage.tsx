/** 离线与真实实验分开展示，来源始终可见。 */
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../core/transport'
import { Load, Empty, Id } from '../components/ui/common'
import { time, pct } from '../lib/format'
/** 查阅回归口径和对账结果。
 * @returns 实验列表
 */
export default function RegistryPage() {
  const q = useQuery({
    queryKey: ['registry'],
    queryFn: () => api.listRegistryRuns(),
    refetchInterval: 2000,
  })
  return (
    <div className="page stack">
      <h1>实验台账</h1>
      <Load q={q}>
        {q.data?.length ? (
          <div className="card scroll">
            <table>
              <thead>
                <tr>
                  {[
                    '实验 / 关联运行',
                    '基线 → 候选 SHA',
                    '模式',
                    '样本',
                    '通过率',
                    '门禁',
                    '幂等键',
                    '对账状态',
                    '创建时间',
                  ].map((x) => (
                    <th key={x}>{x}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {q.data.map((r) => (
                  <tr key={r.registry_run_id}>
                    <td>
                      <Link
                        className="link mono"
                        to={'/registry/' + r.registry_run_id + '?baseline=' + r.baseline_id}
                      >
                        {r.registry_run_id} ↗
                      </Link>
                      <br />
                      <Link to={'/runs/' + r.run_id} className="mono">
                        {r.run_id}
                      </Link>
                    </td>
                    <td>
                      <Id hash v={r.baseline_sha} />
                      <br />
                      <Id hash v={r.candidate_sha} />
                    </td>
                    <td>{r.mode}</td>
                    <td>{r.cases.length}</td>
                    <td>{pct(r.candidate)}</td>
                    <td>
                      <span className={'pill ' + (r.gate_passed ? 'success' : 'danger')}>
                        {r.gate_passed ? '✓ 晋级' : '✕ 阻断'}
                      </span>
                    </td>
                    <td>
                      <Id v={r.idempotency_key} />
                    </td>
                    <td>{r.status}</td>
                    <td>{time(r.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty text="尚无回归实验" />
        )}
      </Load>
    </div>
  )
}
