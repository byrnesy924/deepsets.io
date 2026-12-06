import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';
import { defineConfig } from 'vitest/config';
import { headersFile, securityHeaders } from './security/securityHeaders';

// The production security headers on `vite preview`, so the CSP e2e test checks the real build
// under the real policy. Not on the dev server: its hot reload injects inline scripts that this
// CSP rightly blocks.

/**
 * Files for Cloudflare's static-asset upload (`wrangler deploy` reads dist/):
 * - `_headers`: security headers on every asset, long cache on hashed assets;
 * - `.assetsignore`: don't upload the local-dev graph copies Vite carries over from public/
 *   (the real graph is served from R2 by the Worker at /graph/*).
 */
function cloudflareFiles(): Plugin {
  return {
    name: 'cloudflare-files',
    apply: 'build',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: '_headers', source: headersFile() });
      this.emitFile({ type: 'asset', fileName: '.assetsignore', source: 'data/\ngraph/\n' });
    },
  };
}

// Sigma + graphology are split into their own chunk automatically, because GraphCanvas is
// loaded with a dynamic import() (React.lazy). The page shell paints before they download.
// `npm run dev -- --mode published` sends the chat to /api/v1 (src/config.ts). Locally that goes
// to the back end run with uvicorn (src/chat/app.py docstring), adding the secret the Worker
// would add in production. `dev` is the local secret, not the real one.
const localChatBackend = {
  '/api': {
    target: 'http://localhost:8000',
    headers: { 'X-Origin-Secret': 'dev' },
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss(), cloudflareFiles()],
  build: { target: 'es2022' },
  server: { proxy: localChatBackend },
  preview: { headers: { ...securityHeaders } },
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts', 'worker/**/*.test.ts', 'security/**/*.test.ts'],
  },
});
