import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // dev backend listens on :8766 (見 scripts/dev.sh)。
      // launchd-managed prod uvicorn 仍在 :8765，dev session 不會影響它。
      '/api': 'http://127.0.0.1:8766',
    },
  },
})
