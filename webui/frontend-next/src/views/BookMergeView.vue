<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave } from 'vue-router'
import { ArrowLeft, BookMarked, Download, LoaderCircle, Play, SlidersHorizontal, Sparkles, Upload, X } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import BookReferencePanel from '../components/BookReferencePanel.vue'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { ApiError, api, downloadUrl, type CloudProfile } from '../api'
import {
  autoMergeApi, bookMergeApi,
  type AutoCapabilities, type AutoEmbedding, type AutoGranularity, type AutoJob, type AutoMode,
  type ChapterPairs, type MergeBook, type MergeOutput, type MergePair, type MergePreview, type ReferenceChapterMatch,
} from '../api/book-merge'
import {
  AUTO_JOB_NOT_FOUND_GRACE_MS, clearAutoJobRecord, generateAutoJobId,
  readAutoJobRecord, writeAutoJobRecord,
} from '../lib/auto-job-record'
import { errorMessage } from '../stores/library'

const { t, te } = useI18n()
const books = ref<string[]>([])
const editions = ref<string[]>([])
const source = ref('')
const translation = ref('')
const originalBook = ref<MergeBook | null>(null)
const translationBook = ref<MergeBook | null>(null)
const sourceChapter = ref('')
const translationChapter = ref('')
const sourceStart = ref(1)
const translationStart = ref(1)
const preview = ref<MergePreview | null>(null)
const chapters = ref<ChapterPairs[]>([])
const manual = reactive<MergePair>({ source_from: 1, source_to: 1, translation_from: 1, translation_to: 1 })
const output = ref<MergeOutput | null>(null)
const loading = ref(true)
const busy = ref<'books' | 'preview' | 'model' | 'export' | null>(null)
const mode = ref<'auto' | 'reference' | 'manual'>('auto')
const referenceBusy = ref(false)
const referenceDrafts = ref(false)
const chapterMatches = ref<ReferenceChapterMatch[]>([])
const error = ref('')
const notice = ref('')

const capabilities = ref<AutoCapabilities | null>(null)
const capabilityError = ref('')
const embedding = ref<AutoEmbedding>('e5')
const autoMode = ref<AutoMode>('quality')
const cloudProfiles = ref<CloudProfile[]>([])
const cloudProfile = ref('')
const uploading = ref<'source' | 'translation' | null>(null)
const uploadProgress = ref(0)
const sourceFileInput = ref<HTMLInputElement | null>(null)
const translationFileInput = ref<HTMLInputElement | null>(null)
const granularity = ref<AutoGranularity>('paragraph')
const chapterLimit = ref(1)
const autoJob = ref<AutoJob | null>(null)
const autoBusy = ref<'start' | 'resume' | null>(null)
const autoError = ref('')
const autoPolling = ref(false)
const autoStalled = ref<'' | 'not_found' | 'server_error'>('')
const autoStalledDetail = ref('')
const autoUnconfirmed = ref(false)

const inputs = computed(() => originalBook.value && translationBook.value ? {
  source: source.value, translation: translation.value,
  source_revision: originalBook.value.revision, translation_revision: translationBook.value.revision,
} : null)
const currentSource = computed(() => originalBook.value?.chapters.find((item) => item.id === sourceChapter.value))
const currentTranslation = computed(() => translationBook.value?.chapters.find((item) => item.id === translationChapter.value))
const canPreview = computed(() => !!currentSource.value && !!currentTranslation.value
  && Number.isInteger(sourceStart.value) && sourceStart.value > 0 && sourceStart.value <= currentSource.value.count
  && Number.isInteger(translationStart.value) && translationStart.value > 0 && translationStart.value <= currentTranslation.value.count)
const saved = computed(() => chapters.value.find((item) => item.source_chapter === sourceChapter.value))
const count = computed(() => chapters.value.reduce((total, chapter) => total + chapter.pairs.length, 0))

const autoActive = computed(() => autoJob.value?.status === 'running')
const autoResumable = computed(() => autoJob.value?.status === 'paused' || autoJob.value?.status === 'failed')
const autoFinished = computed(() => autoJob.value?.status === 'completed' || autoJob.value?.status === 'failed')
const autoPct = computed(() => {
  const job = autoJob.value
  return job && job.total > 0 ? Math.min(100, Math.round((job.done / job.total) * 100)) : 0
})
const autoEmbeddingReady = computed(() => !capabilities.value || capabilities.value.embeddings[embedding.value])
const canStartAuto = computed(() => !!inputs.value && !autoBusy.value && !autoActive.value && autoEmbeddingReady.value)
const autoStageLabel = computed(() => stageText(autoJob.value?.stage ?? ''))
const autoProgressLabel = computed(() => autoJob.value
  ? t('bookMerge.autoProgress', { done: autoJob.value.done, total: autoJob.value.total }) : '')
const autoOutputName = computed(() => autoJob.value?.result?.path.split(/[\\/]/).pop() ?? '')
const capabilityRows = computed(() => {
  const caps = capabilities.value
  return [
    { key: 'e5', name: 'E5', ready: caps ? caps.embeddings.e5 : null },
    { key: 'labse', name: 'LaBSE', ready: caps ? caps.embeddings.labse : null },
  ].map(row => ({
    ...row,
    label: caps
      ? t(row.ready ? 'bookMerge.autoReady' : 'bookMerge.autoMissing', { name: row.name })
      : row.name,
  }))
})
const autoStats = computed(() => {
  const report = autoJob.value?.result?.report
  if (!report) return []
  return [
    { key: 'source_blocks', value: report.source_blocks, label: t('bookMerge.autoStatSource') },
    { key: 'reused_blocks', value: report.reused_blocks, label: t('bookMerge.autoStatReused') },
    { key: 'fully_reused_blocks', value: report.fully_reused_blocks ?? 0, label: t('bookMerge.autoStatFullReuse') },
    { key: 'translated_blocks', value: report.translated_blocks, label: t('bookMerge.autoStatTranslated') },
    { key: 'original_only_blocks', value: report.original_only_blocks, label: t('bookMerge.autoStatOriginal') },
    { key: 'verified_blocks', value: report.verified_blocks, label: t('bookMerge.autoStatVerified') },
    { key: 'repaired_blocks', value: report.repaired_blocks, label: t('bookMerge.autoStatRepaired') },
  ]
})
const autoGeneratedShare = computed(() => {
  const report = autoJob.value?.result?.report
  return report?.source_units ? Math.round(1000 * (report.unit_origins?.translation ?? 0) / report.source_units) / 10 : 0
})
const autoIssues = computed(() => Object.entries(autoJob.value?.result?.report.issues ?? {}))

// 复用为 0 时醒目提示；复用与补译皆为 0 说明成品没有双语内容。
const autoReport = computed(() => autoJob.value?.result?.report ?? null)
const autoZeroReuse = computed(() => autoReport.value !== null && autoReport.value.reused_blocks === 0)
const autoNoBilingual = computed(() => {
  const report = autoReport.value
  return report !== null && report.reused_blocks === 0 && report.translated_blocks === 0
})

function stageText(stage: string): string {
  const key = `bookMerge.autoStage.${stage}`
  return stage && te(key) ? t(key) : stage
}

function issueText(key: string): string {
  const full = `bookMerge.autoIssue.${key}`
  return te(full) ? t(full) : key
}

let autoTimer: ReturnType<typeof setTimeout> | undefined
let pageMounted = true
// 每次轮询递增；新任务/清理后旧轮询的迟到响应一律丢弃，避免覆盖新状态。
let autoPollToken = 0

function pollingPlaceholder(id: string): AutoJob {
  // 后端真实状态未知时的占位，只用于让进度框与提示可见，首次查询成功即被覆盖。
  return { job_id: id, status: 'running', stage: 'queued', done: 0, total: 0 }
}

function submittedAtFor(jobId: string): number | null {
  const record = readAutoJobRecord()
  return record && record.jobId === jobId ? record.submittedAt : null
}

function clearAutoJobUi(): void {
  autoPollToken += 1
  clearTimeout(autoTimer)
  clearAutoJobRecord()
  autoJob.value = null
  autoPolling.value = false
  autoUnconfirmed.value = false
  autoStalled.value = ''
  autoStalledDetail.value = ''
  autoError.value = ''
}

async function loadCapabilities(): Promise<void> {
  capabilityError.value = ''
  try {
    const [caps, cloud] = await Promise.all([
      autoMergeApi.capabilities(), api.cloudProfiles().catch(() => null),
    ])
    cloudProfiles.value = (cloud?.profiles ?? []).filter(p => p.api_key_set && p.model_name && p.api_base)
    capabilities.value = caps
    if (!caps.embeddings[embedding.value]) {
      if (caps.embeddings.e5) embedding.value = 'e5'
      else if (caps.embeddings.labse) embedding.value = 'labse'
    }
  } catch (cause) { capabilityError.value = errorMessage(cause) }
}

function pollAuto(id: string): void {
  if (!pageMounted) return
  clearTimeout(autoTimer)
  const token = ++autoPollToken
  let notFoundAt: number | null = null
  let serverErrors = 0
  const tick = async (): Promise<void> => {
    try {
      const state = await autoMergeApi.status(id)
      if (!pageMounted || token !== autoPollToken) return
      notFoundAt = null
      serverErrors = 0
      autoPolling.value = false
      autoUnconfirmed.value = false
      autoStalled.value = ''
      autoStalledDetail.value = ''
      autoJob.value = state
      if (state.status === 'running') autoTimer = setTimeout(() => void tick(), 1000)
    } catch (cause) {
      if (!pageMounted || token !== autoPollToken) return
      if (cause instanceof ApiError && cause.status === 404) {
        // 打开/刷新后短暂 404 可能只是后端尚未登记，按提交时间给有限宽限期。
        if (notFoundAt === null) notFoundAt = submittedAtFor(id) ?? Date.now()
        if (Date.now() - notFoundAt < AUTO_JOB_NOT_FOUND_GRACE_MS) {
          autoPolling.value = true
          autoTimer = setTimeout(() => void tick(), 2000)
        } else {
          autoPolling.value = false
          autoUnconfirmed.value = false
          autoJob.value = null
          autoStalled.value = 'not_found'
          autoStalledDetail.value = ''
        }
      } else if (cause instanceof ApiError && [400, 401, 403, 422].includes(cause.status)) {
        // 明确的 4xx：记录已失效，清除后由用户重新发起。
        autoPolling.value = false
        autoUnconfirmed.value = false
        clearAutoJobRecord()
        autoJob.value = null
        autoError.value = errorMessage(cause)
      } else {
        serverErrors += 1
        if (serverErrors >= 5) {
          // 多次查询失败后暂停轮询，保留同一个任务号供重试。
          autoPolling.value = false
          autoUnconfirmed.value = false
          autoStalled.value = 'server_error'
          autoStalledDetail.value = errorMessage(cause)
        } else {
          autoPolling.value = true
          autoTimer = setTimeout(() => void tick(), 3000)
        }
      }
    }
  }
  void tick()
}

async function uploadEdition(event: Event, slot: 'source' | 'translation'): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || uploading.value) return
  uploading.value = slot
  uploadProgress.value = 0
  error.value = ''
  try {
    const result = await api.uploadBook(file, pct => { uploadProgress.value = pct }, { sourceOnly: true })
    await loadLibrary()
    if (slot === 'source') source.value = result.name
    else translation.value = result.name
  } catch (cause) { error.value = errorMessage(cause) }
  finally { uploading.value = null }
}

function discardAutoStatus(): void {
  if (autoActive.value || autoBusy.value) return
  clearAutoJobUi()
}

/** 用户显式取消跟踪：只清 UI 记录，不停止后台任务。 */
function stopTrackingAuto(): void {
  clearAutoJobUi()
}

function retryAutoStatus(): void {
  if (autoBusy.value) return
  const id = readAutoJobRecord()?.jobId ?? autoJob.value?.job_id
  if (!id) {
    autoStalled.value = ''
    autoStalledDetail.value = ''
    return
  }
  autoStalled.value = ''
  autoStalledDetail.value = ''
  autoJob.value = pollingPlaceholder(id)
  pollAuto(id)
}

async function startAuto(): Promise<void> {
  if (!inputs.value || autoBusy.value || autoActive.value || !autoEmbeddingReady.value) return
  autoBusy.value = 'start'
  autoError.value = ''
  autoStalled.value = ''
  autoStalledDetail.value = ''
  const jobId = generateAutoJobId()
  // 发请求前先落盘本机任务号与提交时间；响应丢失后仍按同一 ID 续查。
  writeAutoJobRecord({ jobId, submittedAt: Date.now() })
  try {
    const job = await autoMergeApi.start({
      job_id: jobId,
      ...inputs.value, embedding: embedding.value, mode: autoMode.value,
      granularity: granularity.value, chapter_limit: chapterLimit.value,
      ...cloudProfile.value ? { cloud_profile: cloudProfile.value } : {},
    })
    autoJob.value = job
    if (job.job_id !== jobId) writeAutoJobRecord({ jobId: job.job_id, submittedAt: Date.now() })
    pollAuto(job.job_id)
  } catch (cause) {
    if (cause instanceof ApiError && [400, 401, 403, 404, 409, 422].includes(cause.status)) {
      // 明确 4xx：任务没有建立，清掉记录让用户调整后直接重试。
      clearAutoJobRecord()
      autoError.value = errorMessage(cause)
    } else {
      // 超时/响应丢失或 5xx：任务可能已按该 ID 登记，先轮询确认（404 有宽限）。
      autoJob.value = pollingPlaceholder(jobId)
      autoUnconfirmed.value = true
      pollAuto(jobId)
    }
  } finally { autoBusy.value = null }
}

async function resumeAuto(): Promise<void> {
  const id = autoJob.value?.job_id
  if (!id || autoBusy.value || autoActive.value) return
  autoBusy.value = 'resume'
  autoError.value = ''
  try {
    const job = await autoMergeApi.resume(id)
    autoJob.value = job
    if (readAutoJobRecord()?.jobId !== id) writeAutoJobRecord({ jobId: id, submittedAt: Date.now() })
    if (job.status === 'running') pollAuto(id)
  } catch (cause) { autoError.value = errorMessage(cause) }
  finally { autoBusy.value = null }
}

onBeforeRouteLeave(() =>
  ((!count.value || !!output.value) && !referenceDrafts.value) || window.confirm(t('bookMerge.discard')))

function setReferenceState(working: boolean, drafts: boolean): void {
  referenceBusy.value = working
  referenceDrafts.value = drafts
}

function setChapterMatches(matches: ReferenceChapterMatch[]): void {
  chapterMatches.value = matches
  const current = matches.find(row => row.source_chapter === sourceChapter.value)
  if (current) translationChapter.value = current.translation_chapter
}

async function loadLibrary(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [sources, outputs] = await Promise.all([
      api.listBooks(),
      api.outputs().catch(() => []),
    ])
    books.value = sources.filter((row) => row.type === 'epub').map((row) => row.name)
    editions.value = [...new Set([...books.value, ...outputs.filter((row) => row.format === 'epub').map((row) => row.name)])]
  } catch (cause) { error.value = errorMessage(cause) }
  finally { loading.value = false }
}

onMounted(() => {
  void loadLibrary()
  void loadCapabilities()
  const pending = readAutoJobRecord()
  if (pending) {
    // 打开/刷新后按本机记录续查同一任务号（旧版纯字符串 ID 也兼容）；404 走有限宽限。
    autoJob.value = pollingPlaceholder(pending.jobId)
    pollAuto(pending.jobId)
  }
})
onBeforeUnmount(() => {
  pageMounted = false
  clearTimeout(autoTimer)
})
watch([source, translation], () => {
  originalBook.value = null
  translationBook.value = null
  chapters.value = []
  chapterMatches.value = []
  output.value = null
  notice.value = ''
  error.value = ''
  preview.value = null
  if (autoJob.value && autoJob.value.status !== 'running') {
    clearAutoJobUi()
  }
})
watch([source, translation, mode], () => {
  if (mode.value === 'auto' && source.value && translation.value && source.value !== translation.value
      && !originalBook.value && !busy.value && !loading.value) {
    void loadBooks()
  }
})
watch([sourceChapter, translationChapter], () => {
  sourceStart.value = 1
  translationStart.value = 1
  preview.value = null
})
watch([sourceStart, translationStart], () => { preview.value = null })
watch(sourceChapter, (id) => {
  const existing = chapters.value.find((chapter) => chapter.source_chapter === id)
  if (existing) {
    translationChapter.value = existing.translation_chapter
    return
  }
  const chosen = originalBook.value?.chapters.find((chapter) => chapter.id === id)
  const candidates = translationBook.value?.chapters ?? []
  const titleMatches = candidates.filter((chapter) => chapter.title.trim().toLowerCase() === chosen?.title.trim().toLowerCase())
  translationChapter.value = chapterMatches.value.find(match => match.source_chapter === id)?.translation_chapter
    ?? candidates.find((chapter) => chapter.id === id)?.id
    ?? (titleMatches.length === 1 ? titleMatches[0]?.id ?? '' : '')
})

async function loadBooks(): Promise<void> {
  if (busy.value || !source.value || !translation.value || source.value === translation.value) return
  busy.value = 'books'
  error.value = ''
  notice.value = ''
  try {
    const [a, b] = await Promise.all([bookMergeApi.chapters(source.value, false), bookMergeApi.chapters(translation.value, true)])
    if (originalBook.value?.revision !== a.revision || translationBook.value?.revision !== b.revision) {
      chapters.value = []
      output.value = null
    }
    originalBook.value = a
    translationBook.value = b
    sourceChapter.value = a.chapters[0]?.id ?? ''
    preview.value = null
  } catch (cause) { error.value = errorMessage(cause) }
  finally { busy.value = null }
}

async function loadPreview(model = false): Promise<void> {
  if (busy.value || !inputs.value || !canPreview.value) return
  busy.value = model ? 'model' : 'preview'
  error.value = ''
  notice.value = ''
  try {
    preview.value = await bookMergeApi.preview({
      ...inputs.value, source_chapter: sourceChapter.value, translation_chapter: translationChapter.value,
      source_offset: sourceStart.value - 1, translation_offset: translationStart.value - 1, use_local_model: model,
    })
    Object.assign(manual, {
      source_from: sourceStart.value, source_to: sourceStart.value,
      translation_from: translationStart.value, translation_to: translationStart.value,
    })
  } catch (cause) { error.value = errorMessage(cause) }
  finally { busy.value = null }
}

function range(first: number, last: number): string {
  return first === last ? String(first) : `${first}–${last}`
}

function pairLabel(pair: MergePair): string {
  return `${range(pair.source_from, pair.source_to)} → ${range(pair.translation_from, pair.translation_to)}`
}

function samePair(a: MergePair, b: MergePair): boolean {
  return a.source_from === b.source_from && a.source_to === b.source_to
    && a.translation_from === b.translation_from && a.translation_to === b.translation_to
}

function addPairs(incoming: MergePair[]): void {
  if (!currentSource.value || !currentTranslation.value) return
  error.value = ''
  notice.value = ''
  if ((saved.value && saved.value.translation_chapter !== translationChapter.value)
      || chapters.value.some((chapter) => chapter.source_chapter !== sourceChapter.value && chapter.translation_chapter === translationChapter.value)) {
    error.value = t('bookMerge.chapterConflict')
    return
  }
  const pairs = [...(saved.value?.pairs ?? [])]
  for (const pair of incoming) {
    if (!pairs.some((other) => samePair(pair, other))) pairs.push({ ...pair })
  }
  pairs.sort((a, b) => a.source_from - b.source_from)
  let lastSource = 0
  let lastTranslation = 0
  for (const pair of pairs) {
    const valid = Object.values(pair).every(Number.isInteger)
      && lastSource < pair.source_from && pair.source_from <= pair.source_to && pair.source_to <= currentSource.value.count
      && lastTranslation < pair.translation_from && pair.translation_from <= pair.translation_to && pair.translation_to <= currentTranslation.value.count
    if (!valid) {
      error.value = t('bookMerge.badPair')
      return
    }
    lastSource = pair.source_to
    lastTranslation = pair.translation_to
  }
  if (saved.value) saved.value.pairs = pairs
  else chapters.value.push({ source_chapter: sourceChapter.value, translation_chapter: translationChapter.value, pairs })
  output.value = null
  notice.value = t('bookMerge.saved', { count: pairs.length })
}

function removePair(chapter: ChapterPairs, index: number): void {
  chapter.pairs.splice(index, 1)
  if (!chapter.pairs.length) chapters.value = chapters.value.filter((row) => row !== chapter)
  output.value = null
  notice.value = ''
  error.value = ''
}

function resetBooks(): void {
  if (((!output.value && count.value) || referenceDrafts.value) && !window.confirm(t('bookMerge.discard'))) return
  source.value = ''
  translation.value = ''
}

function chapterTitle(book: MergeBook | null, id: string): string {
  return book?.chapters.find((chapter) => chapter.id === id)?.title ?? id
}

async function exportBook(): Promise<void> {
  if (busy.value || !inputs.value || !count.value) return
  busy.value = 'export'
  error.value = ''
  notice.value = ''
  output.value = null
  try { output.value = await bookMergeApi.export({ ...inputs.value, chapters: chapters.value }) }
  catch (cause) { error.value = errorMessage(cause) }
  finally { busy.value = null }
}
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <header class="studio-hero flex flex-wrap items-center gap-3.5 px-5 py-4 sm:px-6">
      <Button variant="outline" size="icon" as-child>
        <RouterLink to="/library" :aria-label="t('bookMerge.back')"><ArrowLeft class="size-4" /></RouterLink>
      </Button>
      <div class="min-w-0 flex-1">
        <h2 class="font-display text-2xl font-semibold text-ink">{{ t('bookMerge.title') }}</h2>
        <p class="mt-0.5 text-sm text-ink-soft">{{ t('bookMerge.intro') }}</p>
      </div>
    </header>
    <p v-if="error" role="alert" class="rounded-md border border-danger/40 bg-danger/10 p-3 text-sm text-danger">{{ error }}</p>
    <p v-if="notice" role="status" class="rounded-md border border-pine/30 bg-accent-soft p-3 text-sm text-ink">{{ notice }}</p>
    <Card>
      <CardHeader><CardTitle>{{ t('bookMerge.selectBooks') }}</CardTitle></CardHeader>
      <CardContent class="space-y-3">
        <fieldset class="grid gap-3 sm:grid-cols-2" :disabled="loading || !!uploading || !!busy || referenceBusy || !!count || referenceDrafts || autoActive">
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.original') }}
            <select v-model="source" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="">{{ t('bookMerge.choose') }}</option>
              <option v-for="name in books" :key="name" :value="name">{{ name }}</option>
            </select>
            <div class="flex items-center gap-2 pt-0.5">
              <input ref="sourceFileInput" type="file" accept=".epub,application/epub+zip" :aria-label="t('bookMerge.autoUploadSource')" class="sr-only" @change="uploadEdition($event, 'source')" />
              <Button type="button" variant="outline" size="sm" @click="sourceFileInput?.click()">
                <Upload class="size-3.5" />{{ t('bookMerge.autoUploadSource') }}
              </Button>
            </div>
          </label>
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.translation') }}
            <select v-model="translation" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="">{{ t('bookMerge.choose') }}</option>
              <option v-for="name in editions" :key="name" :value="name" :disabled="name === source">{{ name }}</option>
            </select>
            <div class="flex items-center gap-2 pt-0.5">
              <input ref="translationFileInput" type="file" accept=".epub,application/epub+zip" :aria-label="t('bookMerge.autoUploadTranslation')" class="sr-only" @change="uploadEdition($event, 'translation')" />
              <Button type="button" variant="outline" size="sm" @click="translationFileInput?.click()">
                <Upload class="size-3.5" />{{ t('bookMerge.autoUploadTranslation') }}
              </Button>
            </div>
          </label>
        </fieldset>
        <div class="flex flex-wrap gap-2">
          <Button :disabled="loading || !!busy || referenceBusy || autoActive || !source || !translation || source === translation" @click="loadBooks">
            <LoaderCircle v-if="busy === 'books'" class="size-4 animate-spin" />{{ t('bookMerge.loadBooks') }}
          </Button>
          <Button v-if="count || referenceDrafts" variant="outline" :disabled="!!busy || referenceBusy" @click="resetBooks">{{ t('bookMerge.resetBooks') }}</Button>
        </div>
        <p v-if="count || referenceDrafts" class="text-xs text-ink-soft">{{ t('bookMerge.booksLocked') }}</p>
        <p v-if="uploading" role="status" class="text-xs text-ink-soft">{{ t('bookMerge.autoUploading', { progress: uploadProgress }) }}</p>
        <p v-if="loading" role="status" class="text-xs text-ink-soft">{{ t('common.loading') }}</p>
        <p v-else-if="editions.length < 2 || !books.length" class="text-xs text-ink-soft">{{ t('bookMerge.needBooks') }}</p>
        <p v-else-if="!source || !translation || source === translation" class="text-xs text-ink-soft">{{ t('bookMerge.chooseTwo') }}</p>
      </CardContent>
    </Card>

    <div v-if="inputs" class="inline-flex flex-wrap gap-1.5 rounded-xl border border-line/75 bg-panel/72 p-1.5 backdrop-blur-md">
      <Button :variant="mode === 'auto' ? 'default' : 'ghost'" size="sm" :disabled="referenceBusy || !!busy" @click="mode = 'auto'">
        <Sparkles class="size-3.5" />{{ t('bookMerge.autoMode') }}
      </Button>
      <Button :variant="mode === 'reference' ? 'default' : 'ghost'" size="sm" :disabled="referenceBusy || !!busy" @click="mode = 'reference'">
        <BookMarked class="size-3.5" />{{ t('bookRef.mode') }}
      </Button>
      <Button :variant="mode === 'manual' ? 'default' : 'ghost'" size="sm" :disabled="referenceBusy || !!busy" @click="mode = 'manual'">
        <SlidersHorizontal class="size-3.5" />{{ t('bookMerge.manual') }}
      </Button>
    </div>

    <Card v-if="mode === 'auto' && (inputs || autoJob || autoStalled || autoError)">
      <CardHeader><CardTitle>{{ t('bookMerge.autoTitle') }}</CardTitle></CardHeader>
      <CardContent class="space-y-4">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-sm text-ink-soft">{{ t('bookMerge.autoEmbeddings') }}</span>
          <Badge v-for="row in capabilityRows" :key="row.key" :variant="row.ready ? 'default' : 'outline'">{{ row.label }}</Badge>
          <span v-if="capabilities?.local_model" class="text-xs text-ink-soft">{{ t('bookMerge.autoLocalModel', { model: capabilities.local_model }) }}</span>
          <Button v-if="capabilityError" variant="ghost" size="sm" @click="loadCapabilities">{{ t('common.retry') }}</Button>
        </div>
        <p v-if="capabilityError" role="alert" class="text-xs text-danger">{{ capabilityError }}</p>
        <fieldset v-if="inputs" class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" :disabled="autoActive || !!autoBusy">
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.autoEmbedding') }}
            <select v-model="embedding" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="e5" :disabled="!!capabilities && !capabilities.embeddings.e5">E5</option>
              <option value="labse" :disabled="!!capabilities && !capabilities.embeddings.labse">LaBSE</option>
            </select>
          </label>
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.autoModel') }}
            <select v-model="cloudProfile" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="">{{ t('bookMerge.autoOnlyLocal') }}</option>
              <option v-for="profile in cloudProfiles" :key="profile.id" :value="profile.id">{{ profile.name }} · {{ profile.model_name }}</option>
            </select>
          </label>
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.autoQuality') }}
            <select v-model="autoMode" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="fast">{{ t('bookMerge.autoQualityFast') }}</option>
              <option value="quality">{{ t('bookMerge.autoQualityHigh') }}</option>
            </select>
          </label>
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.autoGranularity') }}
            <select v-model="granularity" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="paragraph">{{ t('bookMerge.autoGranularityParagraph') }}</option>
              <option value="block">{{ t('bookMerge.autoGranularityBlock') }}</option>
            </select>
          </label>
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.autoScope') }}
            <select v-model.number="chapterLimit" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option :value="1">{{ t('bookMerge.autoTrial', { count: 1 }) }}</option>
              <option :value="2">{{ t('bookMerge.autoTrial', { count: 2 }) }}</option>
              <option :value="3">{{ t('bookMerge.autoTrial', { count: 3 }) }}</option>
              <option :value="0">{{ t('bookMerge.autoTrialAll') }}</option>
            </select>
          </label>
        </fieldset>
        <div class="flex flex-wrap items-center gap-2">
          <Button v-if="autoActive && !autoStalled" variant="outline" disabled>
            <LoaderCircle class="size-4 animate-spin" />{{ t('bookMerge.autoRunning') }}
          </Button>
          <Button v-if="autoActive && !autoStalled && (autoPolling || autoUnconfirmed)" variant="ghost" :title="t('bookMerge.autoStopTrackingHint')" @click="stopTrackingAuto">
            <X class="size-4" />{{ t('bookMerge.autoStopTracking') }}
          </Button>
          <Button v-else-if="autoResumable" variant="outline" :disabled="!!autoBusy" @click="resumeAuto">
            <LoaderCircle v-if="autoBusy === 'resume'" class="size-4 animate-spin" />
            <Play v-else class="size-4" />{{ t('bookMerge.autoResume') }}
          </Button>
          <Button v-if="autoResumable" variant="ghost" :disabled="!!autoBusy" @click="discardAutoStatus">{{ t('bookMerge.autoNewTask') }}</Button>
          <Button v-if="!autoActive && !autoResumable && inputs" :disabled="!canStartAuto" @click="startAuto">
            <LoaderCircle v-if="autoBusy === 'start'" class="size-4 animate-spin" />
            <Play v-else class="size-4" />{{ autoFinished ? t('bookMerge.autoRestart') : t('bookMerge.autoStart') }}
          </Button>
          <span v-if="capabilities && !capabilities.embeddings.e5 && !capabilities.embeddings.labse" class="text-xs text-warn">
            {{ t('bookMerge.autoNoEmbedding') }}
          </span>
        </div>
        <p v-if="cloudProfile" class="text-xs text-ink-soft">{{ t('bookMerge.autoCloudHint') }}</p>
        <p v-else-if="capabilities && !capabilities.local_model" class="text-xs text-ink-soft">
          {{ t('bookMerge.autoNoLocal') }} <RouterLink to="/models" class="underline">{{ t('shell.navModels') }}</RouterLink>
        </p>
        <p v-if="inputs" class="text-xs text-ink-soft">{{ t('bookMerge.autoHint') }}</p>
        <p v-if="autoError" role="alert" class="text-sm text-danger">{{ autoError }}</p>
        <div v-if="autoJob && autoJob.status !== 'completed'" class="space-y-2 rounded-md border border-line p-3" role="status">
          <div class="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span class="font-medium">{{ autoStageLabel }}</span>
            <span class="text-xs text-ink-soft">{{ autoProgressLabel }}</span>
          </div>
          <Progress :model-value="autoPct" :aria-label="t('bookMerge.autoProgressTitle')" />
          <p v-if="autoPolling" class="text-xs text-warn">{{ t('bookMerge.autoPolling') }}</p>
          <p v-if="autoUnconfirmed" class="text-xs text-warn">{{ t('bookMerge.autoStartUnconfirmed') }}</p>
          <p v-if="autoJob.status === 'paused'" class="text-xs text-warn">{{ t('bookMerge.autoPaused') }}</p>
          <p v-if="autoJob.error" role="alert" class="text-sm text-danger">{{ autoJob.error }}</p>
        </div>
        <div v-if="autoStalled" class="space-y-2 rounded-md border border-warn/45 bg-warn/10 p-3" role="alert">
          <p class="text-sm font-medium text-ink">
            {{ autoStalled === 'not_found' ? t('bookMerge.autoJobMissing') : t('bookMerge.autoServerError') }}
          </p>
          <p v-if="autoStalledDetail" class="break-all text-xs text-ink-soft">{{ autoStalledDetail }}</p>
          <div class="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" @click="retryAutoStatus">{{ t('common.retry') }}</Button>
            <Button size="sm" variant="ghost" @click="stopTrackingAuto">{{ t('bookMerge.autoClearRecord') }}</Button>
          </div>
        </div>
        <div v-if="autoJob?.result" role="status" class="space-y-3 rounded-md p-3"
          :class="autoNoBilingual ? 'border border-warn/45 bg-warn/10' : 'bg-accent-soft'">
          <div class="flex items-start justify-between gap-2">
            <p class="break-all text-sm font-medium">{{ autoOutputName }}</p>
            <Button variant="ghost" size="icon-sm" :aria-label="t('common.close')" @click="discardAutoStatus">
              <X class="size-3.5" />
            </Button>
          </div>
          <p v-if="autoNoBilingual" class="text-sm font-medium text-warn">
            {{ t('bookMerge.autoResultOriginalOnly', { seconds: autoJob.result.report.seconds }) }}
          </p>
          <p v-else class="text-sm">{{ t('bookMerge.autoResult', { seconds: autoJob.result.report.seconds }) }}</p>
          <p v-if="autoZeroReuse && !autoNoBilingual" role="alert" class="text-sm font-medium text-warn">
            {{ t('bookMerge.autoZeroReuseWarn') }}
          </p>
          <div class="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <div v-for="stat in autoStats" :key="stat.key" class="rounded-md border border-line bg-panel p-2">
              <p class="text-lg font-semibold text-ink">{{ stat.value }}</p>
              <p class="text-xs text-ink-soft">{{ stat.label }}</p>
            </div>
          </div>
          <div v-if="autoIssues.length" class="space-y-1">
            <p class="text-xs font-medium text-ink-soft">{{ t('bookMerge.autoIssues') }}</p>
            <ul class="flex flex-wrap gap-2 text-xs">
              <li v-for="[key, num] in autoIssues" :key="key" class="rounded-full border border-line bg-panel px-2 py-0.5">
                {{ issueText(key) }} × {{ num }}
              </li>
            </ul>
          </div>
          <p class="text-xs text-ink-soft">
            {{ t('bookMerge.autoInterventions', { count: autoJob.result.report.manual_interventions }) }}
            · {{ t('bookMerge.autoGeneratedShare', { share: autoGeneratedShare }) }}
          </p>
          <div class="flex flex-wrap gap-2">
            <Button as-child size="sm">
              <a :href="downloadUrl('/api/download', { name: autoOutputName })">
                <Download class="size-4" />{{ autoNoBilingual ? t('bookMerge.autoDownloadOriginalOnly') : t('common.download') }}
              </a>
            </Button>
            <Button as-child size="sm" variant="outline">
              <a :href="downloadUrl('/api/book-merge/auto/report', { job_id: autoJob.job_id })">{{ t('bookMerge.autoDownloadReport') }}</a>
            </Button>
            <Button v-if="!autoNoBilingual" as-child size="sm" variant="outline">
              <RouterLink :to="{ path: '/layout', query: { source: autoOutputName } }">{{ t('shell.navLayout') }}</RouterLink>
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
    <div v-else-if="autoActive" class="flex flex-wrap items-center gap-3 rounded-md border border-line p-3" role="status">
      <span class="text-sm font-medium">{{ autoStageLabel }}</span>
      <Progress :model-value="autoPct" class="min-w-40 flex-1" :aria-label="t('bookMerge.autoProgressTitle')" />
      <span class="text-xs text-ink-soft">{{ autoProgressLabel }}</span>
      <Button size="sm" variant="outline" @click="mode = 'auto'">{{ t('bookMerge.autoOpen') }}</Button>
    </div>

    <Card v-if="inputs" v-show="mode !== 'auto'">
      <CardHeader><CardTitle>{{ t('bookMerge.chapterPair') }}</CardTitle></CardHeader>
      <CardContent class="space-y-3">
        <fieldset class="grid gap-3 sm:grid-cols-2" :disabled="!!busy || referenceBusy">
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.originalChapter') }}
            <select v-model="sourceChapter" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="">{{ t('bookMerge.choose') }}</option>
              <option v-for="(item, i) in originalBook?.chapters" :key="item.id" :value="item.id">{{ i + 1 }} · {{ item.title }}</option>
            </select>
          </label>
          <label class="grid gap-1 text-sm">
            {{ t('bookMerge.translationChapter') }}
            <select v-model="translationChapter" class="min-w-0 rounded-md border border-line bg-panel p-2 text-sm">
              <option value="">{{ t(mode === 'reference' ? 'bookRef.noChapter' : 'bookMerge.choose') }}</option>
              <option v-for="(item, i) in translationBook?.chapters" :key="item.id" :value="item.id">{{ i + 1 }} · {{ item.title }}</option>
            </select>
          </label>
          <label v-if="mode === 'manual'" class="grid gap-1 text-sm">
            {{ t('bookMerge.originalStart') }} <span class="text-xs text-ink-soft">1–{{ currentSource?.count ?? '—' }}</span>
            <input v-model.number="sourceStart" type="number" min="1" :max="currentSource?.count" class="w-full rounded-md border border-line bg-panel p-2">
          </label>
          <label v-if="mode === 'manual'" class="grid gap-1 text-sm">
            {{ t('bookMerge.translationStart') }} <span class="text-xs text-ink-soft">1–{{ currentTranslation?.count ?? '—' }}</span>
            <input v-model.number="translationStart" type="number" min="1" :max="currentTranslation?.count" class="w-full rounded-md border border-line bg-panel p-2">
          </label>
        </fieldset>
        <BookReferencePanel v-show="mode === 'reference'" :key="`${inputs.source_revision}:${inputs.translation_revision}`"
          :inputs="inputs" :source-chapter="sourceChapter" :translation-chapter="translationChapter"
          @matches="setChapterMatches" @editing="setReferenceState" />
        <template v-if="mode === 'manual'">
        <div class="flex flex-wrap gap-2">
          <Button variant="outline" :disabled="!!busy || !canPreview" @click="loadPreview()">{{ t('bookMerge.preview') }}</Button>
          <Button variant="outline" :disabled="!!busy || !canPreview" @click="loadPreview(true)">
            <LoaderCircle v-if="busy === 'model'" class="size-4 animate-spin" />{{ t('bookMerge.model') }}
          </Button>
        </div>
        <p class="text-xs text-ink-soft">{{ t('bookMerge.modelHint') }} <RouterLink class="text-pine underline" to="/models">{{ t('shell.navModels') }}</RouterLink></p>
        <p v-if="busy === 'model'" role="status" class="text-xs text-ink-soft">{{ t('bookMerge.modelBusy') }}</p>
        <p v-else-if="!canPreview" class="text-xs text-ink-soft">{{ t('bookMerge.chooseChapters') }}</p>
        <template v-if="preview">
          <div class="grid gap-3 md:grid-cols-2">
            <section v-for="side in (['source', 'translation'] as const)" :key="side" class="min-w-0 rounded-md border border-line p-3">
              <h3 class="mb-2 text-sm font-medium">{{ t(side === 'source' ? 'bookMerge.original' : 'bookMerge.translation') }}</h3>
              <ol class="max-h-96 space-y-2 overflow-y-auto text-sm leading-relaxed">
                <li v-for="item in preview[side]" :key="item.index" class="border-b border-line pb-2">
                  <span class="mr-2 text-xs font-medium text-pine">#{{ item.index }}</span>{{ item.text }}
                </li>
              </ol>
            </section>
          </div>
          <p class="text-sm text-ink-soft">{{ t(preview.method === 'anchors' ? 'bookMerge.anchors' : 'bookMerge.aiSuggestions') }}</p>
          <p v-if="preview.rejected" class="text-xs text-warn" role="status">{{ t('bookMerge.rejected', { count: preview.rejected }) }}</p>
          <p v-if="!preview.pairs.length" class="text-xs text-ink-soft">{{ t('bookMerge.noSuggestions') }}</p>
          <div v-else class="flex flex-wrap gap-2">
            <Button v-for="pair in preview.pairs" :key="pairLabel(pair)" size="sm" variant="outline" :disabled="!!busy" @click="addPairs([pair])">
              {{ t('bookMerge.addSuggestion', { pair: pairLabel(pair) }) }}
            </Button>
            <Button v-if="preview.method === 'anchors'" size="sm" :disabled="!!busy" @click="addPairs(preview.pairs)">{{ t('bookMerge.addAnchors') }}</Button>
          </div>
        </template>
        <fieldset v-if="currentSource && currentTranslation" class="space-y-2 rounded-md border border-line p-3" :disabled="!!busy">
          <legend class="px-1 text-sm font-medium">{{ t('bookMerge.manual') }}</legend>
          <p class="text-xs text-ink-soft">{{ t('bookMerge.manualHint') }}</p>
          <div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <label v-for="key in (['source_from', 'source_to', 'translation_from', 'translation_to'] as const)" :key="key" class="grid gap-1 text-xs">
              {{ t(`bookMerge.${key}`) }}
              <input v-model.number="manual[key]" type="number" min="1" class="w-full rounded-md border border-line bg-panel p-2 text-sm">
            </label>
          </div>
          <Button size="sm" variant="outline" @click="addPairs([manual])">{{ t('bookMerge.confirmPair') }}</Button>
        </fieldset>
        </template>
      </CardContent>
    </Card>

    <Card v-if="inputs && mode === 'manual'">
      <CardHeader><CardTitle>{{ t('bookMerge.review', { count }) }}</CardTitle></CardHeader>
      <CardContent class="space-y-3">
        <p class="text-sm text-ink-soft">{{ t('bookMerge.unpairedHint') }}</p>
        <p v-if="!count" class="text-xs text-ink-soft">{{ t('bookMerge.needPair') }}</p>
        <section v-for="chapter in chapters" :key="chapter.source_chapter" class="space-y-2 rounded-md border border-line p-3">
          <h3 class="text-sm font-medium">{{ chapterTitle(originalBook, chapter.source_chapter) }} → {{ chapterTitle(translationBook, chapter.translation_chapter) }}</h3>
          <div class="flex flex-wrap gap-2">
            <Button v-for="(pair, i) in chapter.pairs" :key="pairLabel(pair)" variant="ghost" size="sm" :disabled="!!busy" @click="removePair(chapter, i)">{{ t('bookMerge.removePair', { pair: pairLabel(pair) }) }}</Button>
          </div>
        </section>
        <Button :disabled="!!busy || !count" @click="exportBook">
          <LoaderCircle v-if="busy === 'export'" class="size-4 animate-spin" />{{ t('bookMerge.export') }}
        </Button>
        <div v-if="output" role="status" class="space-y-2 rounded-md bg-accent-soft p-3">
          <p class="break-all text-sm font-medium">{{ output.name }}</p>
          <p class="text-sm">{{ t('bookMerge.result', { paired: output.paired, unpaired: output.unpaired }) }}</p>
          <details v-if="output.unpaired_chapters.length" class="text-sm">
            <summary class="cursor-pointer text-pine">{{ t('bookMerge.unpairedReport') }}</summary>
            <ul class="mt-2 max-h-64 overflow-auto">
              <li v-for="chapter in output.unpaired_chapters" :key="chapter.chapter">
                {{ chapter.title }} · {{ chapter.ranges.map(([start, end]) => range(start, end)).join(', ') }}
              </li>
            </ul>
          </details>
          <div class="flex flex-wrap gap-2">
            <Button as-child size="sm"><a :href="downloadUrl('/api/download', { name: output.name })"><Download class="size-4" />{{ t('common.download') }}</a></Button>
            <Button as-child size="sm" variant="outline"><RouterLink :to="{ path: '/layout', query: { source: output.name } }">{{ t('shell.navLayout') }}</RouterLink></Button>
          </div>
        </div>
      </CardContent>
    </Card>
  </div>
</template>
