/** 原始产物与独立摘要。 */
import metrics from '../artifacts/metrics.json?raw'
import csv from '../artifacts/failure_distribution.csv?raw'
import report from '../artifacts/report.md?raw'
import png from '../artifacts/failure_distribution.png'
import summary from '../artifacts/summary.json'
/** 真实归档核验信息。
 */
export const evidence = summary
/** 原始预览源。
 */
export const products: Record<string, string> = {
  'metrics.json': metrics,
  'failure_distribution.csv': csv,
  'report.md': report,
  'failure_distribution.png': png,
}
