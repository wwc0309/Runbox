/** 真实 Chromium 操作鼠标、键盘和路由，逐项检查工作台状态。 */
import { test, expect, type Page } from '@playwright/test'
import { resolve } from 'node:path'
const errors = new WeakMap<Page, string[]>()
test.beforeEach(async ({ page }) => {
  const messages: string[] = []
  errors.set(page, messages)
  page.on('pageerror', (e) => {
    messages.push(e.message)
    console.log(e.message)
  })
  page.on('console', (m) => {
    if (m.type() === 'error' || (m.type() === 'warning' && /unique|key=|each child/i.test(m.text()))) {
      messages.push(m.text())
      console.log(m.text().slice(0, 300))
    }
  })
  page.on('request', (r) => {
    if (/^https?:/.test(r.url()) && !r.url().startsWith('http://127.0.0.1:4198/')) messages.push(r.url())
  })
})
test.afterEach(({ page }) => {
  expect(errors.get(page)).toEqual([])
})
const button = (p: Page, name: string) => p.getByRole('button', { name, exact: true })
async function start(p: Page, name: string, fault?: string) {
  await p.goto('/settings')
  await p.getByLabel('演示场景', { exact: false }).first().selectOption(name)
  if (fault) await p.getByLabel('故障类型').selectOption(fault)
  await p.getByLabel('新运行播放倍速').selectOption('4')
  await button(p, '启动场景').click()
  await expect(p).toHaveURL(/runs\/run_/)
}
async function hold(p: Page, ms: number) {
  const b = button(p, '按住批准').first()
  await b.scrollIntoViewIfNeeded()
  const box = (await b.boundingBox())!
  await p.mouse.move(box.x + 20, box.y + 12)
  await p.mouse.down()
  await p.waitForTimeout(ms)
  await p.mouse.up()
}
test('完整播放与四份产物', async ({ page: p }) => {
  await start(p, 's1-task1-live')
  await expect(p.locator('[title=completed]').first()).toBeVisible({ timeout: 20000 })
  await expect(p.getByTestId('repair')).toHaveCount(1)
  await expect(p.getByText('✓ 自修')).toBeVisible()
  await p.getByRole('link', { name: '工作区', exact: true }).click()
  for (const [file, text] of [
    ['metrics.json', 'total_cases'],
    ['failure_distribution.csv', 'error_type'],
    ['failure_distribution.png', '840 × 504'],
    ['report.md', '统计值'],
  ] as const) {
    await p.getByRole('link', { name: file, exact: true }).click()
    await expect(p.getByText(text, { exact: false }).first()).toBeVisible()
    if (file.endsWith('png'))
      await expect(p.getByAltText('失败分布')).toHaveJSProperty('naturalWidth', 840)
  }
})
test('重建待审、提前松手、签发、幂等和晋级', async ({ page: p }) => {
  await p.goto('/approvals?id=run_e54c-v1')
  await expect(button(p, '按住批准')).toBeEnabled()
  await p.reload()
  await hold(p, 300)
  await expect(button(p, '按住批准')).toBeEnabled()
  await hold(p, 1370)
  await expect(p.getByText('HMAC 已签发')).toBeVisible()
  await button(p, '重复提交').click()
  await expect(p.getByText(/未重复触发/)).toBeVisible()
  await p.goto('/runs/run_e54c')
  await expect(p.getByText(/87.50% · 晋级/)).toBeVisible()
  await p.getByRole('link', { name: '查看对比' }).click()
  await expect(p.getByText('晋级', { exact: true })).toBeVisible()
})
test('过期后禁止操作', async ({ page: p }) => {
  await start(p, 's3x-approval-faults', 'TTL 过期')
  await expect(button(p, '按住批准')).toBeEnabled()
  await expect(p.getByText('已过期 · 需重新发起').first()).toBeVisible()
  await expect(button(p, '按住批准')).toBeDisabled()
})
test('缺失冻结项时阻断', async ({ page: p }) => {
  await p.goto('/approvals?id=run_c316-v1')
  await expect(p.getByText(/策略禁止批准/)).toBeVisible()
  await expect(button(p, '按住批准')).toBeDisabled()
})
test('回放禁止写入', async ({ page: p }) => {
  await p.goto('/runs/run_e54c')
  await p.getByRole('button', { name: /Trace ·/ }).click()
  await button(p, '上一事件').click()
  await expect(p.getByText('离线回放 · 0 Token')).toBeVisible()
  await expect(button(p, '取消')).toBeDisabled()
})
test('减少动态效果禁用循环', async ({ page: p }) => {
  await p.emulateMedia({ reducedMotion: 'reduce' })
  await p.goto('/runs/run_e54c')
  await expect(button(p, '按住批准')).toBeVisible()
  expect(
    await p.evaluate(
      () => document.getAnimations().filter((x) => x.effect?.getTiming().iterations === Infinity).length,
    ),
  ).toBe(0)
})
test('审计证据定位旧版', async ({ page: p }) => {
  await p.goto('/runs/run_68e7')
  await button(p, 'report.md#L21-L24').click()
  await expect(p.locator('.flash')).toHaveCount(4)
  await expect(p.locator('.flash').first()).toContainText('检索整体失效')
})
for (const theme of ['dark', 'light'])
  test('页面截图 ' + theme, async ({ page: p }) => {
    await p.goto('/runs')
    await expect(button(p, '新建运行')).toBeVisible()
    if (theme === 'light') {
      await button(p, '切换主题').click()
      await p.mouse.move(700, 40)
      await p.keyboard.press('Tab')
      await p.locator('body').click({ position: { x: 800, y: 40 } })
    }
    for (const [key, path, token] of [
      ['runs', '/runs', '全部运行'],
      ['approval', '/approvals?id=run_e54c-v1', '冻结必禁集合'],
      ['workbench', '/runs/run_bd82', '执行时间线'],
      ['audit', '/runs/run_68e7', '最新审计'],
      ['files', '/runs/run_bd82/files?path=artifacts%2Ffailure_distribution.png', '840 × 504'],
      ['registry', '/registry', '对账状态'],
      ['gate', '/registry/reg_41b2', '门禁检查'],
      ['trace', '/runs/run_bd82/trace', 'Span 详情'],
      ['settings', '/settings', '开发与演示'],
    ] as const) {
      await p.goto(path)
      await expect(p.getByText(token, { exact: false }).first()).toBeVisible()
      await p.evaluate(() => document.fonts.ready)
      await p.waitForTimeout(800)
      await p.screenshot({
        path: resolve('docs/screenshots/' + theme + '-' + key + '.png'),
        animations: 'disabled',
      })
    }
  })

test('归档自修与只读回放截图', async ({ page: p }) => {
  await p.goto('/runs/run_bd82')
  await p.getByText('✓ 自修').first().scrollIntoViewIfNeeded()
  await p.evaluate(() => document.fonts.ready)
  await p.waitForTimeout(600)
  await p.screenshot({ path: resolve('docs/screenshots/dark-repair.png'), animations: 'disabled' })
  await p.getByRole('button', { name: /Trace ·/ }).click()
  await button(p, '上一事件').click()
  await expect(p.locator('header.top .source')).toHaveText('REPLAY')
  await p.waitForTimeout(600)
  await p.screenshot({ path: resolve('docs/screenshots/dark-replay.png'), animations: 'disabled' })
})
