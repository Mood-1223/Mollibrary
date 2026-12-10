import { get, post } from './client'

export interface MergeChapter {
  id: string
  title: string
  count: number
}

export interface MergeBook {
  revision: string
  chapters: MergeChapter[]
}

export interface MergeInputs {
  source: string
  translation: string
  source_revision: string
  translation_revision: string
}

export interface MergePair {
  source_from: number
  source_to: number
  translation_from: number
  translation_to: number
}

export interface ChapterPairs {
  source_chapter: string
  translation_chapter: string
  pairs: MergePair[]
}

interface MergeParagraph {
  index: number
  text: string
}

export interface MergePreview {
  source: MergeParagraph[]
  translation: MergeParagraph[]
  pairs: MergePair[]
  method: 'anchors' | 'local_model'
  rejected?: number
}

export interface MergeOutput {
  name: string
  paired: number
  unpaired: number
  unpaired_chapters: { chapter: string; title: string; ranges: [number, number][] }[]
}

export const bookMergeApi = {
  chapters: (name: string, translated: boolean) =>
    get<MergeBook>('/api/books/merge/chapters', { name, translated }),
  preview: (input: MergeInputs & Omit<ChapterPairs, 'pairs'> & {
    source_offset: number
    translation_offset: number
    use_local_model: boolean
  }) => post<MergePreview>('/api/books/merge/preview', input),
  export: (input: MergeInputs & { chapters: ChapterPairs[] }) =>
    post<MergeOutput>('/api/books/merge/export', input),
}

export interface ReferenceText {
  index: number
  text: string
  kind: 'paragraph' | 'quoted'
}

export interface ReferenceRow {
  source_from: number
  source_to: number
  translation_from: number | null
  translation_to: number | null
  kind: ReferenceText['kind']
  score: number | null
  action: 'reuse' | 'reference' | 'translate'
}

export interface ReferencePlan {
  source: ReferenceText[]
  target: ReferenceText[]
  rows: ReferenceRow[]
  seconds: number
}

export interface ReferenceChapterMatch {
  source_chapter: string
  translation_chapter: string
  score: number
}

export interface ReferenceJob {
  id: string
  stage: 'queued' | 'translating' | 'exporting' | 'completed' | 'failed'
  done: number
  total: number
  error?: string
  output?: MergeOutput & {
    reused: number
    referenced: number
    translated: number
    model_seconds: number
    model_calls: number
    seconds: number
  }
}

export type AutoEmbedding = 'e5' | 'labse'
export type AutoMode = 'fast' | 'quality'
export type AutoGranularity = 'paragraph' | 'block'

export interface AutoCapabilities {
  embeddings: { e5: boolean; labse: boolean }
  local_model: string | null
}

export interface AutoReport {
  source_blocks: number
  reused_blocks: number
  fully_reused_blocks?: number
  source_units?: number
  unit_origins?: Record<string, number>
  translated_blocks: number
  original_only_blocks: number
  verified_blocks: number
  repaired_blocks: number
  issues: Record<string, number>
  seconds: number
  manual_interventions: number
}

export interface AutoJob {
  job_id: string
  status: 'running' | 'paused' | 'completed' | 'failed'
  stage: string
  done: number
  total: number
  error?: string
  result?: { path: string; report: AutoReport }
}

export const autoMergeApi = {
  capabilities: () => get<AutoCapabilities>('/api/book-merge/auto/capabilities'),
  start: (input: MergeInputs & {
    embedding: AutoEmbedding
    mode: AutoMode
    granularity: AutoGranularity
    chapter_limit: number
    cloud_profile?: string
    /** 客户端预生成的任务号；后端按同一 ID 幂等，响应丢失后可按它续查。 */
    job_id?: string
  }) => post<AutoJob>('/api/book-merge/auto/start', input),
  status: (jobId: string) => get<AutoJob>('/api/book-merge/auto/status', { job_id: jobId }),
  resume: (jobId: string) => post<AutoJob>('/api/book-merge/auto/resume', { job_id: jobId }),
}

export const referenceMergeApi = {
  chapters: (books: MergeInputs) =>
    post<{ matches: ReferenceChapterMatch[]; seconds: number }>('/api/books/merge/reference/chapters', books),
  plan: (books: MergeInputs & { source_chapter: string; translation_chapter: string }) =>
    post<ReferencePlan>('/api/books/merge/reference/plan', books),
  start: (books: MergeInputs & { target_language: string; chapters: { source_chapter: string; translation_chapter: string; rows: ReferenceRow[] }[] }) =>
    post<ReferenceJob>('/api/books/merge/reference/jobs', books),
  status: (id: string) => get<ReferenceJob>(`/api/books/merge/reference/jobs/${encodeURIComponent(id)}`),
}
