/** 全局异常隔离和外观偏好。 */
import { Component, useLayoutEffect, type ReactNode } from 'react'
import { Toaster } from 'sonner'
import { prefs } from './stores/uiStore'
import { Empty } from './components/ui/common'
import AppShell from './components/shell/AppShell'
class Boundary extends Component<{ children: ReactNode }> {
  state = { error: false }
  static getDerivedStateFromError() {
    return { error: true }
  }
  render() {
    return this.state.error ? (
      <Empty text="UI_ERROR · 视图加载失败" action={() => location.reload()} />
    ) : (
      this.props.children
    )
  }
}
/** 同步系统偏好与主题。
 * @returns 应用根节点
 */
export default function App() {
  const { theme, compact, reduce } = prefs()
  useLayoutEffect(() => {
    const color = matchMedia('(prefers-color-scheme: light)'),
      motion = matchMedia('(prefers-reduced-motion: reduce)')
    function sync() {
      const c = document.documentElement.classList
      c.toggle('light', theme === '浅色' || (theme === '跟随系统' && color.matches))
      c.toggle('compact', compact)
      c.toggle('reduce', reduce || motion.matches)
    }
    sync()
    color.addEventListener('change', sync)
    motion.addEventListener('change', sync)
    return () => {
      color.removeEventListener('change', sync)
      motion.removeEventListener('change', sync)
    }
  }, [theme, compact, reduce])
  return (
    <Boundary>
      <div className="narrow h-screen items-center justify-center">请使用更宽的窗口 · 至少 1024 px</div>
      <div className="desktop">
        <AppShell />
      </div>
      <Toaster
        toastOptions={{
          style: { background: 'var(--u)', color: 'var(--fg)', borderColor: 'var(--border-strong)' },
        }}
      />
    </Boundary>
  )
}
