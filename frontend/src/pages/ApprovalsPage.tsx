/** 审批收件箱按地址定位，刷新重建后仍可查看刚处理的历史。 */
import { useState, useEffect } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import { ShieldCheck } from 'lucide-react'
import { useApprovals } from '../stores/runStore'
import { Load, ApprovalStatus, Empty } from '../components/ui/common'
import ApprovalReview, { TtlRing } from '../components/approval/ApprovalReview'
/** 连接收件箱和版本审查台。
 * @returns 审批中心
 */
export default function ApprovalsPage() {
  const q = useApprovals(),
    [params, set] = useSearchParams(),
    from = params.get('from_session'),
    id = params.get('id'),
    [history, switchTab] = useState(false)
  const all = q.data ?? [],
    target = all.find((x) => x.id === id),
    past = target ? target.status !== 'pending' : history
  const list = all.filter((x) => (x.status !== 'pending') === past),
    a = target ?? list[0]
  // 将默认选中写入地址，审批后不会因收件箱刷新丢失封印。
  useEffect(() => {
    if (!id && a) set(from ? { id: a.id, from_session: from } : { id: a.id }, { replace: true })
  }, [id, a, set, from])
  return (
    <div className="page stack h-full">
      <div className="between">
        <h1>审批中心</h1>
        {from && (
          <Link
            className="btn"
            to={
              '/sessions/' +
              encodeURIComponent(from) +
              (a ? '?turn=' + encodeURIComponent(a.run_id) : '')
            }
          >
            返回会话
          </Link>
        )}
      </div>
      <Load q={q}>
        <div className="grid grid-cols-[268px_minmax(0,1fr)] gap-5 min-h-0 grow">
          <aside className="card scroll">
            <div className="tabs pad rule">
              {['待处理', '历史'].map((x, i) => (
                <button
                  key={x}
                  aria-selected={past === !!i}
                  onClick={() => {
                    switchTab(!!i)
                    set(from ? { from_session: from } : {})
                  }}
                >
                  {x}
                </button>
              ))}
            </div>
            {list.map((x) => (
              <Link
                key={x.id}
                className={'stack pad rule ' + (x.id === a?.id ? 'chosen' : '')}
                to={
                  '?id=' +
                  encodeURIComponent(x.id) +
                  (from ? '&from_session=' + encodeURIComponent(from) : '')
                }
              >
                <div className="between">
                  <ShieldCheck className={x.status === 'pending' ? 'signal' : 'muted'} />
                  <code>{x.tool}</code>
                  {x.status === 'pending' && <TtlRing until={x.expires_at} />}
                </div>
                <div className="between">
                  <code>
                    {x.run_id} · v{x.approval_version}
                  </code>
                  <ApprovalStatus value={x.status} />
                </div>
              </Link>
            ))}
            {!list.length && (
              <Empty
                text="收件箱已清空"
                label={past ? '查看待处理' : '查看历史'}
                action={() => switchTab(!past)}
              />
            )}
          </aside>
          {a ? <ApprovalReview key={a.id} a={a} /> : <Empty text="当前没有审批申请" />}
        </div>
      </Load>
    </div>
  )
}
