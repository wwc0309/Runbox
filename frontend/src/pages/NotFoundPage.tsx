/** 路由兜底。 */
import { Empty } from '../components/ui/common'
/** 提供恢复入口。
 * @returns 错误页
 */
export default function NotFound() {
  return <Empty text="404 · 页面不存在" />
}
