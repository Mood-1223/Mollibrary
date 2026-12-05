import { del, get, post, uploadFile } from './client'
import type {
  AppConfig,
  BookMeta,
  BookRow,
  DeleteBookResult,
  DocTaskStatus,
  ExportResult,
  LanguageRow,
  LocalModelHealth,
  OutputLocation,
  OutputRow,
  ScheduleStatus,
  ServerInfo,
  TaskLogsResult,
  TaskStartPayload,
  TaskStatus,
  VersionRow,
} from './types'

export { ApiError, UnavailableError, downloadUrl } from './client'
export * from './types'
export { createTaskStream } from './sse'
export type { TaskStreamHandle, TaskStreamHandlers } from './sse'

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
  localModelHealth: () => get<LocalModelHealth>('/api/local-model/health'),
  schedule: () => get<ScheduleStatus>('/api/schedule'),
  docStatus: () => get<DocTaskStatus>('/api/doc/status'),

  outputs: () => get<OutputRow[]>('/api/outputs'),
  versions: (book: string) => get<{ versions: VersionRow[] }>('/api/versions', { book }),
  exportOutput: (name: string, format: string) =>
    post<ExportResult>('/api/outputs/export', { name, format }),
  outputLocation: (name: string) =>
    get<OutputLocation>('/api/outputs/location', { kind: 'translation', name }),
  revealOutput: (name: string) =>
    post<{ ok: boolean }>('/api/outputs/reveal', { kind: 'translation', name }),
}
