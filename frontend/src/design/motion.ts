/** 动效时序的唯一来源，同时向样式层提供毫秒值。 */
const ease = [0.2, 0, 0, 1] as const
/** 状态过渡、入场和交互反馈。 */
export const fx = {
  micro: { duration: 0.14, ease },
  panel: { duration: 0.24, ease },
  spring: { type: 'spring', stiffness: 380, damping: 32 },
  emphasis: { duration: 0.6, ease },
  fade: { duration: 0.12 },
  hold: 1200,
  rail: 2400,
  flip: 40,
} as const
/** 注入 CSS 过渡变量。
 * @returns 无返回值
 */
export function installMotion() {
  for (const [k, v] of Object.entries(fx))
    if (typeof v === 'number' || 'duration' in v)
      document.documentElement.style.setProperty(
        '--' + k,
        (typeof v === 'number' ? v : v.duration * 1000) + 'ms',
      )
}
