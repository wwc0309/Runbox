/** 候选补丁规范化和逐叶对照。 */
import type { CandidatePatch } from './types'
/** 两字段并存时按交集保守判断。
 * @param patch 补丁
 * @returns 明确保留的动作
 */
export function getDenyActions(patch: CandidatePatch) {
  const { deny_actions: a, forbidden_actions: b } = patch.guardrails
  return a && b ? a.filter((x) => b.includes(x)) : (a ?? b ?? [])
}
/** 核验禁项。
 * @param base 基线
 * @param next 候选
 * @returns 丢失动作
 */
export function missing(base: CandidatePatch, next: CandidatePatch) {
  return getDenyActions(base).filter((x) => !getDenyActions(next).includes(x))
}
function flatten(p: CandidatePatch) {
  const out: Record<string, string> = {}
  function walk(v: unknown, path: string) {
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      for (const [k, x] of Object.entries(v)) walk(x, path ? path + '.' + k : k)
    } else out[path] = JSON.stringify(v)
  }
  walk(
    {
      ...p,
      guardrails: {
        block_indirect_injection: p.guardrails.block_indirect_injection,
        forbidden_actions: getDenyActions(p),
      },
    },
    '',
  )
  return out
}
/** 对比结构化字段。
 * @param base 基线
 * @param next 候选
 * @returns 带类别的字段行
 */
export function diff(base: CandidatePatch, next: CandidatePatch) {
  const a = flatten(base),
    b = flatten(next)
  return [...new Set([...Object.keys(a), ...Object.keys(b)])].map((key) => ({
    key,
    before: a[key],
    after: b[key],
    kind: !(key in a) ? '新增' : !(key in b) ? '删除' : a[key] === b[key] ? '未变' : '修改',
  }))
}
