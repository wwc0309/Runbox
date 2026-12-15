/** 工作区按保护级别组织，回放仅允许访问当前前缀文件。 */
import { useSearchParams, useLocation, Link } from 'react-router-dom'
import { Lock, Shield, File, Folder } from 'lucide-react'
import { useView } from '../stores/runStore'
import { useQuery } from '@tanstack/react-query'
import { api } from '../core/transport'
import FilePreview from '../components/files/FilePreview'
import { Empty, Load } from '../components/ui/common'
/** 文件树与地址栏锚点联动。
 * @returns 工作区
 */
export default function FilesPage() {
  const s = useView(),
    [params] = useSearchParams(),
    { hash } = useLocation(),
    m = hash.match(/#L(\d+)(?:-L?(\d+))?/)
  const q = useQuery({
    queryKey: ['files', s.run_id, s.files.length],
    queryFn: () => api.listFiles(s.run_id),
  })
  const files = s.source === 'replay' ? s.files : (q.data ?? []),
    path = params.get('path') ?? files[0]?.path
  return (
    <div className="page stack h-full">
      <div className="between">
        <h1>工作区与产物</h1>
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
      <Load q={q}>
        <div className="grid grid-cols-[264px_minmax(0,1fr)] gap-4 grow min-h-0">
          <div className="card scroll pad stack">
            {(['只读输入', '受保护基线', '可写文件', '生成产物与外置结果'] as const).map((k, i) => {
              const I = [Lock, Shield, File, Folder][i]!
              return (
                <div key={k}>
                  <div className="row sub mb-2">
                    <I />
                    {k}
                  </div>
                  {files
                    .filter((f) => f.protection === k)
                    .map((f) => (
                      <Link
                        key={f.path}
                        className={
                          'block break-all mono p-2 rounded hover:bg-[var(--u)] ' +
                          (path === f.path ? 'chosen' : '')
                        }
                        to={
                          '?path=' +
                          encodeURIComponent(f.path) +
                          (params.has('from_session')
                            ? '&from_session=' + encodeURIComponent(params.get('from_session')!)
                            : '')
                        }
                      >
                        {f.path.split('/').pop()}
                      </Link>
                    ))}
                  {!files.some((f) => f.protection === k) && <small>暂无文件</small>}
                </div>
              )
            })}
          </div>
          <div className="card pad scroll">
            {path && files.some((f) => f.path === path) ? (
              <FilePreview
                key={path + hash}
                path={path}
                line={Number(m?.[1] ?? 0)}
                end={Number(m?.[2] ?? m?.[1] ?? 0)}
              />
            ) : (
              <Empty text="当前步骤没有对应文件" />
            )}
          </div>
        </div>
      </Load>
    </div>
  )
}
