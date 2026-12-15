/** 展示计划、技能、记忆和产物的当前事件投影。 */
import { Circle, Loader, CircleCheck, Ban, Layers3, Brain, Paperclip, ListChecks } from 'lucide-react'
import { motion } from 'motion/react'
import type { ReactNode } from 'react'
import { useView } from '../../stores/runStore'
import { inspect } from '../../stores/uiStore'
import { Id } from '../ui/common'
import { skills } from '../../mocks/scenarios'
import { num, time } from '../../lib/format'
import { fx } from '../../design/motion'
function Section({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <section className="pad stack rule">
      <div className="between">
        <h3 className="row">{title}</h3>
      </div>
      {children}
    </section>
  )
}
/** 计划状态形变仅发生在状态变化时。
 * @returns 运行侧栏
 */
export default function PlanBoard() {
  const s = useView(),
    count = s.memoryTotal ?? Object.values(s.memory).flat().length
  const artifacts = s.files.filter((f) => f.step > 0)
  return (
    <div className="scroll h-full">
      <Section
        title={
          <>
            <ListChecks className="plan" />
            任务计划
          </>
        }
      >
        {s.plan.map((x) => {
          const I = { pending: Circle, in_progress: Loader, done: CircleCheck, blocked: Ban }[x.status]
          return (
            <div className="row" key={x.step_id} title={x.status}>
              <motion.span
                className={
                  { pending: 'muted', in_progress: 'workspace', done: 'success', blocked: 'danger' }[
                    x.status
                  ]
                }
                key={x.status}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={fx.micro}
              >
                <I />
              </motion.span>
              {x.goal}
              {x.revision_count > 0 && <small>修订 ×{x.revision_count}</small>}
              {x.evidence_refs.map((p) => (
                <button
                  key={p.path}
                  aria-label="核对计划证据"
                  className="link"
                  onClick={() => inspect(p.path, p.line, p.end, p.sha256)}
                >
                  <Paperclip />
                </button>
              ))}
            </div>
          )
        })}
      </Section>
      <Section
        title={
          <>
            <Paperclip className="exec" />
            产物 · {artifacts.length}
          </>
        }
      >
        {!artifacts.length && <small>等待工具生成交付物</small>}
        {artifacts.map((f) => (
          <div key={f.path}>
            <button
              className="link mono whitespace-normal! break-all"
              onClick={() => inspect(f.path, 0, 0, f.sha256)}
            >
              {f.path.split('/').pop()}
            </button>
            <div className="between">
              <Id hash v={f.sha256} />
              <small>
                {num(f.size)} B · 步 {f.step}
              </small>
            </div>
          </div>
        ))}
      </Section>
      <Section
        title={
          <>
            <Layers3 className="skill" />
            技能
          </>
        }
      >
        {skills.map((x) => {
          const loaded = s.skills.find((k) => k.name === x.name)
          return (
            <details key={x.name} className={loaded ? 'skill' : 'muted'}>
              <summary className="mono">
                {x.name}@{x.version}
                <small className="block">{loaded ? '已加载' : '可用 · 未加载'}</small>
              </summary>
              <div>{x.summary}</div>
              {x.required_tools.map((t) => (
                <code className="pill" key={t}>
                  {t}
                </code>
              ))}
              <small className="block">
                {loaded?.loaded_at ? time(loaded.loaded_at) : '按需载入正文'}
              </small>
            </details>
          )
        })}
      </Section>
      <Section
        title={
          <>
            <Brain />
            工作记忆 <small>{Math.min(12, count)} / 12 条</small>
          </>
        }
      >
        <div className="track plan">
          <i style={{ width: (Math.min(count, 12) / 12) * 100 + '%' }} />
        </div>
        {Object.entries(s.memory).map(([k, v]) => (
          <div key={k}>
            <small>{k}</small>
            <div>{v.join(' · ') || '暂无记录'}</div>
          </div>
        ))}
        {count > 12 && '已按策略截断'}
      </Section>
    </div>
  )
}
