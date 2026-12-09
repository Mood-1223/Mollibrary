import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'

const root = mkdtempSync(join(tmpdir(), 'mollibrary-ui2-e2e-'))
const require = createRequire(import.meta.url)
const playwrightCli = join(dirname(require.resolve('playwright')), 'cli.js')

try {
  const result = spawnSync(process.execPath, [playwrightCli, 'test'], {
    stdio: 'inherit',
    env: { ...process.env, MOLLIBRARY_E2E_ROOT: root },
  })
  if (result.error) {
    process.stderr.write(`${result.error.message}\n`)
    process.exitCode = 1
  } else {
    process.exitCode = result.status ?? 1
  }
} finally {
  // Playwright writes .last-run.json after globalTeardown, so clean after its CLI exits.
  rmSync(root, { recursive: true, force: true })
}
