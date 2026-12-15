/** 本机显示偏好、演示时钟和连接故障控制。 */
import { useNavigate } from 'react-router-dom'
import { Monitor, Radio, Play, Settings2 } from 'lucide-react'
import { prefs, ui } from '../stores/uiStore'
import { mock } from '../core/transport'
import { time } from '../lib/format'
import { scenarios, kind, type Seed } from '../mocks/scenarios'
import { initial } from '../core/reducer/runReducer'
import { presets } from '../mocks/scenarios/multiTurnSession'
declare const __BUILD__: string
/** 保存偏好并按选定场景创建独立运行。
 * @returns 设置页
 */
export default function Settings() {
  const p = prefs(),
    go = useNavigate(),
    fault = p.scenario.startsWith('s3x')
  return (
    <div className="page stack max-w-[950px]!">
      <h1>设置</h1>
      <section className="card pad stack">
        <h3 className="row">
          <Monitor />
          外观
        </h3>
        {[
          ['主题', ['暗色', '浅色', '跟随系统'], p.theme],
          ['界面密度', ['舒适', '紧凑'], p.compact ? '紧凑' : '舒适'],
        ].map(([label, options, current]) => (
          <div className="between" key={String(label)}>
            {label}
            <div className="tabs">
              {(options as string[]).map((x) => (
                <button
                  key={x}
                  aria-selected={current === x}
                  onClick={() =>
                    prefs.setState(label === '主题' ? { theme: x } : { compact: x === '紧凑' })
                  }
                >
                  {x}
                </button>
              ))}
            </div>
          </div>
        ))}
        <label className="between">
          减少动态效果
          <input
            type="checkbox"
            checked={p.reduce}
            onChange={(e) => prefs.setState({ reduce: e.target.checked })}
          />
        </label>
      </section>
      <section className="card pad stack">
        <h3 className="row">
          <Settings2 />
          关于 Runbox
        </h3>
        <div className="between">
          <span>v1.0.0 · event_schema: 1</span>
          <small>构建于 {time(__BUILD__)} 北京时间</small>
        </div>
      </section>
      <section className="card pad stack">
        <div className="between">
          <h3 className="row">
            <Radio />
            开发与演示
          </h3>
        </div>
        <small>
          传输模式 · {mock ? 'Mock · 本地模拟，不代表真实评测效果' : 'HTTP · 由服务端提供数据'}
        </small>
        {mock && (
          <>
            <div className="stack">
              <b>多轮会话预设</b>
              <div className="grid grid-cols-2 gap-2">
                {(Object.keys(presets) as (keyof typeof presets)[]).map((k) => (
                  <button key={k} onClick={() => go('/sessions/' + mock!.startPreset(k))}>
                    {presets[k]}
                  </button>
                ))}
              </div>
            </div>
            <label className="between">
              演示场景
              <select
                value={p.scenario}
                onChange={(e) => prefs.setState({ scenario: e.target.value as Seed['name'] })}
              >
                {Object.entries(scenarios).map(([k, v]) => (
                  <option key={k} value={k}>
                    {k} · {v}
                  </option>
                ))}
              </select>
            </label>
            {fault && (
              <label className="between">
                故障类型
                <select value={p.fault} onChange={(e) => prefs.setState({ fault: e.target.value })}>
                  {['重复点击', '版本作废', 'TTL 过期', '断线重建', '运行中取消'].map((x) => (
                    <option key={x}>{x}</option>
                  ))}
                </select>
              </label>
            )}
            <label className="between">
              新运行播放倍速
              <select
                value={p.speed}
                onChange={(e) => prefs.setState({ speed: Number(e.target.value) })}
              >
                {[0.5, 1, 2, 4].map((x) => (
                  <option key={x} value={x}>
                    {x}×
                  </option>
                ))}
              </select>
            </label>
            <div className="between">
              <button
                onClick={() => {
                  mock!.offlineUntil = Date.now() + 5000
                  ui.setState({ connection: 'reconnecting' })
                  setTimeout(() => ui.setState({ connection: 'open' }), 5000)
                }}
              >
                模拟断线 5 秒
              </button>
              <button
                className="primary"
                onClick={async () => {
                  const r = await mock!.createRun(
                    {
                      goal: scenarios[p.scenario],
                      task_kind: kind(p.scenario),
                      dataset: 'evalops_v1',
                      config: initial.config,
                    },
                    p.scenario,
                    fault ? p.fault : undefined,
                  )
                  go('/runs/' + r.run_id)
                }}
              >
                <Play />
                启动场景
              </button>
            </div>
          </>
        )}
      </section>
    </div>
  )
}
