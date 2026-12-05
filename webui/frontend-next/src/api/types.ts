export interface ServerInfo {
  version: string
  books_dir: string
  python: string
  time: string
  timezone: string
  local_open: boolean
  calibre: Record<string, unknown>
}

export interface LanguageRow {
  code: string
  name: string
}

export interface BookRow {
  name: string
  type: string
  size: number
  mtime: number
  has_bilingual: boolean
  has_temp: boolean
  has_preview: boolean
  bin_done: number | null
  bin_corrupted: boolean
  bin_error: string | null
  terms_count: number
}

export interface TocEntry {
  title: string | null
  href: string | null
  children: TocEntry[]
}

export interface ChapterInfo {
  file_name: string
  title: string
  paragraphs: number
}

export interface BookMeta {
  title: string
  author?: string
  language?: string
  toc: TocEntry[]
  chapters: ChapterInfo[]
  paragraphs: number | null
  note?: string
}

export interface OutputRow {
  name: string
  size: number
  mtime: number
  temp: boolean
  preview: boolean
  book: string
  format: string
  canonical: boolean
  run_id: string | null
}

export interface VersionRow {
  version_id: string
  book: string
  book_key: string
  file_name: string
  format: string
  size: number
  created_at: string
  run_id: string | null
  status: string
}

export interface TaskStatus {
  state: string
  pid: number | null
  book: string | null
  resume_used: boolean
  started_at: string | null
  finished_at: string | null
  done: number
  total: number
  pct: number | null
  rate: number | null
  speed: string | null
  eta: string | null
  exit_code: number | null
  started_by_scheduler: boolean
  run_id: string | null
  error_summary: string | null
  cause: string | null
  log_path: string | null
}

export interface TaskProgressEvent {
  type: string
  done: number
  total: number
  pct: number | null
}

export interface ScheduleStatus {
  enabled: boolean
  start: string
  end: string
  auto_resume: boolean
  has_task: boolean
  completed: boolean
  task_book: string | null
  task_model_source: string
  task_source_language: string
  task_language: string | null
  in_window: boolean
  next_action: string
  next_at: string
  countdown: number
  timezone: string
  events: string[]
}

export interface LocalModelHealth {
  available: boolean
  healthy: boolean
  probe: string
  models: string[]
  hint: string
  api_base?: string
  model_name?: string
}

export interface DocTaskStatus {
  state: string | null
  doc_id: string | null
  title: string | null
  stage: string | null
  stage_index: number | null
  stage_total: number
  done: number | null
  total: number | null
  pct: number | null
  eta: string | null
  msg: string | null
}

export interface ExportResult {
  ok: boolean
  name?: string
  format?: string
  size?: number
  duration_ms?: number
  error?: string
  cause?: string
  log_hint?: string
}

export interface OutputLocation {
  ok: boolean
  kind: string
  name: string
  path: string
  dir: string
  local_open: boolean
  local_open_reason: string
}

export interface DeleteBookResult {
  ok: boolean
}
