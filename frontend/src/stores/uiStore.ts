/** 持久化偏好与临时交互状态分离。 */
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { Seed } from '../mocks/scenarios'
import type { ConnectionStatus } from '../domain/api'
/** 外观和演示参数。
 */
export const prefs = create(
  persist(
    () => ({
      theme: '暗色',
      compact: false,
      reduce: false,
      speed: 1,
      scenario: 's1-task1-live' as Seed['name'],
      fault: '重复点击',
    }),
    { name: 'runbox.display' },
  ),
)
/** 当前会话浮层和选区。
 */
export const ui = create(() => ({
  dialog: '',
  connection: 'open' as ConnectionStatus,
  offline: 0,
  selected: 0,
  tab: '详情',
  file: '',
  line: 0,
  end: 0,
  sha: '',
  right: false,
  left: true,
  drawer: false,
}))
/** 打开检查器并定位证据。
 * @param file 文件路径
 * @param line 起行
 * @param end 末行
 * @param sha 文件版本
 * @returns 无返回值
 */
export function inspect(file: string, line = 0, end = line, sha = '') {
  ui.setState({ file, line, end, sha, tab: '产物', right: true })
}
/** 切换明暗。
 * @returns 无返回值
 */
export function toggle() {
  prefs.setState({ theme: document.documentElement.classList.contains('light') ? '暗色' : '浅色' })
}
