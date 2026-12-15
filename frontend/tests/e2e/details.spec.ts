/** 演示故障、按键和长列表性能抽样，所有输入仅在隔离浏览器上下文有效。 */
import { expect, test } from '@playwright/test'
test('拒绝必须给出理由且刷新保留', async ({ page }) => {
  await page.goto('/approvals')
  await page.getByRole('button', { name: '拒绝', exact: true }).click()
  const send = page.getByRole('button', { name: '确认拒绝' })
  await expect(send).toBeDisabled()
  await page.getByLabel('拒绝原因').fill('需要补充逐例分析')
  await send.click()
  await expect(page.getByText('已拒绝 · 需要补充逐例分析')).toBeVisible()
  await page.reload()
  await expect(page.getByText('已拒绝 · 需要补充逐例分析')).toBeVisible()
})
test('审批作废保留新版本入口', async ({ page }) => {
  await page.goto('/settings')
  await page.getByLabel('演示场景').selectOption('s3x-approval-faults')
  await page.getByLabel('故障类型').selectOption('版本作废')
  await page.getByRole('button', { name: '启动场景' }).click()
  await page.getByText('查看新版本').click()
  await expect(page.getByText(/v2/).first()).toBeVisible()
  await expect(page.getByRole('button', { name: '按住批准' })).toBeEnabled()
})
test('窄屏抽屉与命令定位', async ({ page }) => {
  await page.setViewportSize({ width: 1120, height: 820 })
  await page.goto('/runs/run_bd82')
  await expect(page.getByText('执行时间线')).toBeVisible()
  await expect(page.getByText('事件详情')).toHaveCount(0)
  await page.keyboard.press(']')
  await expect(page.getByText('事件详情')).toBeVisible()
  await page.keyboard.press('Control+k')
  await page.getByRole('combobox').fill('case_004')
  await page.keyboard.press('Enter')
  await expect(page.locator('.flash').first()).toContainText('case_004')
  await page.setViewportSize({ width: 980, height: 800 })
  await expect(page.getByText(/请使用更宽的窗口/)).toBeVisible()
})
test('千条事件滚动采样', async ({ page }) => {
  await page.goto('/runs/run_bd82')
  await expect(page.getByText('执行时间线')).toBeVisible()
  // 只用开发服务器的模块注入测试事件，不给生产包留下调试接口。
  const measurement = await page.evaluate(async () => {
    const url = '/src/stores/runStore.ts'
    const { live } = await import(url)
    const s = live.getState().s
    const events = Array.from({ length: 1000 }, (_, i) => ({
      seq: i + 1,
      event_schema: 1,
      run_id: s.run_id,
      ts: s.updated_at,
      type: 'notice',
      source: 'mock',
      payload: { kind: 'retry', text: '第 ' + (i + 1) + ' 次 · 等待 120 ms' },
    }))
    live.setState({ s: { ...s, events, lastSeq: events.length } })
    const node = document.querySelector<HTMLElement>('[data-testid=timeline]')!
    const frame = () => new Promise<number>((resolve) => requestAnimationFrame(resolve))
    await frame()
    await frame()
    node.scrollTop = 0
    await new Promise((r) => setTimeout(r, 500))
    const idleStart = await frame()
    for (let n = 0; n < 60; n++) await frame()
    const idle = ((60000 / ((await frame()) - idleStart)) * 61) / 60
    const start = await frame()
    let end = start
    for (let i = 1; i <= 120; i++) {
      node.scrollTop = i * 24
      end = await frame()
    }
    return {
      idle,
      fps: Math.round((120000 / (end - start)) * 10) / 10,
      rows: node.querySelectorAll('[data-seq]').length,
      height: node.scrollHeight,
    }
  })
  console.log('千条事件滚动', measurement)
  expect(measurement.height).toBeGreaterThan(50000)
  expect(measurement.rows).toBeLessThan(100)
})
