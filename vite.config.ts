/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { cloudflare } from '@cloudflare/vite-plugin'
import { sites } from './build/sites-vite-plugin'
import {
  applyLocalV2Identity,
  localV2BridgeEnabled,
  localV2DevTarget,
} from './build/local-v2-proxy'

const manualChunks: Record<string, string[]> = {
  'leaflet': ['leaflet', 'react-leaflet'],
  'geo-data': ['src/data/us-states-10m.json'],
  'screening-engine': ['src/data/', 'src/lib/scoring.ts', 'src/lib/geometry.ts', 'src/lib/valuation.ts'],
}

function getManualChunk(id: string): string | undefined {
  for (const [chunkName, modules] of Object.entries(manualChunks)) {
    if (modules.some(mod => id.includes(mod))) return chunkName
  }
}

// https://vite.dev/config/
export default defineConfig(({ command }) => ({
  plugins: [
    react(),
    ...(command === 'build'
      ? [
          sites(),
          cloudflare({
            viteEnvironment: { name: 'server' },
            config: {
              main: './worker/index.ts',
              compatibility_date: '2026-07-27',
              compatibility_flags: ['nodejs_compat'],
              assets: {
                binding: 'ASSETS',
                not_found_handling: 'single-page-application',
              },
            },
          }),
        ]
      : []),
  ],
  build: {
    rollupOptions: {
      output: {
        manualChunks: getManualChunk,
      },
    },
  },
  server: command === 'serve' && localV2BridgeEnabled(process.env.LANDLENS_ENABLE_LOCAL_V2_BRIDGE)
    ? {
        proxy: {
          '/api/v2': {
            target: localV2DevTarget(process.env.LANDLENS_LOCAL_V2_API_URL),
            changeOrigin: false,
            configure(proxy) {
              proxy.on('proxyReq', applyLocalV2Identity)
            },
          },
        },
      }
    : undefined,
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    exclude: ['e2e/**', 'node_modules/**', 'dist/**'],
  },
}))
