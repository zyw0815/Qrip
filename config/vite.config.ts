import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

const projectRoot = path.resolve(__dirname, '..')

export default defineConfig(({ command }) => ({
  root: projectRoot,
  // The renderer and Electron use one Qobuz diagnostic allowlist (#159).
  esbuild: { include: /\.([cm]?ts|[jt]sx)$/ },
  css: { postcss: path.resolve(__dirname) },
  plugins: [react(), {
    name: 'qrip-local-content-policy',
    transformIndexHtml() {
      // Vite's refresh preamble needs inline script only in development.
      // Packaged account UI accepts its own scripts, never eval/remote JS (#101).
      const policy = [
        "default-src 'self'",
        `script-src 'self'${command === 'serve' ? " 'unsafe-inline'" : ''}`,
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: https:",
        "font-src 'self' data:",
        `connect-src http://127.0.0.1:* http://localhost:*${command === 'serve' ? ' ws://127.0.0.1:* ws://localhost:*' : ''}`,
        "object-src 'none'", "base-uri 'none'", "form-action 'none'", "frame-src 'none'",
      ].join('; ')
      return [{ tag: 'meta', attrs: { 'http-equiv': 'Content-Security-Policy', content: policy }, injectTo: 'head-prepend' }]
    },
  }],
  resolve: {
    alias: { '@': path.resolve(projectRoot, 'src') }
  },
  base: './',
  server: { port: 5173 },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
}))
