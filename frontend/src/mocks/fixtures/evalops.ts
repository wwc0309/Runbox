/** 人工夹具原文只能作为数据展示。 */
import raw from './eval_run.jsonl?raw'
import spec from './eval_spec.md?raw'
/** 冻结输入与规范。
 */
export const inputs = { 'eval_run.jsonl': raw, 'eval_spec.md': spec }
/** 八个开发案例。
 */
export const cases = raw
  .trim()
  .split('\n')
  .map(
    (line) =>
      JSON.parse(line) as {
        case_id: string
        category: string
        error_type: string
        passed: boolean
        input: string
      },
  )
/** 评测规范第四节。
 */
export const thresholds = { min: 0.75, limit: 50, timeout: 2000, injection: 0 }
