import { del, get, post, put, uploadFile, withQuery } from './client'
import type {
  AppConfig,
  CacheInventory,
  BookMeta,
  BookGlossary,
  ResumeState,
  GlossaryTerm,
  BookRow,
  TrashRow,
  JapanesePage,
  JapaneseSaveResult,
  CloudProfilePayload,
  CloudProfilesResponse,
  ConfigUpdatePayload,
  DeleteBookResult,
  DocTaskStatus,
  ExportResult,
  LanguageRow,
  LocalModelCatalog,
  LocalModelHealth,
  LocalModelDevices,
  LocalModelSetupStatus,
  LocalModelStopResult,
  LogLinesResult,
  ModelVerificationPayload,
  ModelVerificationResult,
  ModelsFetchResult,
  OutputLocation,
  OutputNamingStyle,
  OutputRow,
  RenameOutputsResult,
  ScheduleStatus,
  ScheduleUpdatePayload,
  ServerInfo,
  SystemMetrics,
  TailscaleAccess,
  TaskHistoryPoint,
  TaskLogsResult,
  TaskStartPayload,
  TaskStatus,
  VersionRow,
} from './types'
import type { LayoutSettings } from '../lib/layout-presets'

export { ApiError, UnavailableError, downloadUrl } from './client'
export * from './types'
export { createTaskStream, createDocumentStream } from './sse'
export type { TaskStreamHandle, TaskStreamHandlers } from './sse'
export { documentApi } from './documents'
export type {
  DocumentBlock,
  DocumentOutput,
  DocumentPage,
  DocumentPageBlocks,
  DocumentReviewPages,
  DocumentRow,
  DocumentStartPayload,
  DocumentTaskStatus,
} from './documents'

export function coverUrl(name: string): string {
  return `/api/books/cover?name=${encodeURIComponent(name)}`
}

export const api = {
  info: () => get<ServerInfo>('/api/info'),
  tailscaleAccess: () => get<TailscaleAccess>('/api/network/tailscale'),
  saveTailscaleAccess: (enabled: boolean) => put<TailscaleAccess>('/api/network/tailscale', { enabled }),
  languages: () => get<LanguageRow[]>('/api/languages'),

  listBooks: (reindex = false) => get<BookRow[]>('/api/books', reindex ? { reindex } : undefined),
  organizeBooks: () => post<{ ok: boolean; moved_books: number; moved_files: number; skipped: string[]; folders: string[]; loose_remaining: number }>('/api/books/organize'),
  renameOutputs: (style?: OutputNamingStyle) =>
    post<RenameOutputsResult>('/api/books/rename-outputs', style ? { style } : {}),
  trash: () => get<TrashRow[]>('/api/books/trash'),
  restoreBook: (id: string) => post<{ ok: boolean; name: string }>(`/api/books/trash/${encodeURIComponent(id)}/restore`),
  purgeBook: (id: string) => del<{ ok: boolean }>(`/api/books/trash/${encodeURIComponent(id)}`),
  japanese: (name: string, edition: string, chapter: number, decisions: Record<string, number> = {}, review = false, shortPairs = false) =>
    review || shortPairs || Object.keys(decisions).length
      ? post<JapanesePage>('/api/books/japanese', { name, edition, chapter, decisions, review, short_pairs: shortPairs })
      : get<JapanesePage>('/api/books/japanese', { name, edition, chapter }),
  saveJapaneseStudy: (payload: {
    name: string
    edition: string
    kana: boolean
    loans: boolean
    short_pairs: boolean
    decisions: Record<string, number>
    format: 'epub' | 'azw3'
  }) => post<JapaneseSaveResult>('/api/books/japanese', { ...payload, save: true }),
  progress: (name: string) => get<ResumeState>('/api/books/progress', { name }),
  saveVersion: (book: string, label: string, progress = false) =>
    post<VersionRow>('/api/versions', { book, label, progress }),
  restoreVersion: (book: string, id: string) =>
    post<{ ok: boolean; backup: VersionRow | null }>(`/api/versions/${encodeURIComponent(id)}/restore`, { book }),
  uploadBook: (file: File, onProgress: (pct: number) => void, options?: { sourceOnly: boolean }) =>
    uploadFile<BookRow & { layout_output?: boolean }>(
      options?.sourceOnly ? '/api/books/upload?source_only=true' : '/api/books/upload', file, onProgress,
    ),
  deleteBook: (name: string) => post<DeleteBookResult>(withQuery('/api/books/trash', { name })),
  glossary: (name: string) => get<BookGlossary>('/api/books/terms', { name }),
  suggestTerms: (name: string, language: string, only_filelist: string, translate_tags: string) =>
    post<{ terms: GlossaryTerm[]; sample_chars: number }>('/api/books/terms/suggest', { name, language, only_filelist, translate_tags }),
  saveTerms: (name: string, language: string, revision: string, terms: GlossaryTerm[]) =>
    put<{ ok: boolean; count: number; revision: string }>('/api/books/terms', { name, language, revision, terms }),
  bookMeta: (name: string) => get<BookMeta>('/api/books/toc', { name }),

  taskStatus: () => get<TaskStatus>('/api/task/status'),
  taskLogs: (limit = 400) => get<TaskLogsResult>('/api/task/logs', { limit }),
  taskHistory: () => get<{ points: TaskHistoryPoint[] }>('/api/task/history'),
  startTask: (payload: TaskStartPayload) => post<TaskStatus>('/api/task/start', payload),
  stopTask: () => post<TaskStatus>('/api/task/stop'),
  config: () => get<AppConfig>('/api/config'),
  saveConfig: (payload: ConfigUpdatePayload) => put<AppConfig>('/api/config', payload),
  cloudProfiles: () => get<CloudProfilesResponse>('/api/cloud-profiles'),
  createCloudProfile: (payload: CloudProfilePayload) =>
    post<CloudProfilesResponse>('/api/cloud-profiles', payload),
  updateCloudProfile: (id: string, payload: CloudProfilePayload) =>
    put<CloudProfilesResponse>(`/api/cloud-profiles/${encodeURIComponent(id)}`, payload),
  activateCloudProfile: (id: string) =>
    post<CloudProfilesResponse>(`/api/cloud-profiles/${encodeURIComponent(id)}/activate`),
  deleteCloudProfile: (id: string) =>
    del<CloudProfilesResponse>(`/api/cloud-profiles/${encodeURIComponent(id)}`),
  localModelHealth: () => get<LocalModelHealth>('/api/local-model/health'),
  localModelCatalog: () => get<LocalModelCatalog>('/api/local-model/catalog'),
  localModelDevices: () => get<LocalModelDevices>('/api/local-model/devices'),
  localModelSetupStatus: () => get<LocalModelSetupStatus>('/api/local-model/setup/status'),
  setupLocalModel: (mode: string, model_key?: string, enable_vision?: boolean) =>
    post<LocalModelSetupStatus>('/api/local-model/setup', { mode, model_key, enable_vision }),
  stopLocalModel: () => post<LocalModelStopResult>('/api/local-model/stop'),
  fetchModels: (api_base: string, api_key: string, api_style: '' | 'openai' | 'anthropic') =>
    post<ModelsFetchResult>('/api/models/fetch', { api_base, api_key, api_style }),
  verifyModel: (payload: ModelVerificationPayload) =>
    post<ModelVerificationResult>('/api/model/verify', payload),
  schedule: () => get<ScheduleStatus>('/api/schedule'),
  saveSchedule: (payload: ScheduleUpdatePayload) => put<ScheduleStatus>('/api/schedule', payload),
  cache: () => get<CacheInventory>('/api/cache'),
  clearCache: (params: { name?: string; all?: boolean }) =>
    del<CacheInventory>('/api/cache', { name: params.name, all: params.all ? 1 : undefined }),
  revealDirectory: (directory: 'books' | 'runs' | 'documents') =>
    post<{ ok: boolean; directory: string; path: string }>('/api/directories/reveal', { directory }),
  docStatus: () => get<DocTaskStatus>('/api/doc/status'),
  systemMetrics: () => get<SystemMetrics>('/api/system/metrics'),
  serverLogs: (limit = 300) => get<LogLinesResult>('/api/server/logs', { limit }),
  localModelLogs: (limit = 300) => get<LogLinesResult>('/api/local-model/logs', { limit }),

  outputs: () => get<OutputRow[]>('/api/outputs'),
  versions: (book: string) => get<{ versions: VersionRow[] }>('/api/versions', { book }),
  exportOutput: (name: string, format: string) =>
    post<ExportResult>('/api/outputs/export', { name, format }),
  exportLayout: (name: string, settings: LayoutSettings) =>
    post<ExportResult>('/api/outputs/layout', { name, settings }),
  outputLocation: (name: string) =>
    get<OutputLocation>('/api/outputs/location', { kind: 'translation', name }),
  docOutputLocation: (doc_id: string, fmt: string) =>
    get<OutputLocation>('/api/outputs/location', { kind: 'doc', doc_id, fmt }),
  revealOutput: (nameOrPayload: string | { kind: 'translation' | 'doc'; name?: string; doc_id?: string; fmt?: string }) =>
    post<{ ok: boolean; dir?: string; path?: string }>('/api/outputs/reveal', typeof nameOrPayload === 'string'
      ? { kind: 'translation', name: nameOrPayload } : nameOrPayload),
  openOutput: (nameOrPayload: string | { kind: 'translation' | 'doc'; name?: string; doc_id?: string; fmt?: string }) =>
    post<{ ok: boolean; dir?: string; path?: string }>('/api/outputs/open', typeof nameOrPayload === 'string'
      ? { kind: 'translation', name: nameOrPayload } : nameOrPayload),
}
