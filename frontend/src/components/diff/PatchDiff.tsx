/** 补丁按领域分组，原文对照按需高亮。 */
import { lazy, Suspense, useState } from 'react'
import { stringify } from 'yaml'
import { diff } from '../../domain/patch'
import type { CandidatePatch } from '../../domain/types'
const Code = lazy(() => import('../files/CodeView'))
/** 在结构化和原文对照间切换。
 * @param p 补丁对
 * @returns 差异面板
 */
export default function PatchDiff({ base, next }: { base: CandidatePatch; next: CandidatePatch }) {
  const [raw, toggle] = useState(false),
    [all, show] = useState(false)
  const changes = diff(base, next).filter((x) => all || x.kind !== '未变')
  return (
    <section className="stack">
      <div className="between flex-wrap">
        <h3>补丁差异</h3>
        <div className="tabs">
          {['结构化', '原始文本'].map((x, i) => (
            <button key={x} aria-selected={raw === !!i} onClick={() => toggle(!!i)}>
              {x}
            </button>
          ))}
        </div>
      </div>
      {raw ? (
        <div className="grid grid-cols-2 gap-2">
          <Suspense fallback={<div className="skeleton" />}>
            {[base, next].map((x, i) => (
              <div key={i} className="scroll">
                <small>{i ? '候选' : '基线'}</small>
                <Code text={stringify(x)} lang="yaml" />
              </div>
            ))}
          </Suspense>
        </div>
      ) : (
        <>
          <div className="card">
            {['prompt_template', 'tool_routing_rules', 'thresholds', 'guardrails'].map((g) => (
              <div key={g}>
                <div className="mono px-3 py-1 bg-[var(--t)]">{g}</div>
                {changes
                  .filter((x) => x.key.startsWith(g + '.'))
                  .map((x) => (
                    <div key={x.key} className="between rule py-2 px-3 flex-wrap">
                      <code className="break-all">{x.key.slice(g.length + 1)}</code>
                      <div className="row flex-wrap">
                        <code className="sub break-all">{x.before ?? '∅'}</code>→
                        <code className="break-all">{x.after ?? '∅'}</code>
                        <span
                          className={
                            'pill ' +
                            (x.kind === '新增'
                              ? 'success'
                              : x.kind === '删除'
                                ? 'danger'
                                : x.kind === '修改'
                                  ? 'audit'
                                  : 'muted')
                          }
                        >
                          {x.kind}
                        </span>
                      </div>
                    </div>
                  ))}
              </div>
            ))}
          </div>
          <button className="ghost" onClick={() => show(!all)}>
            {all ? '收起' : '显示'}未变化的字段
          </button>
        </>
      )}
    </section>
  )
}
