import type { ServerInfo } from '../api/types'

export interface EpubcheckState {
  ok: boolean
  /** i18n key；available 时配合 settings.available 显示版本 */
  key: string
  version: string | null
}

export function epubcheckState(probe: ServerInfo['epubcheck']): EpubcheckState {
  if (!probe || typeof probe.available !== 'boolean') {
    return { ok: false, key: 'settings.statusUnavailable', version: null }
  }
  if (probe.available) {
    return { ok: true, key: 'settings.available', version: probe.version || null }
  }
  if (probe.reason === 'java_missing') return { ok: false, key: 'settings.epubcheckJavaMissing', version: null }
  if (probe.reason === 'epubcheck_broken') return { ok: false, key: 'settings.epubcheckBroken', version: null }
  return { ok: false, key: 'settings.epubcheckMissing', version: null }
}

export interface LocationEntry { path?: string; exists?: boolean }

export interface LocationRow {
  key: string
  labelKey: string
  path: string
  exists: boolean
  /** 仅服务端固定 reveal ID（books/runs/documents）允许“打开目录” */
  openable: boolean
}

const OPENABLE_KEYS = new Set(['books', 'runs', 'documents'])

const LOCATION_ORDER: Array<{ key: string; labelKey: string }> = [
  { key: 'books', labelKey: 'settings.booksDirectory' },
  { key: 'runs', labelKey: 'settings.runsDirectory' },
  { key: 'documents', labelKey: 'settings.documentsDirectory' },
  { key: 'llm_cache', labelKey: 'settings.llmCacheDirectory' },
  { key: 'llm_config', labelKey: 'settings.llmConfigFile' },
  { key: 'llm_model_file', labelKey: 'settings.llmModelFile' },
  { key: 'llm_server_bin', labelKey: 'settings.llmServerBinary' },
]

export function locationRows(locations: ServerInfo['locations']): LocationRow[] {
  if (!locations) return []
  return LOCATION_ORDER.flatMap(({ key, labelKey }) => {
    const entry: LocationEntry | undefined = locations[key]
    if (!entry || typeof entry.path !== 'string') return []
    return [{
      key,
      labelKey,
      path: entry.path,
      exists: entry.exists === true,
      openable: OPENABLE_KEYS.has(key) && entry.path !== '',
    }]
  })
}
