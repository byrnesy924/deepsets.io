import { defineConfig, devices } from '@playwright/test';

const DEV_PORT = 4173;
const PREVIEW_PORT = 4174;
// Node globals without pulling in @types/node for one line (this file runs in Node).
declare const process: { env: Record<string, string | undefined> };
const CI = !!process.env.CI;

// Locally: the installed Microsoft Edge (channel 'msedge'), no browser download needed. In CI
// (Linux runners): Playwright's bundled Chromium. SwiftShader gives headless runs a software
// WebGL implementation for Sigma either way.
// Tests start as returning visitors (no first-visit welcome popup); welcome.spec.ts opts out.
const returningVisitor = (port: number) => ({
  cookies: [],
  origins: [
    {
      origin: `http://localhost:${port}`,
      localStorage: [{ name: 'deepsets-welcomed', value: '1' }],
    },
  ],
});

const browser = {
  ...devices[CI ? 'Desktop Chrome' : 'Desktop Edge'],
  ...(CI ? {} : { channel: 'msedge' }),
  // The intro zoom and camera flights would make every test wait on an animation; the code
  // jumps instead under reduced motion (the animation itself is checked by eye).
  contextOptions: { reducedMotion: 'reduce' as const },
  launchOptions: { args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] },
};

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  // Every page renders WebGL in software (SwiftShader) against the on-demand dev server; at
  // the default (half the cores = 8) first loads timed out. 4 is stable and still quick.
  workers: 4,
  retries: CI ? 1 : 0,
  forbidOnly: CI,
  reporter: CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  projects: [
    {
      // Behaviour tests on the dev server.
      name: 'app',
      testIgnore: /production\.spec\.ts/,
      use: {
        ...browser,
        baseURL: `http://localhost:${DEV_PORT}`,
        storageState: returningVisitor(DEV_PORT),
      },
    },
    {
      // The production build under the production security headers (vite preview).
      // Needs `npm run build` first.
      name: 'production',
      testMatch: /production\.spec\.ts/,
      use: {
        ...browser,
        baseURL: `http://localhost:${PREVIEW_PORT}`,
        storageState: returningVisitor(PREVIEW_PORT),
      },
    },
  ],
  webServer: [
    {
      command: `npx vite --port ${DEV_PORT} --strictPort`,
      url: `http://localhost:${DEV_PORT}`,
      reuseExistingServer: !CI,
    },
    {
      command: `npx vite preview --port ${PREVIEW_PORT} --strictPort`,
      url: `http://localhost:${PREVIEW_PORT}`,
      reuseExistingServer: !CI,
    },
  ],
});
