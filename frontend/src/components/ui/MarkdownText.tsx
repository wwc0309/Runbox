/** 对话与模型输出共用的无网络 Markdown 渲染边界。 */
import Markdown from 'react-markdown'
import gfm from 'remark-gfm'
/** 仅给纯文本标识符补充等宽强调，避免改写模型生成的代码或链接。
 * @param p 完整的回复正文
 * @returns 禁用原生 HTML、链接跳转和图片请求的排版内容
 */
export default function MarkdownText({ text }: { text: string }) {
  const value = /[`~[<>]|^ {4}/m.test(text)
    ? text
    : text.replace(
        /\b(case_\d+|max_output_chars|export_secrets|[a-z_]+\.(?:ya?ml|jsonl?|csv|md|png))\b/g,
        '`$1`',
      )
  return (
    <div className="replyMarkdown">
      <Markdown
        skipHtml
        remarkPlugins={[gfm]}
        components={{ img: () => null, a: ({ children }) => <span>{children}</span> }}
      >
        {value}
      </Markdown>
    </div>
  )
}
