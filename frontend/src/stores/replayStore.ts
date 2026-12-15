/** 回放游标独立于即时事件，避免暂停时错写运行状态。 */
import { create } from 'zustand'
/** 本地回放控制，位置为包含边界的序号。
 */
export const replay = create(() => ({ pos: 0, playing: false, speed: 1 }))
/** 退出只读回放。
 * @returns 无返回值
 */
export function leave() {
  replay.setState({ pos: 0, playing: false })
}
