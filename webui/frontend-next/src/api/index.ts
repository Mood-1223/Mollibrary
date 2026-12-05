import { del, get, post, put, uploadFile } from './client'
import type {
  AppConfig,
  CacheInventory,
  BookMeta,
  BookRow,
  ConfigUpdatePayload,
  DeleteBookResult,
  DocTaskStatus,
  ExportResult,
  LanguageRow,
  LocalModelHealth,
  LogLinesResult,
  ModelVerificationPayload,
  ModelVerificationResult,
  ModelsFetchResult,
  OutputLocation,
  OutputRow,
  ScheduleStatus,
  ScheduleUpdatePayload,
  ServerInfo,
  SystemMetrics,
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
  languages: () => get<LanguageRow[]>('/api/languages'),

  listBooks: () => get<BookRow[]>('/api/books'),
  uploadBook: (file: File, onProgress: (pct: number) => void) =>
    uploadFile<BookRow>('/api/books/upload', file, onProgress),
  deleteBook: (name: string) => del<DeleteBookResult>('/api/books', { name }),
  bookMeta: (name: string) => get<BookMeta>('/api/books/toc', { name }),

  taskStatus: () => get<TaskStatus>('/api/task/status'),
  taskLogs: (limit = 400) => get<TaskLogsResult>('/api/task/logs', { limit }),
  startTask: (payload: TaskStartPayload) => post<TaskStatus>('/api/task/start', payload),
  stopTask: () => post<TaskStatus>('/api/task/stop'),
  config: () => get<AppConfig>('/api/config'),
  saveConfig: (payload: ConfigUpdatePayload) => put<AppConfig>('/api/config', payload),
  localModelHealth: () => get<LocalModelHealth>('/api/local-model/health'),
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
    post<{ ok: boolean }>('/api/outputs/reveal', typeof nameOrPayload === 'string'
      ? { kind: 'translation', name: nameOrPayload } : nameOrPayload),
}
