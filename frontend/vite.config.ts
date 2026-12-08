import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': 'http://localhost:8080',
      '/avatar': 'http://localhost:8080',
      '/volunteer_events.json': 'http://localhost:8080',
      '/volunteer_users.json': 'http://localhost:8080',
    },
  },
})
