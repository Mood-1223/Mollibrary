export interface TailscaleAccess {
  enabled: boolean
  active: boolean
  supported: boolean
  editable: boolean
  url: string | null
}

export interface ServerInfo {
  library_tools?: boolean
  progress_versions?: boolean
  version: string
  books_dir: string
  loose_books?: number
  runs_dir: string
  python: string
  time: string
  timezone: string
  local_open: boolean
  local_open_reason?: string
  calibre: Record<string, unknown>
  /** additive：EPUBCheck 探测（旧后端无此字段） */
  epubcheck?: {
    available: boolean
    java: boolean
    found: boolean
    version: string | null
    reason: string | null
    source: string | null
  }
  /** additive：数据目录实时解析结果；path 为空表示未配置 */
  locations?: Record<string, { path: string; exists: boolean }>
}

export interface SystemMetrics {
  sampled_at: number
  server_uptime_seconds: number | null
  cpu_percent: number | null
  memory: { used_bytes: number; total_bytes: number; available_bytes: number; percent: number } | null
  disk: { path: string; used_bytes: number; total_bytes: number; free_bytes: number; percent: number } | null
  gpu: {
    available: boolean
    reason: string
    devices: Array<{
      name: string
      utilization_percent: number | null
      memory_used_bytes: number | null
      memory_total_bytes: number | null
      temperature_c: number | null
    }>
  }
  metrics_error: string
}

export interface LogLinesResult {
  file?: string
  exists?: boolean
  lines: string[]
}

export interface LanguageRow {
  code: string
  name: string
}

export interface TrashRow {
  id: string
  name: string
  deleted_at: number
  size: number
  files: string[]
}

export interface JapanesePage {
  added_pairs?: number
  decisions?: Record<string, number>
  remaining?: number
  chapters: string[]
  chapter: number
  tokens: [string, string, 'kana' | 'loan' | 'existing' | ''][]
}

export interface GlossaryTerm {
  reading?: string
  src: string
  dst: string
  note?: string
  count?: number
}

export interface BookGlossary {
  terms: GlossaryTerm[]
  revision?: string
  language?: string
  count: number
}

export interface BookRow {
  title?: string
  author?: string
  language?: string
  is_japanese?: boolean
  folder?: string
  revision?: string
  name: string
  type: string
  size: number
  mtime: number
  has_bilingual: boolean
  has_temp: boolean
  has_preview: boolean
  has_cover?: boolean
  bin_done: number | null
  bin_corrupted: boolean
  bin_error: string | null
  terms_count: number | null
  terms_language?: string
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
  reading_chapters?: number
  paragraphs: number | null
  note?: string
}

export interface OutputRow {
  name: string
  folder?: string
  size: number
  mtime: number
  temp: boolean
  preview: boolean
  layout: boolean
  /** Japanese study edition tag: 'ja-reading' | 'ja-short'; null otherwise. */
  study?: 'ja-reading' | 'ja-short' | null
  /** Locale tag for _bilingual_<locale> variants, e.g. 'zh-hans'; null otherwise. */
  locale: string | null
  book: string
  format: string
  canonical: boolean
  run_id: string | null
}

export interface ResumeState {
  revision: string
  active: boolean
  count: number
  settings: Partial<TaskStartPayload> & { local_model_key?: string }
  has_output: boolean
  has_temp: boolean
  corrupted: boolean
  changed: boolean
}

export interface VersionRow {
  count?: number
  max_segment_chars?: number | null
  single_sentence?: boolean
  label?: string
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

export type OutputNamingStyle = 'en' | 'mixed' | 'zh'

export interface RenameOutputsResult {
  ok: boolean
  style: OutputNamingStyle
  renamed: number
  skipped: string[]
  changes: Array<{ from: string; to: string }>
}

export interface TaskHistoryPoint {
  t: number
  done: number
  pct: number
  speed?: number | null
}

export interface TaskStatus {
  state: string
  pid: number | null
  book: string | null
  resume_used: boolean
  started_at: number | null
  finished_at: number | null
  done: number
  total: number | null
  pct: number | null
  rate: number | null
  speed: number | null
  eta: string | null
  exit_code: number | null
  started_by_scheduler: boolean
  run_id: string | null
  error_summary: string | null
  cause: string | null
  log_path: string | null
  stage?: string
  stage_detail?: string
  plan?: {
    trial?: boolean
    ja_ruby?: boolean
    auto_export_azw3?: boolean
  }
}

export interface TaskProgressEvent {
  type: string
  done: number
  total: number
  pct: number | null
  rate?: number | null
  speed?: number | null
  eta?: string | null
}

export type ScheduleQueueTask = Omit<TaskStartPayload, 'api_key' | 'resume'> & {
  provider?: string
  api_style?: string
  context_paragraph_limit?: number
  accumulated_num?: number
  exclude_filelist?: string
}

export interface ScheduleQueueItem extends ScheduleQueueTask {
  state: 'completed' | 'current' | 'pending'
}

export interface ScheduleWindow {
  start: string
  end: string
}

export interface ScheduleUpdatePayload {
  enabled?: boolean
  start?: string
  end?: string
  /** ISO weekdays, 1 (Monday) through 7 (Sunday). */
  weekdays?: number[]
  windows?: ScheduleWindow[]
  auto_resume?: boolean
  queue?: ScheduleQueueTask[]
  /** Legacy single-task binding; queue is preferred. */
  task?: TaskStartPayload
}

export interface CacheInventory {
  books: Array<{
    name: string
    bin?: { name: string; size: number } | null
    terms?: { name: string; size: number } | null
    temp: Array<{ name: string; size: number }>
    total: number
  }>
  grand_total: number
}

export interface ScheduleStatus {
  enabled: boolean
  start: string
  end: string
  weekdays: number[]
  windows: ScheduleWindow[]
  auto_resume: boolean
  manual_stop: boolean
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
  timezone: { name: string; offset: string; label: string }
  queue_index: number
  queue_length: number
  queue: ScheduleQueueItem[]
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
  model_key?: string
  model_label?: string
}

export interface LocalModelCatalogItem {
  key: string
  label: string
  file: string
  bytes: number
  cached: boolean
  supports_vision?: boolean
  vision_enabled?: boolean
  mmproj_bytes?: number
  mmproj_cached?: boolean
  vision_full_gpu_mib?: number | null
}

export interface LocalModelCatalog {
  default: string
  current: string
  current_mode: string
  models: LocalModelCatalogItem[]
}

export interface LocalModelDevices {
  os: string
  gpu_supported: boolean
  devices: Array<{ index: number; name: string; via: string; vram_mib?: number; free_vram_mib?: number }>
}

export interface LocalModelSetupProgress {
  stage: 'download' | 'verifying_cache' | 'cached' | 'starting' | 'verifying' | string
  label: string
  done: number
  total: number
  pct: number | null
  speed_bps: number
}

export interface LocalModelSetupStatus {
  state: 'idle' | 'running' | 'stopping' | 'succeeded' | 'failed'
  mode: string
  model_key?: string
  error: string
  started_at: number | null
  finished_at: number | null
  progress?: LocalModelSetupProgress | null
}

export interface LocalModelStopResult {
  status: 'stopped' | 'stale' | 'foreign' | 'external' | 'unverified' | 'none'
  local: LocalModelState
}

export interface CloudConfig {
  api_base: string
  model_name: string
  api_key: string
  api_key_set: boolean
  api_style: string
}

/** A saved cloud provider profile. API keys are always masked in server responses. */
export interface CloudProfile {
  id: string
  name: string
  api_base: string
  model_name: string
  api_key: string
  api_key_set: boolean
  api_style: string
}

export interface CloudProfilesResponse {
  schema: string
  active_id: string
  profiles: CloudProfile[]
}

export interface CloudProfilePayload {
  name?: string
  api_base?: string
  model_name?: string
  /** Write-only input; leave omitted or send the returned mask to keep the current key. */
  api_key?: string
  api_style?: string
}

export interface LocalModelState {
  available: boolean
  active: boolean
  api_base: string
  model_name: string
  model_key?: string
  model_label?: string
  device_label: string
  verified_at: string
  healthy: boolean | null
  probe: string
}

/** GET /api/config：平铺设置 + cloud/local 摘要；api_key 恒为掩码，不得展示。 */
export interface AppConfig {
  cloud: CloudConfig
  local: LocalModelState
  model_source: 'cloud' | 'local'
  api_key: string
  api_key_set: boolean
  api_style: string
  language?: string
  source_language?: string
  temperature?: number
  translation_profile?: string
  max_segment_chars?: number
  single_sentence?: boolean
  single_translate?: boolean
  translation_first?: boolean
  glossary?: boolean
  use_context?: boolean
  translate_tags?: string
  translation_style?: string
  prompt?: string
  proxy?: string
  output_naming_style?: OutputNamingStyle
  cloud_peak_avoidance?: boolean
  cloud_peak_start?: string
  cloud_peak_end?: string
}

/** POST /api/task/start 请求体：与后端 StartPayload 一一对应。
 * 云端模式 api_key/api_base/model_name 传空，由服务端回落已保存配置；
 * 本地模式同样传空，服务端按实时本地状态解析。绝不透传掩码密钥。 */
export interface TaskStartPayload {
  book: string
  model_source: 'cloud' | 'local'
  model_name: string
  api_key: string
  api_base: string
  language: string
  source_language: string
  temperature: number
  translation_profile: 'standard' | 'inst_trans' | 'hymt_fast' | 'hymt_literary'
  max_segment_chars: number
  single_sentence: boolean
  single_translate: boolean
  translation_first: boolean
  glossary: boolean
  glossary_refresh: boolean
  use_context: boolean
  prompt: string
  translate_tags: string
  translation_style: string
  test: boolean
  test_num: number
  proxy: string
  only_filelist: string
  progress_revision?: string
  restart?: boolean
  exclude_filelist?: string
  context_paragraph_limit?: number
  accumulated_num?: number
  resume: boolean | null
  ja_ruby?: boolean
  ja_kana?: boolean
  ja_loans?: boolean
  ja_short_pairs?: boolean
  auto_export_azw3?: boolean
}

export interface TaskLogsResult {
  lines: string[]
}

export interface ConfigUpdatePayload {
  model_source?: 'cloud' | 'local'
  language?: string
  source_language?: string
  cloud?: {
    api_base?: string
    model_name?: string
    api_key?: string
    api_style?: 'auto' | 'openai' | 'anthropic'
  }
  temperature?: number
  prompt?: string
  translation_profile?: 'standard' | 'inst_trans' | 'hymt_fast' | 'hymt_literary'
  max_segment_chars?: number
  single_sentence?: boolean
  glossary?: boolean
  use_context?: boolean
  single_translate?: boolean
  translation_first?: boolean
  translate_tags?: string
  translation_style?: string
  proxy?: string
  output_naming_style?: OutputNamingStyle
  cloud_peak_avoidance?: boolean
  cloud_peak_start?: string
  cloud_peak_end?: string
}

export interface ModelsFetchResult {
  ok: boolean
  models?: string[]
  error?: string
  warnings?: string[]
}

export interface ModelVerificationResult {
  ok: boolean
  model_list_ok: boolean | null
  translate_ok: boolean
  model_source: 'cloud' | 'local'
  api_style: 'openai' | 'anthropic'
  model_name: string
  api_base: string
  language: string
  language_code: string
  source_text: string
  result_text: string | null
  ms: number
  warnings: string[]
  stages: {
    models: { ok: boolean; ms: number; count: number | null; models: string[]; error: string | null }
    translate: { ok: boolean; ms: number; text: string | null; error: string | null }
  }
}

export interface ModelVerificationPayload {
  model_source: 'cloud' | 'local'
  api_key: string
  api_base: string
  model_name: string
  api_style: '' | 'openai' | 'anthropic'
  translation_profile: 'standard' | 'inst_trans' | 'hymt_fast' | 'hymt_literary'
  language: string
  source_language: string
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
  rate?: number | null
  speed?: number | null
}

/** additive：排版导出附带的外部 EPUBCheck 结果（旧后端无此字段） */
export interface EpubcheckReport {
  available: boolean
  checked: boolean
  ok: boolean | null
  version: string | null
  source: string | null
  reason: string | null
}

export interface JapaneseSaveResult {
  ok: boolean
  name?: string
  epub_name?: string
  format?: 'epub' | 'azw3'
  size?: number
  duration_ms?: number
  error?: string
  cause?: string
  log_hint?: string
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
  issues?: Array<{ code: string; severity: string; file_name: string; message: string }>
  source_sha256?: string
  bilingual_pairs?: number
  reordered_pairs?: number
  embedded_fonts?: Array<{ family: string; file_name: string; size: number; media_type: string }>
  embedded_fonts_size?: number
  epubcheck?: EpubcheckReport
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
  trash_id: string
  ok: boolean
}
