/** 前端构建入口，禁止自动加载本机环境文件。 */
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'
export default defineConfig({
  envDir: false,
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/yaml/')) return 'yaml-parser'
          if (id.includes('/node_modules/react-dom/')) return 'react-dom'
        },
      },
    },
  },
  plugins: [react(), tailwind()],
  define: { __BUILD__: JSON.stringify(new Date().toISOString()) },
  test: { include: ['tests/unit/**/*.test.ts*'], environment: 'jsdom' },
})
