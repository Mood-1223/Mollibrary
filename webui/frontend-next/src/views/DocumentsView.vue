<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { Activity, BookOpenCheck, ChevronRight, CircleCheck, Cpu, Download, ExternalLink, FileSearch, FileText, FolderOpen, Play, RefreshCw, RotateCcw, Square, Trash2, Upload } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'
import { api, documentApi, type DocumentRow, type DocumentStartPayload, type DocumentTaskStatus, type LanguageRow } from '../api'
import type { VisionPage, VisionReadiness } from '../api/documents'
import { useDocumentTaskStore } from '../stores/document-task'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const info = ref<Record<string, unknown> | null>(null)
const documents = ref<DocumentRow[]>([])
const selectedId = ref(typeof route.query.id === 'string' ? route.query.id : '')
const status = ref<DocumentTaskStatus | null>(null)
const logs = ref<string[]>([])
const qc = ref<Record<string, unknown> | null>(null)
const analyzing = ref(false)
const starting = ref(false)
const loading = ref(false)
const uploadProgress = ref<number | null>(null)
const sendingToLibrary = ref(false)
const error = ref('')
const notice = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const dragActive = ref(false)
const deleteTarget = ref<DocumentRow | null>(null)
const purgeSource = ref(false)
const deleteBusy = ref(false)
const stopDialog = ref(false)
const fullVisionDialog = ref(false)
const documentTask = useDocumentTaskStore()
documentTask.useStreamLifetime()
let pollTimer: ReturnType<typeof setInterval> | undefined
const localOpen = ref(false)
const vision = ref<VisionReadiness | null>(null)
const checkingVision = ref(false)
const languages = ref<LanguageRow[]>([])
const visionHistory = ref<VisionPage[]>([])
const pageCounts = reactive<Record<string, number>>({})
const countingPages = ref(false)

const form = reactive({
  vision: false, target: 'zh-hans', visionOutput: 'translated', visionPages: '',
  visionSplit: true, visionMixed: true, visionStyle: '', visionGlossary: '', visionFigures: false,
  profile: 'auto', parser: 'auto', visual: 'ignore', ocr: 'auto',
  ocrLang: 'chinese+english', tesseractLang: 'chi_sim+eng', dpi: 200,
  chapters: 'auto', formats: ['epub'] as string[], proofread: false,
  stitchParagraphs: true, removeHeaders: true, joinLines: true,
})

const selected = computed(() => documents.value.find((doc) => doc.doc_id === selectedId.value) ?? null)
const active = computed(() => status.value?.doc_id === selectedId.value && ['running', 'stopping', 'building'].includes(status.value?.state || ''))
const percent = computed(() => Math.max(0, Math.min(100, Number(status.value?.pct) || 0)))
const maxUploadMb = computed(() => Number(info.value?.max_upload_mb) || 500)
const outputs = computed(() => selected.value?.outputs || [])
const report = computed(() => qc.value?.report as Record<string, unknown> | null | undefined)
const pdfMissing = computed(() => info.value?.pymupdf === false || vision.value?.reason === 'pdf_missing')
const pageSelection = computed(() => {
  const count = selected.value?.page_count || pageCounts[selectedId.value] || 0
  const raw = form.visionPages.trim()
  if (!raw) return { valid: true, count }
  const ranges: Array<[number, number]> = []
  for (const token of raw.split(',')) {
    const match = token.trim().match(/^(\d{1,9})(?:\s*-\s*(\d{1,9}))?$/)
    if (!match) return { valid: false, count: 0 }
    const start = Number(match[1])
    const end = Number(match[2] ?? match[1])
    if (!Number.isSafeInteger(end) || start < 1 || end < start || (count > 0 && end > count)) {
      return { valid: false, count: 0 }
    }
    ranges.push([start, end])
  }
  let total = 0
  let last = 0
  for (const [start, end] of ranges.sort((a, b) => a[0] - b[0])) {
    total += Math.max(0, end - Math.max(last, start - 1))
    last = Math.max(last, end)
  }
  return { valid: true, count: total }
})
const epubName = computed(() => outputs.value.find((item) => item.format === 'epub')?.path?.split(/[\\/]/).pop())
const bilingualVisionOutput = computed(() => epubName.value?.includes('_vlm_') && epubName.value.endsWith('_bilingual.epub'))
const estimatedMinutes = computed(() => {
  const samples = new Map<number, number>()
  for (const row of visionHistory.value) {
    if (row.status !== 'done' || row.model_key !== vision.value?.model_key || !row.duration_ms) continue
    samples.set(row.page_number, (samples.get(row.page_number) || 0) + row.duration_ms)
  }
  if (samples.size < 2 || !pageSelection.value.count) return null
  const averageMs = [...samples.values()].reduce((sum, value) => sum + value, 0) / samples.size
  return Math.max(1, Math.round(averageMs * pageSelection.value.count / 60_000))
})

function options(key: string, fallback: string[]): string[] {
  const raw = info.value?.[key]
  return Array.isArray(raw) ? raw.map((item) => typeof item === 'object' && item !== null && 'value' in item
    ? String((item as { value: unknown }).value) : String(item)).filter(Boolean) : fallback
}

const profiles = computed(() => options('processing_profiles', ['auto', 'text', 'layout', 'scan']))
const parsers = computed(() => options('parser_backends', ['auto', 'pymupdf4llm', 'docling', 'legacy']))
const visualModes = computed(() => options('visual_modes', ['ignore', 'images', 'structured']))
const ocrEngines = computed(() => options('ocr_engines', ['auto', 'rapidocr', 'pymupdf', 'tesseract', 'off', 'force']))
const chapterModes = computed(() => options('chapter_modes', ['auto', 'bookmarks', 'heuristics', 'llm', 'none']))
const formats = computed(() => options('formats', ['epub', 'azw3', 'mobi', 'txt']))
function ocrUnavailable(engine: string): boolean {
  if (engine === 'rapidocr') return info.value?.rapidocr === false || info.value?.onnxruntime === false
  if (engine === 'pymupdf') return info.value?.pymupdf === false
  if (engine === 'tesseract') return info.value?.tesseract === false
  return false
}
const canResume = computed(() => !!selected.value && !active.value && ['completed_with_warnings', 'stopped', 'failed', 'awaiting_review', 'pending', 'completed'].includes(selected.value.state || ''))

function message(errorValue: unknown): string {
  return errorValue instanceof Error ? errorValue.message : String(errorValue)
}

async function loadInfo(): Promise<void> {
  try { info.value = await documentApi.info() } catch (cause) { error.value = message(cause) }
}

async function refreshVision(): Promise<void> {
  if (checkingVision.value) return
  checkingVision.value = true
  try {
    vision.value = await documentApi.visionReadiness()
  } catch {
    vision.value = null
  } finally {
    checkingVision.value = false
  }
}

async function trialPages(): Promise<void> {
  const id = selectedId.value
  countingPages.value = true
  try {
    const count = selected.value?.page_count || pageCounts[id] || (await documentApi.pageCount(id)).page_count
    if (selectedId.value !== id || !count) return
    pageCounts[id] = count
    const end = Math.min(5, count)
    form.visionPages = end === 1 ? '1' : `1-${end}`
  } catch (cause) {
    error.value = message(cause)
  } finally {
    countingPages.value = false
  }
}

async function loadVisionHistory(id = selectedId.value): Promise<void> {
  visionHistory.value = []
  if (!id) return
  try {
    const result = await documentApi.visionPages(id)
    if (selectedId.value === id) visionHistory.value = result.rows
  } catch {
    // A new document may have no usable timing history.
  }
}

function selectMode(useVision: boolean): void {
  form.vision = useVision
  if (!useVision) return
  void refreshVision()
  void loadVisionHistory()
  if (!languages.value.length) {
    void api.languages().then((rows) => { languages.value = rows }).catch(() => undefined)
  }
}

async function loadDocuments(): Promise<void> {
  loading.value = true
  try {
    const result = await documentApi.list()
    documents.value = Array.isArray(result.documents) ? result.documents : []
    const requested = typeof route.query.id === 'string' ? route.query.id : selectedId.value
    const nextId = documents.value.some((doc) => doc.doc_id === requested) ? requested : (selectedId.value || documents.value[0]?.doc_id || '')
    if (nextId && nextId !== selectedId.value) await selectDocument(nextId)
    else if (nextId && !status.value) await refreshSelected(nextId)
  } catch (cause) { error.value = message(cause) }
  finally { loading.value = false }
}

async function refreshSelected(id = selectedId.value): Promise<void> {
  if (!id) return
  const [statusResult, logsResult, qcResult] = await Promise.allSettled([
    documentApi.status(id), documentApi.logs(id, 300), documentApi.qc(id),
  ])
  if (selectedId.value !== id) return
  if (statusResult.status === 'fulfilled') status.value = statusResult.value
  if (logsResult.status === 'fulfilled') logs.value = logsResult.value.lines || []
  if (qcResult.status === 'fulfilled') qc.value = qcResult.value
}

async function selectDocument(id: string): Promise<void> {
  selectedId.value = id
  error.value = ''
  await router.replace({ query: { ...route.query, id } })
  await Promise.all([refreshSelected(id), form.vision ? loadVisionHistory(id) : undefined])
}

async function uploadFile(file: File): Promise<void> {
  if (!file.name.toLowerCase().endsWith('.pdf')) { error.value = t('documents.pdfOnly'); return }
  if (file.size > maxUploadMb.value * 1024 * 1024) { error.value = t('documents.tooLarge', { limit: maxUploadMb.value }); return }
  error.value = ''
  uploadProgress.value = 0
  try {
    const uploaded = await documentApi.upload(file, (value) => { uploadProgress.value = value })
    notice.value = uploaded.duplicate ? t('documents.duplicate') : t('documents.uploaded')
    await loadDocuments()
    if (uploaded.doc_id) await selectDocument(uploaded.doc_id)
  } catch (cause) { error.value = message(cause) }
  finally { uploadProgress.value = null; if (fileInput.value) fileInput.value.value = '' }
}

function onFileChange(event: Event): void {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0]
  if (file) void uploadFile(file)
}

async function analyze(): Promise<void> {
  if (!selectedId.value) return
  analyzing.value = true
  error.value = ''
  try {
    const result = await documentApi.analyze(selectedId.value)
    notice.value = t('documents.analysisDone', { pages: Number(result.page_count) || '?' })
    await loadDocuments()
    await refreshSelected()
  } catch (cause) { error.value = message(cause) }
  finally { analyzing.value = false }
}

function startPayload(): DocumentStartPayload {
  const current = selected.value
  return {
    doc_id: selectedId.value,
    title: current?.title || undefined,
    author: current?.author || undefined,
    language: current?.language || undefined,
    ...(form.vision ? {
      vlm_enabled: true, vlm_target: form.target, vlm_pages: form.visionPages,
      vlm_output: form.visionOutput, vlm_split: form.visionSplit, vlm_mixed: form.visionMixed,
      vlm_style: form.visionStyle, vlm_glossary: form.visionGlossary,
      vlm_embed_figures: form.visionFigures,
    } : {}),
    processing_profile: form.profile,
    parser_backend: form.parser,
    visual_mode: form.visual,
    ocr: form.ocr,
    ocr_lang: form.ocrLang,
    tesseract_lang: form.tesseractLang,
    ocr_dpi: Number(form.dpi) || 200,
    chapters: form.chapters,
    formats: form.vision ? ['epub', ...form.formats.filter((f) => f === 'azw3' || f === 'mobi')] : (form.formats.length ? form.formats : ['epub']),
    proofread: { enabled: form.proofread },
    stitch_paragraphs: form.stitchParagraphs,
    remove_headers: form.removeHeaders,
    join_lines: form.joinLines,
  }
}

async function start(confirmed = false): Promise<void> {
  if (!selectedId.value || pdfMissing.value || (form.vision &&
      (!vision.value?.ready || !pageSelection.value.valid))) return
  if (form.vision && !form.visionPages.trim() && !confirmed) {
    fullVisionDialog.value = true
    return
  }
  fullVisionDialog.value = false
  starting.value = true
  error.value = ''
  try {
    status.value = await documentApi.start(startPayload())
    notice.value = t('documents.started')
    await loadDocuments()
  } catch (cause) { error.value = message(cause) }
  finally { starting.value = false }
}

async function resume(): Promise<void> {
  if (!selectedId.value) return
  error.value = ''
  try { status.value = await documentApi.resume(selectedId.value); notice.value = t('documents.resumed'); await loadDocuments() }
  catch (cause) { error.value = message(cause) }
}

async function stop(): Promise<void> {
  stopDialog.value = false
  if (!selectedId.value) return
  try { status.value = await documentApi.stop(selectedId.value); notice.value = t('documents.stopRequested') }
  catch (cause) { error.value = message(cause) }
}

function toggleFormat(format: string): void {
  if ((format === 'azw3' || format === 'mobi') && info.value?.calibre === false) return
  form.formats = form.formats.includes(format) ? form.formats.filter((item) => item !== format) : [...form.formats, format]
}

function openReview(): void {
  if (selectedId.value) void router.push(`/documents/${encodeURIComponent(selectedId.value)}/review`)
}

async function openDocsDir(): Promise<void> {
  try { await api.revealDirectory('documents') }
  catch (cause) { error.value = message(cause) }
}

async function openDocOutput(docId: string, fmt: string): Promise<void> {
  try { await api.openOutput({ kind: 'doc', doc_id: docId, fmt }) }
  catch (cause) { error.value = message(cause) }
}

async function revealDocOutput(docId: string, fmt: string): Promise<void> {
  try { await api.revealOutput({ kind: 'doc', doc_id: docId, fmt }) }
  catch (cause) { error.value = message(cause) }
}

async function deleteDocument(): Promise<void> {
  if (!deleteTarget.value) return
  deleteBusy.value = true
  try {
    await documentApi.remove(deleteTarget.value.doc_id, purgeSource.value)
    notice.value = purgeSource.value ? t('documents.deletedWithSource') : t('documents.deletedKeepSource')
    const wasSelected = selectedId.value === deleteTarget.value.doc_id
    deleteTarget.value = null
    purgeSource.value = false
    await loadDocuments()
    if (wasSelected) {
      selectedId.value = documents.value[0]?.doc_id || ''
      if (selectedId.value) await selectDocument(selectedId.value)
      else { status.value = null; logs.value = []; qc.value = null; await router.replace({ query: {} }) }
    }
  } catch (cause) { error.value = message(cause) }
  finally { deleteBusy.value = false }
}

async function sendToLibrary(): Promise<void> {
  const doc = selected.value
  if (!doc) return
  const outputName = epubName.value
  const bilingual = bilingualVisionOutput.value
  sendingToLibrary.value = true
  error.value = ''
  try {
    const response = await fetch(documentApi.downloadUrl(doc.doc_id, 'epub'))
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
    const title = (doc.title || 'document').replace(/[\\/:*?"<>|]/g, '_').slice(0, 80)
    const file = new File([await response.blob()], `${title || 'document'}.epub`, { type: 'application/epub+zip' })
    const upload = bilingual && outputName ? new File([file], outputName, { type: file.type }) : file
    await api.uploadBook(upload, () => undefined)
    notice.value = t('documents.sentToLibrary')
    await router.push(bilingual ? { path: '/layout', query: { source: outputName } } : '/library')
  } catch (cause) { error.value = message(cause) }
  finally { sendingToLibrary.value = false }
}

function statusLabel(value?: string | null): string {
  const labels: Record<string, string> = {
    pending: t('documents.statePending'), running: t('documents.stateRunning'), stopping: t('documents.stateStopping'),
    building: t('documents.stateBuilding'), awaiting_review: t('documents.stateReview'), completed: t('documents.stateCompleted'),
    completed_with_warnings: t('documents.stateWarnings'), failed: t('documents.stateFailed'), stopped: t('documents.stateStopped'),
  }
  return value ? labels[value] || value : t('common.unavailable')
}

function date(value?: number | null): string {
  return value ? new Date(value * 1000).toLocaleString() : t('common.unavailable')
}

function formatBytes(value?: number): string {
  if (!value || value <= 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB']
  let size = value
  let index = 0
  while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1 }
  return `${size.toFixed(index ? 1 : 0)} ${units[index]}`
}

async function copyLogs(): Promise<void> {
  try { await navigator.clipboard.writeText(logs.value.join('\n')); notice.value = t('common.copied') }
  catch (cause) { error.value = message(cause) }
}

function downloadLogs(): void {
  const blob = new Blob([logs.value.join('\n')], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `document-${selectedId.value.slice(0, 8)}-logs.txt`
  link.click()
  URL.revokeObjectURL(url)
}

watch(() => documentTask.status, (next) => {
  if (!next || next.doc_id !== selectedId.value) return
  const wasActive = active.value
  status.value = next
  if (wasActive && !active.value) {
    void Promise.all([loadDocuments(), refreshSelected(), form.vision ? loadVisionHistory() : undefined])
  }
})
watch(() => documentTask.logEvent, (event) => {
  if (event?.type !== 'log' || documentTask.status?.doc_id !== selectedId.value) return
  const text = String(event.text || event.msg || '')
  if (text) logs.value = [...logs.value.slice(-298), text]
})
watch(() => documentTask.connected, (connected) => {
  if (connected && selectedId.value) void refreshSelected()
})
watch(() => route.query.id, (id) => {
  if (route.name === 'documents' && typeof id === 'string' && id !== selectedId.value &&
      documents.value.some((doc) => doc.doc_id === id)) void selectDocument(id)
})

onMounted(() => {
  void api.info().then((value) => { localOpen.value = !!value.local_open }).catch(() => undefined)
  void Promise.all([loadInfo(), loadDocuments()])
  pollTimer = setInterval(() => {
    if (!documentTask.connected) void refreshSelected()
  }, 6000)
})

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<template>
  <div class="mx-auto max-w-7xl space-y-5">
    <header class="flex flex-wrap items-end justify-between gap-3">
      <div>
        <p class="text-xs font-semibold uppercase tracking-wide text-pine">{{ t('documents.eyebrow') }}</p>
        <h2 class="mt-1 font-display text-2xl font-semibold text-ink">{{ t('documents.title') }}</h2>
        <p class="mt-1 text-sm text-ink-soft">{{ t('documents.subtitle') }}</p>
      </div>
      <div class="flex flex-wrap gap-2">
        <Button v-if="localOpen" variant="outline" @click="openDocsDir"><FolderOpen class="mr-2 h-4 w-4" />{{ t('documents.openDocsDir') }}</Button>
        <Button variant="outline" :disabled="loading" @click="loadDocuments"><RefreshCw class="mr-2 h-4 w-4" />{{ t('common.refresh') }}</Button>
      </div>
    </header>

    <div v-if="error" role="alert" class="rounded-md border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">{{ error }}</div>
    <div v-if="notice" role="status" class="rounded-md border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-pine">{{ notice }}</div>

    <Card>
      <CardHeader>
        <CardTitle class="flex items-center gap-2"><Cpu class="h-5 w-5" />{{ t('documents.capabilities') }}</CardTitle>
        <CardDescription>{{ t('documents.capabilitiesHint') }}</CardDescription>
      </CardHeader>
      <CardContent class="flex flex-wrap gap-2 text-xs">
        <span v-for="(key, label) in { pymupdf: 'PyMuPDF', rapidocr: 'RapidOCR', tesseract: 'Tesseract', calibre: 'Calibre', ebooklib: 'ebooklib' }" :key="key"
          class="rounded-full border px-2.5 py-1" :class="info?.[key] ? 'border-pine/40 bg-accent-soft text-pine' : 'border-line text-ink-soft'">
          {{ label }} · {{ info?.[key] ? t('documents.available') : t('common.unavailable') }}
        </span>
        <span class="rounded-full border border-line px-2.5 py-1 text-ink-soft">{{ t('documents.uploadLimit', { limit: maxUploadMb }) }}</span>
        <span v-if="info?.doc_root" class="max-w-full truncate rounded-full border border-line px-2.5 py-1 text-ink-soft" :title="String(info.doc_root)">{{ info.doc_root }}</span>
      </CardContent>
    </Card>

    <div class="grid gap-5 xl:grid-cols-[minmax(0,0.85fr)_minmax(0,1.15fr)]">
      <div class="space-y-5">
        <Card>
          <CardHeader><CardTitle>{{ t('documents.uploadTitle') }}</CardTitle><CardDescription>{{ t('documents.uploadHint', { limit: maxUploadMb }) }}</CardDescription></CardHeader>
          <CardContent>
            <input ref="fileInput" class="hidden" type="file" accept="application/pdf,.pdf" @change="onFileChange" />
            <button type="button" class="flex w-full flex-col items-center justify-center rounded-lg border border-dashed px-5 py-8 text-center transition-colors"
              :class="dragActive ? 'border-pine bg-accent-soft text-pine' : 'border-line text-ink-soft hover:bg-panel-soft'"
              @click="fileInput?.click()" @dragover.prevent="dragActive = true" @dragleave.prevent="dragActive = false"
              @drop.prevent="dragActive = false; $event.dataTransfer?.files[0] && uploadFile($event.dataTransfer.files[0])">
              <Upload class="mb-2 h-6 w-6" />{{ t('documents.dropPdf') }}
            </button>
            <div v-if="uploadProgress !== null" class="mt-3 space-y-1"><Progress :model-value="uploadProgress" /><p class="text-right text-xs text-ink-soft">{{ uploadProgress }}%</p></div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader class="flex-row items-center justify-between gap-3">
            <div><CardTitle>{{ t('documents.library') }}</CardTitle><CardDescription>{{ t('documents.libraryHint', { count: documents.length }) }}</CardDescription></div>
            <Button v-if="selected" variant="ghost" size="sm" class="text-danger" @click="deleteTarget = selected"><Trash2 class="mr-2 h-4 w-4" />{{ t('common.delete') }}</Button>
          </CardHeader>
          <CardContent class="space-y-2">
            <button v-for="doc in documents" :key="doc.doc_id" class="w-full rounded-md border p-3 text-left transition-colors"
              :class="doc.doc_id === selectedId ? 'border-pine bg-accent-soft' : 'border-line hover:bg-panel-soft'" @click="selectDocument(doc.doc_id)">
              <span class="flex items-start justify-between gap-3">
                <span class="min-w-0"><span class="block truncate text-sm font-medium text-ink">{{ doc.title || doc.source_pdf || doc.doc_id }}</span>
                  <span class="mt-1 block text-xs text-ink-soft">{{ doc.page_count ?? '—' }} {{ t('documents.pages') }} · {{ date(doc.updated_at || doc.created_at) }}</span></span>
                <span class="shrink-0 rounded-full bg-panel-soft px-2 py-1 text-[11px] text-ink-soft">{{ statusLabel(doc.state) }}</span>
              </span>
            </button>
            <p v-if="!documents.length && !loading" class="rounded-md bg-panel-soft px-4 py-8 text-center text-sm text-ink-soft">{{ t('documents.empty') }}</p>
          </CardContent>
        </Card>
      </div>

      <div class="space-y-5">
        <Card v-if="selected">
          <CardHeader>
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div><CardTitle class="wrap-anywhere">{{ selected.title || t('documents.untitled') }}</CardTitle><CardDescription class="mt-1">{{ selected.doc_kind || t('documents.notAnalyzed') }} · {{ selected.page_count ?? '—' }} {{ t('documents.pages') }}</CardDescription></div>
              <Button variant="outline" @click="analyze" :disabled="analyzing || active || pdfMissing"><FileSearch class="mr-2 h-4 w-4" />{{ analyzing ? t('documents.analyzing') : t('documents.analyze') }}</Button>
            </div>
          </CardHeader>
          <CardContent class="space-y-5">
            <fieldset class="flex flex-wrap gap-2" :disabled="active || starting">
              <legend class="sr-only">{{ t('documents.workflowMode') }}</legend>
              <Button size="sm" :variant="form.vision ? 'outline' : 'default'" :aria-pressed="!form.vision" @click="selectMode(false)">{{ t('documents.textOcrMode') }}</Button>
              <Button size="sm" :variant="form.vision ? 'default' : 'outline'" :aria-pressed="form.vision" @click="selectMode(true)">{{ t('documents.visionMode') }}</Button>
            </fieldset>
            <div v-if="pdfMissing || form.vision" class="flex flex-wrap items-center gap-3 rounded-md border border-line bg-panel-soft p-3 text-sm" role="status">
              <span v-if="pdfMissing">{{ t('documents.pdfMissing') }}</span>
              <template v-else>
                <span>{{ checkingVision ? t('documents.visionChecking') : vision?.ready
                  ? t('documents.visionReady', { model: vision.model_key })
                  : t(vision ? 'documents.visionUnavailable' : 'documents.visionCheckFailed') }}</span>
                <RouterLink v-if="!checkingVision && !vision?.ready" to="/models" class="font-medium text-pine underline">{{ t('shell.navModels') }}</RouterLink>
                <Button variant="outline" size="sm" :disabled="checkingVision" @click="refreshVision">{{ t('documents.refresh') }}</Button>
              </template>
            </div>
            <label v-if="!form.vision" class="space-y-1 text-sm text-ink">
              {{ t('documents.parser') }}
              <select v-model="form.parser" class="ml-2 rounded-md border border-line bg-panel px-3 py-2">
                <option v-for="value in parsers" :key="value" :value="value">{{ value }}</option>
              </select>
            </label>
            <div v-if="form.vision" class="grid gap-3 sm:grid-cols-2">
              <label class="space-y-1 text-sm">{{ t('documents.visionTarget') }}<select v-model="form.target" class="block w-full rounded-md border border-line bg-panel px-3 py-2">
                <option v-if="!languages.some((lang) => lang.code === 'zh-hans')" value="zh-hans">简体中文</option>
                <option v-for="lang in languages" :key="lang.code" :value="lang.code">{{ lang.code }} · {{ lang.name }}</option>
              </select></label>
              <div>
                <label class="space-y-1 text-sm">{{ t('documents.visionPages') }}<input v-model.trim="form.visionPages" placeholder="1-5" class="block w-full rounded-md border border-line bg-panel px-3 py-2" /></label>
                <div class="mt-2 flex flex-wrap items-center gap-2 text-xs">
                  <Button variant="outline" size="sm" :disabled="countingPages || pdfMissing" @click="trialPages">{{ t('documents.visionTrial') }}</Button>
                  <span v-if="!pageSelection.valid" class="text-danger">{{ t('documents.visionInvalidPages') }}</span>
                  <span v-else-if="pageSelection.count">{{ t('documents.visionPageCount', { count: pageSelection.count }) }}</span>
                  <span v-if="pageSelection.valid && estimatedMinutes != null">{{ t('documents.visionEstimate', { minutes: estimatedMinutes }) }}</span>
                </div>
              </div>
              <label class="space-y-1 text-sm">{{ t('documents.visionOutput') }}<select v-model="form.visionOutput" class="block w-full rounded border border-line bg-panel p-2">
                <option value="translated">{{ t('documents.visionTranslated') }}</option><option value="bilingual">{{ t('documents.visionBilingual') }}</option>
              </select></label>
              <label class="space-y-1 text-sm">{{ t('documents.visionStyle') }}<input v-model="form.visionStyle" maxlength="4000" class="block w-full rounded border border-line bg-panel p-2" /></label>
              <label class="space-y-1 text-sm sm:col-span-2">{{ t('documents.visionGlossary') }}<textarea v-model="form.visionGlossary" maxlength="4000" rows="2" class="block w-full rounded border border-line bg-panel p-2" /></label>
              <label class="flex items-center gap-2 text-sm"><input v-model="form.visionSplit" type="checkbox" />{{ t('documents.visionSplit') }}</label>
              <label class="flex items-center gap-2 text-sm"><input v-model="form.visionMixed" type="checkbox" />{{ t('documents.visionMixed') }}</label>
              <label class="flex items-center gap-2 text-sm"><input v-model="form.visionFigures" type="checkbox" />{{ t('documents.visionFigures') }}</label>
            </div>
            <div v-else class="grid gap-3 sm:grid-cols-3">
              <label class="space-y-1 text-xs text-ink-soft">{{ t('documents.profile') }}<select v-model="form.profile" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"> <option v-for="value in profiles" :key="value" :value="value">{{ value }}</option></select></label>
              <label class="space-y-1 text-xs text-ink-soft">{{ t('documents.visualMode') }}<select v-model="form.visual" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"><option v-for="value in visualModes" :key="value" :value="value">{{ value }}</option></select></label>
              <label class="space-y-1 text-xs text-ink-soft">{{ t('documents.ocrEngine') }}<select v-model="form.ocr" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"><option v-for="value in ocrEngines" :key="value" :value="value" :disabled="ocrUnavailable(value)">{{ value }}{{ ocrUnavailable(value) ? ` · ${t('common.unavailable')}` : '' }}</option></select></label>
              <label class="space-y-1 text-xs text-ink-soft">{{ t('documents.ocrLanguage') }}<select v-model="form.ocrLang" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"><option v-for="value in options('ocr_langs', ['chinese+english', 'chinese', 'english'])" :key="value" :value="value">{{ value }}</option></select></label>
              <label v-if="form.ocr === 'tesseract'" class="space-y-1 text-xs text-ink-soft">{{ t('documents.tesseractLanguage') }}<select v-model="form.tesseractLang" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"><option v-for="value in options('tesseract_langs', ['chi_sim+eng', 'eng', 'chi_sim'])" :key="value" :value="value">{{ value }}</option></select></label>
              <label class="space-y-1 text-xs text-ink-soft">{{ t('documents.chapterMode') }}<select v-model="form.chapters" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"><option v-for="value in chapterModes" :key="value" :value="value">{{ value }}</option></select></label>
            </div>
            <div class="flex flex-wrap items-center gap-3">
              <label v-if="!form.vision" class="flex items-center gap-2 text-sm text-ink"><input v-model.number="form.dpi" type="number" min="72" max="600" class="w-24 rounded-md border border-line bg-panel px-2 py-1.5" />{{ t('documents.ocrDpi') }}</label>
              <label v-for="item in [{ key: 'epub', label: 'EPUB' }, { key: 'azw3', label: 'AZW3' }, { key: 'mobi', label: 'MOBI' }, { key: 'txt', label: 'TXT' }]" :key="item.key" class="flex items-center gap-2 text-sm text-ink">
                <input type="checkbox" :checked="form.vision ? item.key === 'epub' || (item.key !== 'txt' && form.formats.includes(item.key)) : form.formats.includes(item.key)" :disabled="(form.vision && (item.key === 'epub' || item.key === 'txt')) || !formats.includes(item.key) || ((item.key === 'azw3' || item.key === 'mobi') && info?.calibre === false)" @change="toggleFormat(item.key)" />{{ item.label }}
              </label>
            </div>
            <p v-if="info?.calibre === false" class="text-xs text-ink-soft">{{ t('review.calibreRequired') }}</p>
            <p v-if="form.vision" class="text-xs text-ink-soft">{{ t('documents.visionFormats') }}</p>
            <div class="grid gap-2 sm:grid-cols-2">
              <label v-if="!form.vision" class="flex items-center gap-2 text-sm text-ink"><input v-model="form.stitchParagraphs" type="checkbox" />{{ t('documents.stitchParagraphs') }}</label>
              <label v-if="!form.vision" class="flex items-center gap-2 text-sm text-ink"><input v-model="form.removeHeaders" type="checkbox" />{{ t('documents.removeHeaders') }}</label>
              <label v-if="!form.vision" class="flex items-center gap-2 text-sm text-ink"><input v-model="form.joinLines" type="checkbox" />{{ t('documents.joinLines') }}</label>
              <label v-if="!form.vision" class="flex items-center gap-2 text-sm text-ink"><input v-model="form.proofread" type="checkbox" />{{ t('documents.llmProofread') }}</label>
            </div>

            <div v-if="active" class="rounded-md border border-line bg-panel-soft p-4">
              <div class="flex items-center justify-between gap-3"><div class="flex min-w-0 items-center gap-2 text-sm font-medium text-ink"><Activity class="h-4 w-4 shrink-0" />{{ statusLabel(status?.state) }} · {{ status?.stage || t('common.unavailable') }}</div><Button variant="outline" size="sm" @click="stopDialog = true"><Square class="mr-2 h-3.5 w-3.5" />{{ t('documents.stop') }}</Button></div>
              <Progress class="mt-3" :model-value="percent" />
              <div class="mt-2 flex justify-between text-xs text-ink-soft"><span>{{ status?.done ?? 0 }} / {{ status?.total ?? '—' }}</span><span>{{ percent.toFixed(1) }}%<template v-if="status?.stage === 'vlm' && status.eta"> · {{ status.eta }}</template></span></div>
              <p v-if="status?.msg" class="mt-2 text-xs text-ink-soft">{{ status.msg }}</p>
            </div>
            <div v-else class="flex flex-wrap gap-2">
              <Button :disabled="starting || pdfMissing || (form.vision && (checkingVision || !vision?.ready || !pageSelection.valid))" @click="start()"><Play class="mr-2 h-4 w-4" />{{ starting ? t('documents.starting') : t('documents.start') }}</Button>
              <Button v-if="canResume" variant="outline" :disabled="pdfMissing" @click="resume"><RotateCcw class="mr-2 h-4 w-4" />{{ t('documents.resume') }}</Button>
              <Button variant="outline" @click="openReview"><FileText class="mr-2 h-4 w-4" />{{ t('documents.reviewPages') }}</Button>
            </div>
          </CardContent>
        </Card>

        <Card v-if="selected">
          <CardHeader><CardTitle>{{ t('documents.outputs') }}</CardTitle><CardDescription>{{ t('documents.outputsHint') }}</CardDescription></CardHeader>
          <CardContent class="space-y-2">
            <div v-for="output in outputs" :key="output.format" class="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line p-3">
              <span class="min-w-0"><span class="block text-sm font-medium text-ink">{{ output.format.toUpperCase() }}</span><span class="text-xs text-ink-soft">{{ formatBytes(output.size) }}</span></span>
              <div class="flex flex-wrap items-center gap-1.5">
                <a class="inline-flex items-center rounded-md border border-line px-3 py-1.5 text-sm text-ink hover:bg-panel-soft" :href="documentApi.downloadUrl(selected.doc_id, output.format)"><Download class="mr-2 h-4 w-4" />{{ t('common.download') }}</a>
                <Button v-if="localOpen" variant="ghost" size="sm" @click="openDocOutput(selected.doc_id, output.format)"><ExternalLink class="mr-1.5 h-3.5 w-3.5" />{{ t('common.openFile') }}</Button>
                <Button v-if="localOpen" variant="ghost" size="sm" @click="revealDocOutput(selected.doc_id, output.format)"><FolderOpen class="mr-1.5 h-3.5 w-3.5" />{{ t('common.revealFolder') }}</Button>
              </div>
            </div>
            <p v-if="!outputs.length" class="text-sm text-ink-soft">{{ t('documents.noOutputs') }}</p>
            <div v-if="outputs.some((output) => output.format === 'epub')" class="flex flex-wrap gap-2">
              <Button variant="outline" :disabled="sendingToLibrary" @click="sendToLibrary"><BookOpenCheck class="mr-2 h-4 w-4" />{{ sendingToLibrary ? t('documents.sending') : t(bilingualVisionOutput ? 'documents.sendToLayout' : 'documents.sendToLibrary') }}</Button>
              <Button variant="outline" @click="openReview"><ChevronRight class="mr-2 h-4 w-4" />{{ t('documents.openReview') }}</Button>
            </div>
          </CardContent>
        </Card>

        <Card v-if="selected">
          <CardHeader class="flex-row items-center justify-between gap-3">
            <div><CardTitle>{{ t('documents.logs') }}</CardTitle><CardDescription>{{ status?.msg || statusLabel(status?.state) }}</CardDescription></div>
            <div class="flex gap-1"><Button variant="ghost" size="icon-sm" :aria-label="t('common.copy')" @click="copyLogs"><FileText class="h-4 w-4" /></Button><Button variant="ghost" size="icon-sm" :aria-label="t('common.download')" @click="downloadLogs"><Download class="h-4 w-4" /></Button></div>
          </CardHeader>
          <CardContent><pre class="max-h-72 overflow-auto whitespace-pre-wrap wrap-anywhere rounded-md bg-ink px-3 py-3 text-xs leading-relaxed text-paper">{{ logs.join('\n') || t('documents.noLogs') }}</pre></CardContent>
        </Card>

        <Card v-if="report">
          <CardHeader><CardTitle class="flex items-center gap-2"><CircleCheck class="h-5 w-5" />{{ t('documents.qualityReport') }}</CardTitle></CardHeader>
          <CardContent class="space-y-2 text-sm text-ink-soft">
            <p>{{ t('documents.qcVerdict') }}: {{ report.verdict || '—' }} · {{ t('documents.qcScore') }}: {{ report.score ?? '—' }}</p>
            <p v-for="(item, index) in Array.isArray(report.errors) ? report.errors : []" :key="`e-${index}`" class="text-danger">{{ item }}</p>
            <p v-for="(item, index) in Array.isArray(report.warnings) ? report.warnings : []" :key="`w-${index}`">{{ item }}</p>
          </CardContent>
        </Card>
      </div>
    </div>

    <Dialog :open="deleteTarget !== null" @update:open="(value) => { if (!value && !deleteBusy) deleteTarget = null }">
      <DialogContent class="border-line bg-panel text-ink" :show-close-button="false">
        <DialogTitle>{{ t('documents.deleteTitle') }}</DialogTitle>
        <DialogDescription class="text-ink-soft">{{ t('documents.deleteHint') }}</DialogDescription>
        <label class="flex items-start gap-3 rounded-md border border-danger/30 p-3 text-sm text-ink"><input v-model="purgeSource" type="checkbox" class="mt-1" /><span>{{ t('documents.deleteSource') }}</span></label>
        <DialogFooter><Button variant="outline" :disabled="deleteBusy" @click="deleteTarget = null">{{ t('common.cancel') }}</Button><Button variant="destructive" :disabled="deleteBusy" @click="deleteDocument"><Trash2 class="mr-2 h-4 w-4" />{{ t('common.delete') }}</Button></DialogFooter>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="stopDialog">
      <DialogContent class="border-line bg-panel text-ink" :show-close-button="false">
        <DialogTitle>{{ t('documents.stopTitle') }}</DialogTitle>
        <DialogDescription class="text-ink-soft">{{ t('documents.stopHint') }}</DialogDescription>
        <DialogFooter><Button variant="outline" @click="stopDialog = false">{{ t('common.cancel') }}</Button><Button variant="destructive" @click="stop">{{ t('documents.stop') }}</Button></DialogFooter>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="fullVisionDialog">
      <DialogContent class="border-line bg-panel text-ink" :show-close-button="false">
        <DialogTitle>{{ t('documents.visionFullTitle') }}</DialogTitle>
        <DialogDescription class="text-ink-soft">{{ t('documents.confirmFullVision') }}</DialogDescription>
        <DialogFooter>
          <Button variant="outline" @click="fullVisionDialog = false">{{ t('common.cancel') }}</Button>
          <Button @click="start(true)">{{ t('documents.start') }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
