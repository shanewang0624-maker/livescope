import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 产物交给 Python aiohttp 托管：base 用相对根，路由由后端 SPA fallback 兜底。
export default defineConfig({
  plugins: [react()],
  base: '/',
  server: {
    port: 5173,
    // 开发期把 /api 透传给本地 aiohttp（18766），避免前端写死端口。
    proxy: {
      '/api': 'http://127.0.0.1:18766',
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
})
