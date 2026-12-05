import { describe, expect, it } from 'vitest'
import { sanitizeApiBaseForBackup } from '../src/lib/settings-backup'

describe('sanitizeApiBaseForBackup', () => {
  it('removes userinfo, secret query parameters, and fragments while keeping ordinary parameters', () => {
    const result = sanitizeApiBaseForBackup(
      'https://alice:hunter2@gateway.example/v1?api-version=2026-01&api_key=abc123&region=west#token-fragment',
    )

    expect(result).toBe('https://gateway.example/v1?api-version=2026-01&region=west')
    expect(result).not.toMatch(/alice|hunter2|abc123|token-fragment/)
  })

  it('omits malformed or non-HTTP endpoints rather than risking a credential leak', () => {
    expect(sanitizeApiBaseForBackup('not a URL?token=private')).toBe('')
    expect(sanitizeApiBaseForBackup('ftp://gateway.example/path')).toBe('')
  })
})
