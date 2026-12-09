import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const tokyo = fileURLToPath(new URL('./public/geo/areas.json', import.meta.url))

export default defineConfig({
  root: fileURLToPath(new URL('./vm', import.meta.url)),
  publicDir: fileURLToPath(new URL('./vm-public', import.meta.url)),
  base: '/',
  resolve: { alias: { '/src': fileURLToPath(new URL('./src', import.meta.url)) } },
  plugins: [
    react(),
    {
      name: 'existing-tokyo-boundaries',
      generateBundle() {
        this.emitFile({ type: 'asset', fileName: 'geo/tokyo.json', source: readFileSync(tokyo) })
      },
      configureServer(server) {
        server.middlewares.use('/geo/tokyo.json', (_req, res) => {
          res.setHeader('Content-Type', 'application/json')
          res.end(readFileSync(tokyo))
        })
      },
    },
  ],
  build: {
    outDir: fileURLToPath(new URL('./dist-vm', import.meta.url)),
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500,
  },
  server: { host: '127.0.0.1', port: 5174, proxy: { '/api': 'http://127.0.0.1:8766' } },
})
