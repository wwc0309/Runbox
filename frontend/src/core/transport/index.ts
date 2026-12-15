/** 构建时仅显式选择两项公开配置。 */
import { MockTransport } from './MockTransport'
import { HttpSseTransport } from './HttpSseTransport'
/** 未指定 HTTP 时仅在浏览器本地运行。
 */
export const mock = import.meta.env.VITE_RUNBOX_TRANSPORT === 'http' ? undefined : new MockTransport()
/** 公共传输实例。
 */
export const api = mock ?? new HttpSseTransport(import.meta.env.VITE_RUNBOX_API_BASE)
