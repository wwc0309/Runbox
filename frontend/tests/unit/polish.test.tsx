/** 真后端缺测值、展示边界和文件索引的兼容性回归。 */
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { Provider } from '@radix-ui/react-tooltip'
import { MemoryRouter } from 'react-router-dom'
import type { ArtifactRef } from '../../src/domain/types'
import { baselinePath, compression, ttft } from '../../src/lib/observations'
import MarkdownText from '../../src/components/ui/MarkdownText'
import { ImageViewer } from '../../src/components/files/FilePreview'
import Timeline from '../../src/components/timeline/Timeline'
import { EventDetails } from '../../src/components/ui/Details'
import { initial } from '../../src/core/reducer/runReducer'
import { MockTransport } from '../../src/core/transport/MockTransport'
import { restoreSession } from '../../src/core/reducer/sessionReducer'
afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.unstubAllGlobals()
})
const file = (path: string, protection: ArtifactRef['protection'] = '只读输入'): ArtifactRef => ({
  path,
  protection,
  size: 2048,
  step: 0,
  total_lines: 1,
  modified: '',
  sha256: 'abc123',
  artifact_id: 'baseline',
})
it.each(['baseline.yaml', 'baseline_patch.yaml'])('补丁面板可从完整索引定位 %s', async (path) => {
  const list = vi.fn(async () => [file(path)])
  expect(await baselinePath([], list)).toBe(path)
  expect(list).toHaveBeenCalledOnce()
})
it('受保护标记优先且不额外查询', async () => {
  const list = vi.fn(async () => [])
  expect(await baselinePath([file('baseline.yaml'), file('protected.yaml', '受保护基线')], list)).toBe(
    'protected.yaml',
  )
  expect(list).not.toHaveBeenCalled()
})
it('非流式首字延迟和未计量压缩不误报零值', () => {
  expect(ttft(0)).toBe('TTFT 未单列')
  expect(ttft(null)).toBe('TTFT 未单列')
  expect(ttft(80)).toContain('80')
  expect(
    compression({ groups: [], saved: 0, mode: '主动', summaries: ['已移出 3 条消息，未计量节省量。'] }),
  ).toBe('上下文主动压缩 · 已移出 3 条消息，未计量节省量。')
  expect(compression({ groups: ['x'], saved: 5, mode: '主动', summaries: [] })).toContain('−5 tokens')
})
it('模型 Markdown 禁用原生 HTML、外链与图片', () => {
  const { container } = render(
    <MarkdownText
      text={'**归因** [证据](https://example.invalid) ![图](https://example.invalid/a) <img src="x"/>'}
    />,
  )
  expect(container.querySelector('strong')).toBeTruthy()
  expect(container.querySelector('a,img')).toBeNull()
})
it('二进制回执使用文件凭据且不创建图像请求', () => {
  render(
    <Provider>
      <ImageViewer url="[PNG 图像]" file={file('plot.png')} />
    </Provider>,
  )
  expect(screen.getByText('plot.png')).toBeTruthy()
  expect(screen.queryByRole('img')).toBeNull()
  expect(screen.getByText(/公开文本接口/)).toBeTruthy()
})
it('模型正文和宿主信封保持普通排版，外部工具结果单独隔离', async () => {
  const s = restoreSession(await new MockTransport().getSessionSnapshot('sess_evalops_01'))
  const run = s.turns[4]!.run
  const view = render(
    <MemoryRouter>
      <Provider>
        <Timeline embedded run={run} />
        <EventDetails parts={[run.events.at(-1)!]} />
      </Provider>
    </MemoryRouter>,
  )
  expect(view.container.querySelector('.replyMarkdown')).toBeTruthy()
  expect(view.container.querySelector('.isolateText')).toBeNull()
  const events = s.turns[1]!.run.events.filter((e) => e.type === 'tool.finished')
  view.rerender(
    <MemoryRouter>
      <Provider>
        <Timeline embedded run={{ ...initial, events }} />
      </Provider>
    </MemoryRouter>,
  )
  expect(view.container.querySelector('.tool .isolateText')).toBeTruthy()
})
