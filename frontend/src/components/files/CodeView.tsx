/** 使用 Shiki 的 JavaScript 正则引擎，只加载三类本地语法。 */
import { createHighlighterCore } from 'shiki/core'
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Load, copy } from '../ui/common'
const highlighter = createHighlighterCore({
  engine: createJavaScriptRegexEngine(),
  themes: [import('shiki/themes/github-dark.mjs'), import('shiki/themes/github-light.mjs')],
  langs: [
    import('shiki/langs/json.mjs'),
    import('shiki/langs/yaml.mjs'),
    import('shiki/langs/markdown.mjs'),
  ],
})
/** 证据行定位后闪烁两次，源码仅渲染为普通文本。
 * @param p 源码与选中行范围
 * @returns 行号代码区
 */
export default function CodeView({
  text,
  lang,
  line = 0,
  end = line,
}: {
  text: string
  lang: string
  line?: number
  end?: number
}) {
  const q = useQuery({ queryKey: ['shiki'], queryFn: () => highlighter, staleTime: Infinity })
  const target = useRef<HTMLDivElement>(null),
    [params] = useSearchParams()
  useEffect(() => {
    target.current?.scrollIntoView({ block: 'center' })
  }, [q.data, line, end, params])
  const lines = q.data?.codeToTokens(text, {
    lang,
    theme: document.documentElement.classList.contains('light') ? 'github-light' : 'github-dark',
  }).tokens
  return (
    <Load q={q}>
      <div className="mono overflow-x-auto">
        {lines?.map((tokens, i) => (
          <div
            key={i}
            ref={i + 1 === line ? target : undefined}
            className={'codeLine ' + (i + 1 >= line && i + 1 <= end ? 'flash' : '')}
          >
            <button className="ghost" onClick={() => copy('#L' + (i + 1), '行号')}>
              {i + 1}
            </button>
            {tokens.map((t, j) => (
              <span key={j} style={{ color: t.color }}>
                {t.content}
              </span>
            ))}
          </div>
        ))}
      </div>
    </Load>
  )
}
