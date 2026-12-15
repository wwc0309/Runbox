/** 用量与北京时间格式。 */
/** 格式化用量。
 * @param n 数量
 * @returns 分组数字
 */
export const num = (n: number) => n.toLocaleString('en-US')
/** 展示推理用量。
 * @param n 供应商值
 * @returns 保留未知语义的标签
 */
export const reasoning = (n: number | null) => (n === null ? '供应商未单列' : num(n))
/** 格式化比例。
 * @param v 比例
 * @returns 两位百分比
 */
export const pct = (v: number) => (v * 100).toFixed(2) + '%'
/** 格式化耗时。
 * @param ms 毫秒
 * @returns 可读时间
 */
export const duration = (ms: number) =>
  ms < 1000
    ? Math.round(ms) + 'ms'
    : ms < 60000
      ? (ms / 1000).toFixed(1) + 's'
      : Math.floor(ms / 60000) + 'm ' + String(Math.floor(ms / 1000) % 60).padStart(2, '0') + 's'
/** 统一北京时间。
 * @param t 时间戳
 * @returns 本地化时间
 */
export const time = (t: string | number) => formatter.format(new Date(t))
const formatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'medium',
  hour12: false,
})
/** 展示时间差。
 * @param t 更新时间
 * @returns 相对时间
 */
export function relative(t: string) {
  const n = (Date.now() - Date.parse(t)) / 1000
  return n < 60
    ? '刚刚'
    : n < 3600
      ? Math.floor(n / 60) + ' 分钟前'
      : n < 86400
        ? Math.floor(n / 3600) + ' 小时前'
        : Math.floor(n / 86400) + ' 天前'
}
