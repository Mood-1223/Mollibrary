import { del, get, post, put, uploadFile } from './client'

export interface DocumentOutput {
  format: string
  path?: string
  size?: number
  created_at?: number | string | null
}

export interface DocumentRow {
  doc_id: string
  title: string | null
  author?: string | null
  language?: string | null
  page_count?: number | null
  doc_kind?: string | null
  mode?: string | null
  state?: string | null
  stage?: string | null
  error?: string | null
  source_pdf?: string | null
  outputs: DocumentOutput[]
  created_at?: number | null
  updated_at?: number | null
  job_count?: number
}

export interface DocumentPage {
  page_number: number
  page_kind?: string
  needs_review?: boolean
  review_status?: string
  review_note?: string | null
  [key: string]: unknown
}

export interface DocumentBlock {
  block_id: string
  order_index?: number
  block_kind?: string
  original_text?: string | null
  effective_text?: string | null
  text_origin?: 'original' | 'human' | 'llm' | string
  confidence?: number | null
  bbox?: string | number[] | null
}

export interface DocumentTaskStatus {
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
  started_at?: number | null
  finished_at?: number | null
  outputs?: DocumentOutput[]
  warnings?: string[]
  error?: string | null
  pages_flagged?: number
  resume_used?: boolean
}

export interface DocumentReviewPages {
  doc_id: string
  pages: DocumentPage[]
  page_count: number
  progress?: {
    approved?: number
    total?: number
    pct_approved?: number
    flagged?: number
    in_progress?: number
    unreviewed?: number
    needs_review_auto?: number
  } | null
}

export interface DocumentPageBlocks {
  doc_id: string
  page_number: number
  page_state: (DocumentPage & { width?: number; height?: number }) | null
  blocks: DocumentBlock[]
  diff: Array<{ block_id: string; ops?: Array<Record<string, unknown>> | null }>
  prev_page: number | null
  next_page: number | null
  stats?: { total?: number; corrected?: number; by_human?: number; by_llm?: number } | null
}

export interface VisionPage {
  page_number: number
  split_part: number
  status: string
  edited?: boolean
  raw_markdown?: string
  edited_md?: string | null
  error_msg?: string
  model_key?: string
  duration_ms?: number
  finish_reason?: string
}

export interface VisionReadiness {
  ready: boolean
  reason?: 'pdf_missing' | 'model_unavailable'
  model_key?: string
}

export interface VisionPages {
  enabled: boolean
  rows: VisionPage[]
  selected?: number[]
  busy?: boolean
  mode?: string
}

export interface DocumentStartPayload {
  vlm_enabled?: boolean
  vlm_target?: string
  vlm_pages?: string
  vlm_output?: string
  vlm_split?: boolean
  vlm_mixed?: boolean
  vlm_style?: string
  vlm_glossary?: string
  vlm_embed_figures?: boolean
  doc_id: string
  formats?: string[]
  title?: string | null
  author?: string | null
  language?: string | null
  ocr?: string
  ocr_lang?: string
  tesseract_lang?: string
  ocr_dpi?: number
  chapters?: string
  chapter_split_chars?: number
  processing_profile?: string
  parser_backend?: string
  visual_mode?: string
  stitch_paragraphs?: boolean
  remove_headers?: boolean
  join_lines?: boolean
  sample_chars?: number
  min_header_footer_ratio?: number
  proofread?: { enabled?: boolean }
}

const docQuery = (id: string) => ({ id })

export const documentApi = {
  info: () => get<Record<string, unknown>>('/api/doc/info'),
  visionReadiness: () => get<VisionReadiness>('/api/doc/vision/readiness'),
  pageCount: (id: string) => get<{ page_count: number }>('/api/doc/page_count', { id }),
  upload: (file: File, onProgress: (pct: number) => void) =>
    uploadFile<{ doc_id: string; duplicate: boolean; filename: string }>('/api/doc/upload', file, onProgress),
  list: (limit = 200) => get<{ documents: DocumentRow[] }>('/api/doc/documents', { limit }),
  analyze: (doc_id: string) => post<Record<string, unknown>>('/api/doc/analyze', { doc_id }),
  status: (id?: string) => get<DocumentTaskStatus>('/api/doc/status', id ? docQuery(id) : undefined),
  logs: (id: string, limit = 400) => get<{ lines: string[]; total?: number; truncated?: boolean }>('/api/doc/logs', { id, limit }),
  start: (payload: DocumentStartPayload) => post<DocumentTaskStatus>('/api/doc/start', payload),
  stop: (id: string) => post<DocumentTaskStatus>(`/api/doc/stop?id=${encodeURIComponent(id)}`),
  resume: (id: string) => post<DocumentTaskStatus>(`/api/doc/resume?id=${encodeURIComponent(id)}`),
  pages: (id: string, params: { from?: number; limit?: number; filter?: string; offset?: number } = {}) =>
    get<DocumentReviewPages>('/api/doc/pages', { id, ...params }),
  visionPages: (id: string, page?: number) => get<VisionPages>('/api/doc/vision/pages', { id, page }),
  saveVisionPage: (id: string, page: number, part: number, markdown: string | null) =>
    put<{ ok: boolean }>(`/api/doc/vision/page?id=${encodeURIComponent(id)}`, { page, part, markdown }),
  retryVisionPage: (id: string, page: number) =>
    post<DocumentTaskStatus>(`/api/doc/vision/retry?id=${encodeURIComponent(id)}&page=${page}`),
  blocks: (id: string, page: number) => get<DocumentPageBlocks>('/api/doc/blocks', { id, page }),
  pageImageUrl: (id: string, page: number, dpi = 120) =>
    `/api/doc/page_image?id=${encodeURIComponent(id)}&page=${page}&dpi=${dpi}`,
  downloadUrl: (id: string, format: string) =>
    `/api/doc/download?id=${encodeURIComponent(id)}&fmt=${encodeURIComponent(format)}`,
  saveCorrections: (doc_id: string, rows: Array<{ page_number: number; block_id: string; text: string }>) =>
    post<{ ok: boolean; saved: number; reverted?: number; skipped?: unknown[] }>('/api/doc/corrections', { doc_id, rows }),
  saveCorrection: (row: { doc_id: string; page_number: number; block_id: string; text: string }) =>
    put<{ ok: boolean; original_text: string | null; effective_text: string | null }>('/api/doc/correction', row),
  setPageStatus: (payload: { doc_id: string; page_number: number; status: string; reason?: string }) =>
    put<{ ok: boolean; status: string }>('/api/doc/page_status', payload),
  revertCorrection: (doc_id: string, page: number) =>
    del<{ ok: boolean; reverted: number }>('/api/doc/correction', { doc_id, page }),
  revertLlm: (doc_id: string, page?: number) => post<{ ok: boolean; reverted: number }>('/api/doc/revert_llm', { doc_id, page }),
  proofread: (doc_id: string, pages?: number[]) => post<Record<string, unknown>>('/api/doc/proofread', { doc_id, pages }),
  build: (doc_id: string, formats?: string[]) => post<DocumentTaskStatus>('/api/doc/build', { doc_id, formats }),
  qc: (id: string) => get<{ doc_id: string; report: Record<string, unknown> | null }>('/api/doc/qc', { id }),
  remove: (id: string, purge = false) => del<{ ok: boolean; purged: boolean }>('/api/doc/document', { id, purge: purge ? 1 : 0 }),
}
