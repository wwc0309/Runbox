/** 宿主观测值的显示规则。缺测、未计量与实测零值必须区分。 */
import type { EventPayloadMap } from '../domain/events'
import type { Span, ArtifactRef } from '../domain/types'
import { duration, num } from './format'
/** 保护标记优先于文件名，缺少元数据时再查询文件列表。
 * @param files 当前文件索引
 * @param list 按运行加载完整索引
 * @returns 基线文件相对路径
 */
export async function baselinePath(files: ArtifactRef[], list: () => Promise<ArtifactRef[]>) {
  const find = (items: ArtifactRef[]) =>
    items.find((f) => f.protection === '受保护基线') ??
    items.find((f) => /(^|\/)baseline(?:_patch)?\.yaml$/.test(f.path))
  const base = find(files) ?? find(await list())
  if (!base) throw Error('工作区中未找到受保护基线')
  return base.path
}
/** 非流式模型没有可比较的首字延迟。
 * @param ms 观测毫秒数
 * @returns 首字延迟标签
 */
export function ttft(ms: unknown) {
  return typeof ms === 'number' && ms > 0 ? 'TTFT ' + duration(ms) : 'TTFT 未单列'
}
/** 仅在分组和节省量都可用时显示压缩收益。
 * @param p 压缩事件
 * @returns 计量摘要或宿主说明
 */
export function compression(p: EventPayloadMap['context.compressed']) {
  return p.groups.length && p.saved > 0
    ? '已压缩 ' + p.groups.length + ' 组 · −' + num(p.saved) + ' tokens · ' + p.mode
    : '上下文' + p.mode + '压缩 · ' + (p.summaries[0] ?? '已裁剪历史消息')
}
/** 区分重复调用，真实属性不足时使用稳定序号。
 * @param x 追踪区间
 * @returns 行尾摘要
 */
export function spanHint(x: Span) {
  const a = x.attrs
  if (x.kind === 'llm' && a.total_tokens != null) return String(a.total_tokens) + ' tok'
  if (a.exit_code != null) return 'exit ' + String(a.exit_code)
  const path = a.path ?? a.file ?? a.script
  return String(
    a.verdict ??
      a.error_code ??
      (typeof path === 'string' ? path.split('/').pop() : null) ??
      '#' + (a.step ?? x.seq),
  )
}
