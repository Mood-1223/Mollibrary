import { randomInt } from 'node:crypto'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { defineConfig } from '@playwright/test'

const testRoot = process.env.MOLLIBRARY_E2E_ROOT
  ?? mkdtempSync(resolve(tmpdir(), 'mollibrary-ui2-e2e-'))
const port = Number(process.env.MOLLIBRARY_E2E_PORT) || randomInt(20000, 45000)
const baseURL = `http://127.0.0.1:${port}`
const repoRoot = resolve(process.cwd(), '../..')
const python = process.env.MOLLIBRARY_PYTHON ?? resolve(
  repoRoot,
  process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python',
)

process.env.MOLLIBRARY_E2E_ROOT = testRoot
process.env.MOLLIBRARY_E2E_PORT = String(port)

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.spec.ts',
  globalTeardown: './e2e/global-teardown.ts',
  outputDir: resolve(testRoot, 'playwright-results'),
  fullyParallel: false,
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 7_000 },
  reporter: 'line',
  use: {
    baseURL,
    browserName: 'chromium',
    headless: true,
    launchOptions: { channel: 'chrome', args: ['--no-proxy-server'] },
  },
  webServer: {
    command: `"${python}" e2e/server.py`,
    cwd: process.cwd(),
    url: `${baseURL}/next/`,
    timeout: 30_000,
    reuseExistingServer: false,
    gracefulShutdown: { signal: 'SIGTERM', timeout: 3_000 },
    stdout: 'ignore',
    stderr: 'pipe',
    env: {
      ...process.env,
      MOLLIBRARY_E2E_ROOT: testRoot,
      MOLLIBRARY_E2E_PORT: String(port),
      BBM_WEBUI_BOOKS_DIR: resolve(testRoot, 'books'),
      BBM_WEBUI_LOG_DIR: resolve(testRoot, 'logs'),
    },
  },
})
