/** 回归对比来自同一份实验记录，规则和矩阵共享数据。 */
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../core/transport'
import { Load } from '../components/ui/common'
import Compare from '../components/registry/Compare'
/** 从台账或门禁卡进入对照实验。
 * @returns 回归详情
 */
export default function ComparePage() {
  const id = useParams().registryRunId!,
    [params] = useSearchParams(),
    base = params.get('baseline') ?? 'baseline-v1'
  const q = useQuery({
    queryKey: ['compare', id, base],
    queryFn: () => api.compareRegistryRuns(id, base),
  })
  return (
    <div className="page stack">
      <div className="between">
        <h1>
          回归门禁 <small>{id}</small>
        </h1>
        <Link className="btn" to="/registry">
          返回台账
        </Link>
      </div>
      <Load q={q}>{q.data && <Compare r={q.data} />}</Load>
    </div>
  )
}
