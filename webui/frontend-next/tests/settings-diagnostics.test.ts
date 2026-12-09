import { describe, expect, it } from 'vitest'
import { epubcheckState, locationRows } from '../src/lib/settings-diagnostics'
import type { ServerInfo } from '../src/api/types'

describe('epubcheckState', () => {
  it('reports available with the detected version', () => {
    const state = epubcheckState({ available: true, java: true, found: true, version: '5.2.1', reason: '', source: 'exe' })
    expect(state.ok).toBe(true)
    expect(state.key).toBe('settings.available')
    expect(state.version).toBe('5.2.1')
  })

  it('never treats a Java-only environment as EPUBCheck available', () => {
    const state = epubcheckState({ available: false, java: true, found: false, version: null, reason: 'epubcheck_missing', source: null })
    expect(state.ok).toBe(false)
    expect(state.key).toBe('settings.epubcheckMissing')
  })

  it('maps java_missing and broken reasons to readable keys', () => {
    expect(epubcheckState({ available: false, java: false, found: false, version: null, reason: 'java_missing', source: null }).key)
      .toBe('settings.epubcheckJavaMissing')
    expect(epubcheckState({ available: false, java: true, found: true, version: null, reason: 'epubcheck_broken', source: 'exe' }).key)
      .toBe('settings.epubcheckBroken')
  })

  it('falls back to unavailable when the probe field is absent (older backend)', () => {
    expect(epubcheckState(undefined).key).toBe('settings.statusUnavailable')
  })
})

describe('locationRows', () => {
  it('orders all server-resolved locations and marks only fixed reveal IDs openable', () => {
    const locations: NonNullable<ServerInfo['locations']> = {
      books: { path: '/srv/books', exists: true },
      runs: { path: '/srv/runs', exists: true },
      documents: { path: '', exists: false },
      llm_cache: { path: '/srv/.llm-cache', exists: true },
      llm_config: { path: '/srv/local_model.json', exists: false },
      llm_model_file: { path: '', exists: false },
      llm_server_bin: { path: '/srv/llama-server', exists: true },
    }
    const rows = locationRows(locations)
    expect(rows.map((row) => row.key)).toEqual([
      'books', 'runs', 'documents', 'llm_cache', 'llm_config', 'llm_model_file', 'llm_server_bin',
    ])
    const byKey = Object.fromEntries(rows.map((row) => [row.key, row]))
    expect(byKey.books.openable).toBe(true)
    expect(byKey.runs.openable).toBe(true)
    expect(byKey.documents.openable).toBe(false)
    expect(byKey.llm_cache.openable).toBe(false)
    expect(byKey.llm_config.exists).toBe(false)
  })

  it('returns no rows when the server did not send locations', () => {
    expect(locationRows(undefined)).toEqual([])
    expect(locationRows({})).toEqual([])
  })
})
