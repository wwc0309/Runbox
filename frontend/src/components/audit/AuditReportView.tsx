/** 证据版本、隔离权限和审计回账。 */
import { useView } from '../../stores/runStore'
import { inspect } from '../../stores/uiStore'
import { stale } from '../../core/reducer/selectors'
import { Empty, Id } from '../ui/common'
import { num } from '../../lib/format'
/** 按轮次回看证据，旧版始终通过摘要定位。
 * @returns 审计报告面板
 */
export default function AuditReportView() {
  const s = useView()
  return !s.reports.length ? (
    <Empty text={s.phase === 'audit' ? '正在隔离上下文中复核' : '本次运行尚未产生审计报告'} />
  ) : (
    <div className="stack">
      <div className="box pad audit">
        只读隔离 · 已屏蔽写入、执行和递归
        <code className="block">list_files / read_file / search_files / get_execution</code>
      </div>
      {[...s.reports].reverse().map((r) => (
        <section className="card pad stack" key={r.delegation_id}>
          <div className="between">
            <h3>
              第 {r.round} 轮 · {r.severity}
            </h3>
            <span
              className={
                'pill ' + (r.verdict === 'pass' ? 'success' : r.verdict === 'fail' ? 'danger' : 'muted')
              }
            >
              {r.verdict}
            </span>
          </div>
          {r.verdict === 'audit_unavailable' && '审计不可用，已阻止自动通过'}
          {stale(s, r) && <small>已过期 · 补丁已修改，需重新审计</small>}
          {Object.entries(r.audited_artifacts).map(([k, v]) => (
            <div className="between" key={k}>
              {k}
              <Id hash v={v} />
            </div>
          ))}
          {r.discrepancies.map(({ ref, description, severity }, i) => (
            <div className="box pad" key={ref.path + '-' + ref.line + '-' + i}>
              <small>
                {severity} ·{' '}
                {s.reports.some((x) => x.round > r.round && x.verdict === 'pass')
                  ? '已在第 2 轮修订解决'
                  : '未解决'}
              </small>
              <p>{description}</p>
              <button
                className="link mono"
                onClick={() => inspect(ref.path, ref.line, ref.end, ref.sha256)}
              >
                {ref.case_id ?? ref.path + '#L' + ref.line + '-L' + ref.end}
              </button>
            </div>
          ))}
          <small>
            调用 {r.calls} 次 · 输入 {num(r.sub_usage.input_tokens)} · 输出{' '}
            {num(r.sub_usage.output_tokens)} · 缓存 {num(r.sub_usage.cached_tokens)}
            <br />
            已合并回账至父任务 · 委派 ID {r.delegation_id}
          </small>
        </section>
      ))}
    </div>
  )
}
