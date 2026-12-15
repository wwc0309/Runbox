/** Chromium 只连接本地构建，测试产物和浏览器全部留在工程内。 */
import { defineConfig } from '@playwright/test'
import { existsSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
const local = resolve('.cache/browser')
const shell = existsSync(local)
  ? readdirSync(local).find((x) => x.startsWith('chromium_headless_shell-'))
  : undefined
const exe = shell ? resolve(local, shell, 'chrome-win', 'headless_shell.exe') : ''
export default defineConfig({
  testDir: 'tests/e2e',
  timeout: 45000,
  expect: { timeout: 10000 },
  workers: 1,
  reporter: 'list',
  use: {
    browserName: 'chromium',
    launchOptions: { executablePath: existsSync(exe) ? exe : undefined },
    baseURL: 'http://127.0.0.1:4198',
    viewport: { width: 1520, height: 960 },
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
  },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port 4198 --strictPort',
    url: 'http://127.0.0.1:4198',
    timeout: 60000,
  },
})
