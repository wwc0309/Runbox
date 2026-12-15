/** 可验证的逐例门禁比较和对账时间线。 */
import { scaleLinear } from 'd3-scale'
import { Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { ShieldCheck, ShieldX, Check, X } from 'lucide-react'
import type { RegistryRun } from '../../domain/types'
import { fx } from '../../design/motion'
import { prefs } from '../../stores/uiStore'
import { pct } from '../../lib/format'
import { Id } from '../ui/common'
/** 条形图先显示变化量，矩阵逐行翻转后弹出最终结论。
 * @param p 当前实验
 * @returns 门禁视图
 */
export default function Compare({ r }: { r: RegistryRun }) {
  const os = useReducedMotion(),
    reduced = prefs((x) => x.reduce) || os
  const keys = [...new Set(r.cases.flatMap((x) => [x.before, x.after]))].filter((x) => x !== 'none')
  const scale = scaleLinear()
    .domain([
      0,
      Math.max(
        1,
        ...keys.flatMap((k) => [
          r.cases.filter((c) => c.before === k).length,
          r.cases.filter((c) => c.after === k).length,
        ]),
      ),
    ])
    .range([0, 100])
  const delta = r.candidate - r.baseline
  const title = (label: string) => (
    <div className="between">
      <h3>{label}</h3>
    </div>
  )
  const path = '/runs/' + r.run_id + '/files?path=eval_run.jsonl#L'
  return (
    <div className="grid grid-cols-[minmax(0,1.65fr)_minmax(350px,1fr)] gap-4">
      <div className="stack">
        <section className="card pad stack">
          {title('通过率对比')}
          <div className="between">
            <span className="sub">基线 → 候选</span>
            <code className={delta >= 0 ? 'verify' : 'danger'}>
              Δ {delta >= 0 ? '+' : ''}
              {delta.toFixed(4)}
            </code>
          </div>
          {[r.baseline, r.candidate].map((n, i) => (
            <div key={i} className="row">
              <span className="sub">{i ? '候选' : '基线'}</span>
              <div
                className={'track grow h-3! ' + (i ? (r.gate_passed ? 'verify' : 'danger') : 'skill')}
              >
                <motion.i
                  initial={{ width: reduced ? pct(n) : 0 }}
                  animate={{ width: pct(n) }}
                  transition={fx.emphasis}
                />
              </div>
              <b className="w-20 text-right">{pct(n)}</b>
            </div>
          ))}
        </section>
        <section className="card stack pad">
          {title('逐例矩阵 · ' + r.cases.length + ' 条')}
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {['case_id', 'category', '基线', '候选', '变化'].map((x) => (
                    <th key={x}>{x}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {r.cases.map((c, i) => {
                  const from = c.before === 'none',
                    to = c.after === 'none'
                  return (
                    <tr key={c.case_id}>
                      <td>
                        <Link className="link mono" to={path + (i + 1)}>
                          {c.case_id}
                        </Link>
                      </td>
                      <td>{c.category}</td>
                      <td title={c.before}>{from ? '✓ pass' : '✕ fail'}</td>
                      <td title={c.after}>{to ? '✓ pass' : '✕ fail'}</td>
                      <td>
                        <motion.span
                          initial={{ rotateY: reduced ? 0 : 90, opacity: 0 }}
                          animate={{ rotateY: 0, opacity: 1 }}
                          transition={reduced ? fx.fade : { ...fx.panel, delay: (i * fx.flip) / 1000 }}
                          className={'pill ' + (from === to ? 'muted' : to ? 'success' : 'danger')}
                        >
                          {from === to ? '不变' : to ? 'fail → pass' : 'pass → fail'}
                        </motion.span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </section>
      </div>
      <div className="stack">
        <section className="card pad stack">
          {title('门禁检查')}
          {r.rules.map(([label, ok, value]) => (
            <div className="between" key={label}>
              {ok ? <Check className="success" /> : <X className="danger" />}
              <span className="grow">{label}</span>
              <code>{value}</code>
            </div>
          ))}
          <motion.div
            className={'pill justify-center py-3! ' + (r.gate_passed ? 'success' : 'danger')}
            initial={{ opacity: 0, scale: reduced ? 1 : 0.8 }}
            animate={{ opacity: 1, scale: 1 }}
            transition={
              reduced
                ? fx.fade
                : { ...fx.spring, delay: (r.cases.length * fx.flip) / 1000 + fx.panel.duration }
            }
          >
            {r.gate_passed ? (
              <>
                <ShieldCheck />
                晋级
              </>
            ) : (
              <>
                <ShieldX />
                阻断
              </>
            )}
          </motion.div>
        </section>
        <section className="card pad stack">
          {title('错因分布')}
          <div className="row">
            <span className="pill skill">基线</span>
            <span className="pill verify">候选</span>
          </div>
          {keys.map((k) => (
            <div className="between" key={k}>
              <code>{k}</code>
              <svg width="135" height="30" aria-label={k}>
                {(['before', 'after'] as const).map((p, i) => {
                  const n = r.cases.filter((x) => x[p] === k).length
                  return (
                    <g key={p}>
                      <rect
                        y={3 + i * 14}
                        width={scale(n)}
                        height="7"
                        rx="3"
                        fill={i ? 'var(--verify)' : 'var(--skill)'}
                      />
                      <text x={scale(n) + 6} y={11 + i * 14} fill="var(--dim)" fontSize="12">
                        {n}
                      </text>
                    </g>
                  )
                })}
              </svg>
            </div>
          ))}
        </section>
        <section className="card pad stack">
          {title('幂等对账')}
          <Id v={r.idempotency_key} />
          <div className="row flex-wrap">
            {r.ledger.map((x, i) => (
              <span key={x}>
                {i ? ' → ' : ''}
                {x}
              </span>
            ))}
          </div>
        </section>
      </div>
    </div>
  )
}
