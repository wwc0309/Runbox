/** 事件与追踪共用的结构化详情，原始数据按需展开。 */
import { useState } from 'react'
import type { RunboxEvent } from '../../domain/events'
import { statuses } from '../../design/semantic'
import { duration, num, time } from '../../lib/format'
import { ttft, compression } from '../../lib/observations'
import { copy } from './common'
const labels: Record<string, string> = {
  'run.status': '运行状态',
  'run.phase': '执行阶段',
  'tool.started': '工具调用',
  'tool.finished': '工具返回',
  'sandbox.exec': '沙箱执行',
  'sandbox.ast_blocked': '脚本预检拦截',
  'artifact.created': '产物生成',
  'context.compressed': '上下文压缩',
  'model.started': '模型调用',
  'model.completed': '模型回复',
  'model.delta': '模型输出',
  notice: '宿主通知',
  'mcp.call': '外部调用',
  'skill.loaded': '技能加载',
  'verify.result': '交付核验',
  'gate.result': '门禁结论',
  'audit.started': '独立审计',
  'audit.report': '审计结论',
  'approval.requested': '提交审批',
  'approval.resolved': '审批决定',
  'clarification.requested': '请求澄清',
  'clarification.resolved': '澄清回复',
  'steering.injected': '指令注入',
}
/** 只展示已观测的属性，保留实际的数字零。
 * @param p 有序键值对
 * @returns 紧凑属性表
 */
export function Facts({ items }: { items: [string, unknown][] }) {
  return (
    <dl className="facts">
      {items.map(
        ([key, v]) =>
          v != null &&
          v !== '' && (
            <div key={key}>
              <dt>{key}</dt>
              <dd>{typeof v === 'number' ? num(v) : String(v)}</dd>
            </div>
          ),
      )}
    </dl>
  )
}
/** 折叠时不序列化长流，避免让原始事件占用首屏。
 * @param p 原始载荷与标题
 * @returns 可展开复制的代码块
 */
export function Raw({ label, value }: { label: string; value: unknown }) {
  const [open, set] = useState(false)
  const raw = open ? JSON.stringify(value, null, 2) : ''
  return (
    <details className="rawData" onToggle={(e) => set(e.currentTarget.open)}>
      <summary>{label}</summary>
      {open && (
        <>
          <button className="ghost" onClick={() => copy(raw, 'JSON')}>
            复制 JSON
          </button>
          <pre>{raw}</pre>
        </>
      )}
    </details>
  )
}
/** 聚合调用采用首事件编号和末事件结果，保留整组原始信封。
 * @param p 同一调用的事件序列
 * @returns 可读摘要
 */
export function EventDetails({ parts }: { parts: RunboxEvent[] }) {
  const first = parts[0]!,
    last = parts.at(-1)!,
    a = { ...first.payload, ...last.payload } as Record<string, unknown>
  const usage = last.type === 'model.completed' ? last.payload.usage : null
  return (
    <>
      <section className="summaryPanel">
        <div className="between">
          <b>{labels[last.type] ?? '执行事件'}</b>
          <code>#{first.seq}</code>
        </div>
        <code className="sub">{last.type}</code>
        <Facts
          items={[
            ['时间', time(last.ts)],
            ['阶段', a.phase],
            ['状态', last.type === 'run.status' ? statuses[last.payload.status][0] : a.status],
            ['工具', a.tool],
            ['步骤', a.step],
            ['文件', a.path],
            ['耗时', typeof a.ms === 'number' ? duration(a.ms) : null],
            ['Token', usage?.total_tokens],
            ['首字延迟', last.type === 'model.completed' ? ttft(last.payload.ttft) : null],
            ['退出码', a.exit_code],
            ['审计', a.verdict],
            ['错误码', a.error_code],
            ['提示', a.hint],
          ]}
        />
        {last.type === 'context.compressed' ? (
          <p>{compression(last.payload)}</p>
        ) : (
          typeof (a.summary ?? a.question ?? a.text) === 'string' && (
            <p>{String(a.summary ?? a.question ?? a.text)}</p>
          )
        )}
      </section>
      <Raw label="原始事件信封 JSON" value={parts} />
    </>
  )
}
