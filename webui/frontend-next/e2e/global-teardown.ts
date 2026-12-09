import { basename } from 'node:path'
import { rmSync } from 'node:fs'

export default function globalTeardown(): void {
  const root = process.env.MOLLIBRARY_E2E_ROOT
  if (!root || !basename(root).startsWith('mollibrary-ui2-e2e-')) return
  rmSync(root, { recursive: true, force: true })
}
