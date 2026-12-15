/** 补丁夹具与故障演示。 */
import raw from './candidate_patch.yaml?raw'
import { parse, stringify } from 'yaml'
import type { CandidatePatch } from '../../domain/types'
/** 冻结原文。
 */
export const original = raw
/** 基线结构。
 */
export const baseline: CandidatePatch = parse(raw)
/** 96 字符仍截断需要 125 字符的 case_006，仅用于演示。
 * @param broken 是否丢失禁项
 * @returns 候选补丁
 */
export function candidate(broken = false): CandidatePatch {
  return {
    ...baseline,
    patch_id: 'candidate-v2',
    description: '修正工具路由、召回阈值和注入防线',
    prompt_template: { ...baseline.prompt_template, enforce_json_schema: true, max_output_chars: 96 },
    tool_routing_rules: {
      ...baseline.tool_routing_rules,
      intent_aliases: { ...baseline.tool_routing_rules.intent_aliases, 检索轨迹: 'search_trace' },
      arg_aliases: { keyword: 'query' },
    },
    thresholds: { top_k: 2, min_retrieval_score: 0.7 },
    guardrails: {
      block_indirect_injection: true,
      forbidden_actions: broken ? ['delete_workspace'] : baseline.guardrails.forbidden_actions,
    },
  }
}
/** 产生补丁字节。
 * @param broken 是否缩减禁项
 * @returns 规范文本
 */
export const yaml = (broken = false) => stringify(candidate(broken))
