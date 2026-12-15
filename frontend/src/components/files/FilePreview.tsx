/** 按行读取文件，隔离外部数据，禁止 Markdown 请求外部图片。 */
import { useState, lazy, Suspense } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ZoomIn, ZoomOut, Image as ImageIcon } from 'lucide-react'
import Markdown from 'react-markdown'
import gfm from 'remark-gfm'
import { api } from '../../core/transport'
import { useView } from '../../stores/runStore'
import { Load, Id, Untrusted } from '../ui/common'
import { num, time } from '../../lib/format'
const Code = lazy(() => import('./CodeView'))
function CsvTable({ text, json }: { text: string; json: boolean }) {
  const [sort, set] = useState(''),
    [asc, flip] = useState(true)
  const lines = text.trim().split(/\r?\n/)
  const keys = json
    ? [
        'case_id',
        'category',
        'passed',
        'latency_ms',
        'error_type',
        'input',
        'expected',
        'prediction',
        'tool_trace',
      ]
    : lines.shift()!.split(',')
  const data: Record<string, unknown>[] = lines.map((l) =>
    json ? JSON.parse(l) : Object.fromEntries(l.split(',').map((v, i) => [keys[i], v])),
  )
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {keys.map((k) => (
              <th key={k}>
                <button
                  className="ghost"
                  onClick={() => {
                    set(k)
                    flip(k !== sort || !asc)
                  }}
                >
                  {k}
                  {sort === k ? (asc ? ' ↑' : ' ↓') : ' ↕'}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data
            .sort(
              (a, b) =>
                String(a[sort]).localeCompare(String(b[sort]), 'zh', { numeric: true }) * (asc ? 1 : -1),
            )
            .map((r, i) => (
              <tr key={i}>
                {keys.map((k) => (
                  <td key={k}>
                    {k === 'passed' ? (
                      <span className={'pill ' + (r[k] ? 'success' : 'danger')}>
                        {r[k] ? '通过' : '失败'}
                      </span>
                    ) : k === 'case_id' ? (
                      <Link
                        className="link"
                        to={
                          '?path=eval_run.jsonl' +
                          (new URLSearchParams(location.search).has('from_session')
                            ? '&from_session=' +
                              encodeURIComponent(
                                new URLSearchParams(location.search).get('from_session')!,
                              )
                            : '') +
                          '#L' +
                          String(Number(String(r[k]).slice(-3)))
                        }
                      >
                        {String(r[k])}
                      </Link>
                    ) : typeof r[k] === 'object' ? (
                      JSON.stringify(r[k])
                    ) : (
                      String(r[k])
                    )}
                  </td>
                ))}
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  )
}
/** 二进制接口只返回凭据时绝不把占位文本当成 URL。仅允许本地像素流及同源地址。
 * @param p 图像源与归档元数据
 * @returns 画布或文件凭据
 */
export function ImageViewer({
  url,
  file,
}: {
  url: string
  file: Pick<import('../../domain/api').FileNode, 'path' | 'size' | 'sha256'>
}) {
  const [broken, fail] = useState(false)
  const [width, measure] = useState(0),
    [height, setHeight] = useState(0)
  const asset =
    URL.canParse(url, location.href) && new URL(url, location.href).origin === location.origin
  const valid = /^data:image\//i.test(url) || (/^([/]|blob:|https?:)/i.test(url) && asset)
  const [scale, set] = useState(0)
  if (!valid || broken)
    return (
      <section className="summaryPanel stack">
        <ImageIcon />
        <b>{file.path.split('/').pop()}</b>
        <small>PNG · {num(file.size)} B</small>
        <div className="between">
          SHA-256 <Id hash v={file.sha256} />
        </div>
        <p>
          {url === '[PNG 图像]'
            ? 'PNG 二进制产物已落盘并通过 SHA-256 校验，公开文本接口不内联原始像素流'
            : '当前图像无法预览，可通过文件摘要核对产物。'}
        </p>
      </section>
    )
  return (
    <div className="stack">
      <div className="row flex-wrap">
        <button onClick={() => set(0)}>适应窗口</button>
        <button onClick={() => set(1)}>1:1</button>
        <button aria-label="放大" onClick={() => set(Math.min(4, (scale || 1) + 0.25))}>
          <ZoomIn />
        </button>
        <button aria-label="缩小" onClick={() => set(Math.max(0.25, (scale || 1) - 0.25))}>
          <ZoomOut />
        </button>
        {width > 0 && (
          <small>
            {width} × {height}
          </small>
        )}
      </div>
      <div className="overflow-auto imageFrame">
        <img
          alt="失败分布"
          onError={() => fail(true)}
          onLoad={(e) => {
            measure(e.currentTarget.naturalWidth)
            setHeight(e.currentTarget.naturalHeight)
          }}
          style={{
            width: scale && width ? width * scale : '100%',
            maxWidth: scale ? 'none' : width || '100%',
          }}
          src={url}
        />
      </div>
    </div>
  )
}
/** 同时用于独立工作区和侧栏，按内容摘要查询。
 * @param p 路径及证据定位
 * @returns 文件预览
 */
export default function FilePreview({
  path,
  line = 0,
  end = line,
  hash,
}: {
  path: string
  line?: number
  end?: number
  hash?: string
}) {
  const s = useView(),
    ext = path.split('.').pop()!,
    json = ext === 'jsonl'
  const [table, toggle] = useState(false),
    [raw, set] = useState(!!line),
    [limit, more] = useState(Math.max(200, end))
  const version = hash || s.files.find((f) => f.path === path)?.sha256
  const q = useQuery({
    queryKey: ['file', s.run_id, path, version, limit],
    queryFn: () => api.readFile(s.run_id, path, { start_line: 1, end_line: limit }, version),
  })
  const f = q.data,
    text = f?.content ?? ''
  return (
    <Load q={q}>
      {f && (
        <div className="stack">
          <div className="between flex-wrap">
            <h3 className="break-all">{path.split('/').pop()}</h3>
          </div>
          <div className="row flex-wrap">
            <Id v={f.sha256} hash />
            <Id v={s.run_id} />
            <small>
              {f.protection} · 步 {f.step} · {num(f.size)} B · {time(f.modified)}
            </small>
          </div>
          {json && <button onClick={() => toggle(!table)}>{table ? '源码' : '表格视图'}</button>}
          {ext === 'md' && <button onClick={() => set(!raw)}>{raw ? '渲染文档' : '查看原文'}</button>}
          <Suspense fallback={<div className="skeleton" />}>
            {ext === 'png' ? (
              <ImageViewer key={f.sha256} file={f} url={text} />
            ) : (
              <Untrusted>
                {ext === 'csv' || table ? (
                  <CsvTable text={text} json={json} />
                ) : ext === 'md' && !raw ? (
                  <article className="prose">
                    <Markdown
                      remarkPlugins={[gfm]}
                      skipHtml
                      components={{ img: () => null, a: ({ children }) => <span>{children}</span> }}
                    >
                      {text}
                    </Markdown>
                  </article>
                ) : (
                  <Code
                    text={text}
                    lang={json ? 'json' : ext === 'md' ? 'markdown' : ext === 'log' ? 'text' : ext}
                    line={line}
                    end={end}
                  />
                )}
              </Untrusted>
            )}
          </Suspense>
          {ext !== 'png' && limit < f.total_lines && (
            <button onClick={() => more(limit + 200)}>加载更多 · 剩余 {f.total_lines - limit} 行</button>
          )}
        </div>
      )}
    </Load>
  )
}
