import path from 'node:path'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

const FINDER_TARGET = process.env.VITE_FINDER_TARGET || 'http://127.0.0.1:44881'

export default defineConfig({
  base: '/',
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  build: {
    outDir: '../tools/web-dist',
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ['react', 'react-dom', 'react-router-dom', '@tanstack/react-query', 'zustand'],
          ui: ['lucide-react', '@radix-ui/react-dialog', '@radix-ui/react-tabs', 'sonner'],
        },
      },
    },
  },
  server: {
    host: true,
    port: 5173,
    proxy: {
      '/api': { target: FINDER_TARGET, changeOrigin: true },
      '/play': { target: FINDER_TARGET, changeOrigin: true },
      '/s/': { target: FINDER_TARGET, changeOrigin: true },
      '/hls': { target: FINDER_TARGET, changeOrigin: true },
      '/stream': { target: FINDER_TARGET, changeOrigin: true },
      '/login': { target: FINDER_TARGET, changeOrigin: true },
      '/logout': { target: FINDER_TARGET, changeOrigin: true },
      '/manifest.webmanifest': { target: FINDER_TARGET, changeOrigin: true },
    },
  },
})
