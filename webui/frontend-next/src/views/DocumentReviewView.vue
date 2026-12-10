<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ChevronLeft, ChevronRight, CircleCheck, Download, RotateCcw, Save, Sparkles, Undo2 } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import VisionDocumentReview from '@/components/VisionDocumentReview.vue'
import type { VisionPages } from '../api/documents'
import { documentApi, type DocumentBlock, type DocumentPage, type DocumentPageBlocks, type DocumentReviewPages } from '../api'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const docId = computed(() => String(route.params.id || ''))
const review = ref<DocumentReviewPages | null>(null)
const vision = ref<VisionPages | null>(null)
const checkingMode = ref(true)
const bundle = ref<DocumentPageBlocks | null>(null)
const pages = computed(() => review.value?.pages || [])
const pageCount = computed(() => Number(review.value?.page_count) || 0)
const currentPage = ref(0)
const filter = ref<'all' | 'needs'>('all')
const edits = ref<Record<string, string>>({})
const loadingList = ref(false)
const loadingPage = ref(false)
const saving = ref(false)
const actionBusy = ref(false)
const showDiff = ref(true)
const dpi = ref(120)
const selectedBlockId = ref('')
const imageWidth = ref(0)
const imageEl = ref<HTMLImageElement | null>(null)
const error = ref('')
const notice = ref('')
const buildFormats = ref(['epub'])
const info = ref<Record<string, unknown> | null>(null)

const blocks = computed(() => bundle.value?.blocks || [])
const dirtyBlocks = computed(() => blocks.value.filter((block) => (edits.value[block.block_id] ?? '') !== String(block.effective_text ?? '')))
const pageBusy = computed(() => loadingPage.value || saving.value || actionBusy.value)
const reviewActionBlocked = computed(() => !bundle.value || pageBusy.value || !!dirtyBlocks.value.length)
const pageState = computed(() => bundle.value?.page_state || null)
const diffMap = computed(() => new Map((bundle.value?.diff || []).map((item) => [item.block_id, item.ops || []])))
const progress = computed(() => review.value?.progress)
const currentStatus = computed(() => String(pageState.value?.review_status || 'unreviewed'))
const formats = computed(() => Array.isArray(info.value?.formats) ? info.value.formats.map(String) : ['epub', 'azw3', 'mobi', 'txt'])
const canCalibre = computed(() => info.value?.calibre !== false)
const scale = computed(() => {
  const pageWidth = Number(pageState.value?.width) || 0
  return pageWidth && imageWidth.value ? imageWidth.value / pageWidth : 0
})
const selectedBox = computed(() => {
  if (!selectedBlockId.value || !scale.value) return null
  const block = blocks.value.find((item) => item.block_id === selectedBlockId.value)
  if (!block) return null
  try {
    const raw: unknown = typeof block.bbox === 'string' ? JSON.parse(block.bbox) : block.bbox
    if (!Array.isArray(raw) || raw.length < 4) return null
    const [x0, y0, x1, y1] = raw.map(Number)
    if (![x0, y0, x1, y1].every(Number.isFinite)) return null
    return { left: `${x0 * scale.value}px`, top: `${y0 * scale.value}px`, width: `${Math.max(2, (x1 - x0) * scale.value)}px`, height: `${Math.max(2, (y1 - y0) * scale.value)}px` }
  } catch { return null }
})

function text(value: unknown): string { return value == null ? '' : String(value) }
function notifyError(cause: unknown): void { error.value = cause instanceof Error ? cause.message : String(cause) }

async function loadList(): Promise<void> {
  if (!docId.value) return
  loadingList.value = true
  error.value = ''
  try {
    const result = await documentApi.pages(docId.value, {
      from: 0,
      limit: 500,
      filter: filter.value === 'needs' ? 'needs_review' : undefined,
    })
    review.value = result
    if (!dirtyBlocks.value.length && (!bundle.value || !result.pages.some((item) => item.page_number === currentPage.value))) {
      const initial = Number(route.query.page)
      const next = result.pages.some((item) => item.page_number === initial) ? initial : result.pages[0]?.page_number
      if (next != null) await loadPage(next)
    }
  } catch (cause) { notifyError(cause) }
  finally { loadingList.value = false }
}

async function loadPage(nextPage: number, savedBlock?: string): Promise<void> {
  if (!docId.value || loadingPage.value || !Number.isFinite(nextPage) || nextPage < 0) return
  const switching = bundle.value !== null && nextPage !== currentPage.value
  if (switching && (pageBusy.value || (dirtyBlocks.value.length && !window.confirm(t('review.discardChanges'))))) return
  const drafts = savedBlock ? dirtyBlocks.value
    .filter((block) => block.block_id !== savedBlock)
    .map((block) => [block.block_id, edits.value[block.block_id] ?? ''] as const) : []
  loadingPage.value = true
  error.value = ''
  try {
    bundle.value = await documentApi.blocks(docId.value, nextPage)
    currentPage.value = bundle.value.page_number
    edits.value = Object.fromEntries(bundle.value.blocks.map((block) => [block.block_id, text(block.effective_text)]))
    for (const [id, draft] of drafts) edits.value[id] = draft
    selectedBlockId.value = ''
    imageWidth.value = 0
    await router.replace({ query: { ...route.query, page: String(currentPage.value) } })
  } catch (cause) { notifyError(cause) }
  finally { loadingPage.value = false }
}

async function savePage(): Promise<void> {
  if (pageBusy.value || !dirtyBlocks.value.length) return
  saving.value = true
  error.value = ''
  try {
    const rows = dirtyBlocks.value.map((block) => ({ page_number: currentPage.value, block_id: block.block_id, text: edits.value[block.block_id] ?? '' }))
    const result = await documentApi.saveCorrections(docId.value, rows)
    notice.value = t('review.saved', { count: result.saved })
    await loadPage(currentPage.value)
    await loadList()
  } catch (cause) { notifyError(cause) }
  finally { saving.value = false }
}

async function saveBlock(block: DocumentBlock): Promise<void> {
  if (pageBusy.value) return
  saving.value = true
  const value = edits.value[block.block_id] ?? ''
  try {
    await documentApi.saveCorrection({ doc_id: docId.value, page_number: currentPage.value, block_id: block.block_id, text: value })
    notice.value = t('review.blockSaved')
    await loadPage(currentPage.value, block.block_id)
    await loadList()
  } catch (cause) { notifyError(cause) }
  finally { saving.value = false }
}

async function changeStatus(next: string): Promise<void> {
  if (reviewActionBlocked.value) return
  let reason: string | undefined
  if (next === 'flagged') {
    reason = window.prompt(t('review.flagReasonPrompt')) || undefined
    if (!reason) return
  }
  actionBusy.value = true
  try {
    await documentApi.setPageStatus({ doc_id: docId.value, page_number: currentPage.value, status: next, reason })
    notice.value = t('review.statusSaved')
    await loadList()
    await loadPage(currentPage.value)
  } catch (cause) { notifyError(cause) }
  finally { actionBusy.value = false }
}

async function revertPage(): Promise<void> {
  if (reviewActionBlocked.value) return
  if (!window.confirm(t('review.revertConfirm'))) return
  actionBusy.value = true
  try {
    const result = await documentApi.revertCorrection(docId.value, currentPage.value)
    notice.value = t('review.reverted', { count: result.reverted })
    await loadPage(currentPage.value)
    await loadList()
  } catch (cause) { notifyError(cause) }
  finally { actionBusy.value = false }
}

async function revertLlm(): Promise<void> {
  if (reviewActionBlocked.value) return
  if (!window.confirm(t('review.revertLlmConfirm'))) return
  actionBusy.value = true
  try {
    const result = await documentApi.revertLlm(docId.value, currentPage.value)
    notice.value = t('review.reverted', { count: result.reverted })
    await loadPage(currentPage.value)
  } catch (cause) { notifyError(cause) }
  finally { actionBusy.value = false }
}

async function proofreadPage(): Promise<void> {
  if (reviewActionBlocked.value) return
  if (!window.confirm(t('review.proofreadConfirm'))) return
  actionBusy.value = true
  try {
    await documentApi.proofread(docId.value, [currentPage.value])
    notice.value = t('review.proofreadDone')
    await loadPage(currentPage.value)
    await loadList()
  } catch (cause) { notifyError(cause) }
  finally { actionBusy.value = false }
}

async function build(): Promise<void> {
  if (reviewActionBlocked.value || !buildFormats.value.length) return
  actionBusy.value = true
  error.value = ''
  try {
    await documentApi.build(docId.value, buildFormats.value)
    notice.value = t('review.buildStarted')
    await router.push({ path: '/documents', query: { id: docId.value } })
  } catch (cause) { notifyError(cause) }
  finally { actionBusy.value = false }
}

function opsFor(blockId: string): Array<{ kind: string; text: string }> {
  const ops = diffMap.value.get(blockId)
  if (!ops) return []
  const result: Array<{ kind: string; text: string }> = []
  for (const op of ops) {
    const type = String(op.op || '')
    if (type === 'equal') result.push({ kind: 'same', text: text(op.text) })
    else if (type === 'insert') result.push({ kind: 'added', text: text(op.text) })
    else if (type === 'delete') result.push({ kind: 'removed', text: text(op.text) })
    else if (type === 'replace') {
      if (op.before != null) result.push({ kind: 'removed', text: text(op.before) })
      result.push({ kind: 'added', text: text(op.text) })
    }
  }
  return result
}

function pageStateLabel(page: DocumentPage): string {
  const value = String(page.review_status || 'unreviewed')
  const labels: Record<string, string> = { unreviewed: t('review.unreviewed'), in_progress: t('review.inProgress'), approved: t('review.approved'), flagged: t('review.flagged') }
  return labels[value] || value
}

function toggleFormat(format: string): void {
  if (!formats.value.includes(format) || ((format === 'azw3' || format === 'mobi') && !canCalibre.value)) return
  buildFormats.value = buildFormats.value.includes(format) ? buildFormats.value.filter((item) => item !== format) : [...buildFormats.value, format]
}

function onKey(event: KeyboardEvent): void {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') { event.preventDefault(); void savePage() }
  else if (!pageBusy.value && event.altKey && event.key === 'ArrowLeft' && bundle.value?.prev_page != null) { event.preventDefault(); void loadPage(bundle.value.prev_page) }
  else if (!pageBusy.value && event.altKey && event.key === 'ArrowRight' && bundle.value?.next_page != null) { event.preventDefault(); void loadPage(bundle.value.next_page) }
}

watch(filter, () => { if (!vision.value) void loadList() })
onBeforeRouteLeave(() => !!vision.value || !dirtyBlocks.value.length || window.confirm(t('review.discardChanges')))
onMounted(async () => {
  try {
    const result = await documentApi.visionPages(docId.value)
    if (result.enabled) vision.value = result
  } catch {
    // Older document backends do not have the vision review endpoint.
  } finally {
    checkingMode.value = false
  }
  void documentApi.info().then((value) => { info.value = value }).catch(() => undefined)
  if (vision.value) return
  window.addEventListener('keydown', onKey)
  void loadList()
})
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="mx-auto max-w-[1600px] space-y-4">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <Button variant="outline" size="icon" :aria-label="t('review.back')" @click="router.push({ path: '/documents', query: { id: docId } })"><ArrowLeft class="h-4 w-4" /></Button>
        <div><p class="text-xs font-semibold uppercase tracking-wide text-pine">{{ t('review.eyebrow') }}</p><h2 class="text-xl font-semibold text-ink">{{ t('review.title') }}<template v-if="!vision && !checkingMode"> · {{ currentPage + 1 }} / {{ pageCount || '—' }}</template></h2></div>
      </div>
      <div v-if="!vision && !checkingMode" class="flex items-center gap-2"><Button variant="outline" size="icon" :disabled="pageBusy || bundle?.prev_page == null" :aria-label="t('review.previousPage')" @click="bundle?.prev_page != null && loadPage(bundle.prev_page)"><ChevronLeft class="h-4 w-4" /></Button><Button variant="outline" size="icon" :disabled="pageBusy || bundle?.next_page == null" :aria-label="t('review.nextPage')" @click="bundle?.next_page != null && loadPage(bundle.next_page)"><ChevronRight class="h-4 w-4" /></Button><Button :disabled="!dirtyBlocks.length || pageBusy" @click="savePage"><Save class="mr-2 h-4 w-4" />{{ saving ? t('review.saving') : t('review.savePage') }}</Button></div>
    </header>

    <VisionDocumentReview v-if="vision" :key="docId" :doc-id="docId" :initial="vision" :can-calibre="canCalibre" />
    <p v-else-if="checkingMode" class="text-sm text-ink-soft">{{ t('common.loading') }}</p>
    <template v-else>
    <div v-if="error" role="alert" class="rounded-md border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">{{ error }}</div>
    <div v-if="notice" role="status" class="rounded-md border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-pine">{{ notice }}</div>

    <p v-if="pageBusy" role="status" class="text-sm text-ink-soft">{{ t('review.workingOnPage') }}</p>
    <p v-else-if="dirtyBlocks.length" role="status" class="text-sm text-ink-soft">{{ t('review.saveBeforeAction') }}</p>
    <Card>
      <CardContent class="flex flex-wrap items-center gap-4 py-4">
        <div class="min-w-36"><p class="text-xs text-ink-soft">{{ t('review.progress') }}</p><p class="text-sm font-medium text-ink">{{ progress?.approved ?? 0 }} / {{ progress?.total ?? pageCount }} {{ t('review.approvedPages') }}</p></div>
        <Progress class="w-48" :model-value="Number(progress?.pct_approved) || 0" />
        <span class="text-xs text-ink-soft">{{ t('review.flaggedCount', { count: progress?.flagged ?? 0 }) }}</span><span class="text-xs text-ink-soft">{{ t('review.needsReviewCount', { count: progress?.needs_review_auto ?? 0 }) }}</span>
        <div class="ml-auto flex gap-2"><Button size="sm" :variant="filter === 'all' ? 'default' : 'outline'" :disabled="pageBusy" @click="filter = 'all'">{{ t('review.allPages') }}</Button><Button size="sm" :variant="filter === 'needs' ? 'default' : 'outline'" :disabled="pageBusy" @click="filter = 'needs'">{{ t('review.onlyNeedsReview') }}</Button></div>
      </CardContent>
    </Card>

    <div class="grid gap-4 xl:grid-cols-[280px_minmax(0,1fr)_minmax(0,1fr)]">
      <Card class="max-h-[78vh] overflow-hidden">
        <CardHeader><CardTitle>{{ t('review.pageList') }}</CardTitle><CardDescription>{{ t('review.pageListHint', { count: pages.length }) }}</CardDescription></CardHeader>
        <CardContent class="max-h-[65vh] space-y-1 overflow-auto">
          <button v-for="item in pages" :key="item.page_number" class="flex w-full items-center justify-between rounded-md border px-3 py-2 text-left text-sm"
            :class="item.page_number === currentPage ? 'border-pine bg-accent-soft text-pine' : 'border-line text-ink hover:bg-panel-soft'" :disabled="pageBusy || item.page_number === currentPage" @click="loadPage(item.page_number)">
            <span>{{ t('review.pageNumber', { page: item.page_number + 1 }) }}<span v-if="item.needs_review" class="ml-1 text-danger">•</span></span><span class="text-[11px] text-ink-soft">{{ pageStateLabel(item) }}</span>
          </button>
          <p v-if="!pages.length && !loadingList" class="py-6 text-center text-sm text-ink-soft">{{ t('review.noPages') }}</p>
        </CardContent>
      </Card>

      <Card class="max-h-[78vh] overflow-hidden">
        <CardHeader class="flex-row items-center justify-between gap-2"><div><CardTitle>{{ t('review.sourcePage') }} {{ currentPage + 1 }}</CardTitle><CardDescription>{{ pageState?.page_kind || '—' }}<span v-if="pageState?.needs_review" class="ml-2 text-danger">{{ t('review.systemReviewHint') }}</span></CardDescription></div><label class="text-xs text-ink-soft">DPI <select v-model.number="dpi" class="rounded border border-line bg-panel px-2 py-1"><option v-for="value in [80, 120, 150, 200]" :key="value" :value="value">{{ value }}</option></select></label></CardHeader>
        <CardContent class="max-h-[68vh] overflow-auto bg-panel-soft p-3">
          <div class="relative mx-auto w-fit"><img ref="imageEl" :key="`${docId}-${currentPage}-${dpi}`" :src="documentApi.pageImageUrl(docId, currentPage, dpi)" class="block h-auto max-w-full shadow" @load="imageWidth = imageEl?.clientWidth || 0" />
            <div v-if="selectedBox" class="pointer-events-none absolute border-2 border-danger bg-danger/10" :style="selectedBox" />
          </div>
          <p v-if="pageState?.review_note" class="mt-3 rounded-md bg-warning/10 p-3 text-xs text-ink">{{ t('review.flagReason') }}: {{ pageState.review_note }}</p>
        </CardContent>
      </Card>

      <Card class="max-h-[78vh] overflow-hidden">
        <CardHeader><div class="flex flex-wrap items-center justify-between gap-2"><div><CardTitle>{{ t('review.textBlocks') }}</CardTitle><CardDescription>{{ bundle?.stats?.corrected ?? 0 }} / {{ bundle?.stats?.total ?? blocks.length }} · {{ t('review.humanCorrections', { count: bundle?.stats?.by_human ?? 0 }) }} · {{ t('review.llmCorrections', { count: bundle?.stats?.by_llm ?? 0 }) }}</CardDescription></div><label class="flex items-center gap-2 text-xs text-ink-soft"><input v-model="showDiff" type="checkbox" />{{ t('review.showDiff') }}</label></div></CardHeader>
        <CardContent class="max-h-[58vh] space-y-3 overflow-auto">
          <div class="flex flex-wrap gap-2 border-b border-line pb-3">
            <Button v-for="item in [{ key: 'in_progress', label: t('review.markInProgress') }, { key: 'approved', label: t('review.markApproved') }, { key: 'flagged', label: t('review.markFlagged') }]" :key="item.key" size="sm" variant="outline" :disabled="reviewActionBlocked || currentStatus === item.key" @click="changeStatus(item.key)">{{ item.label }}</Button>
            <Button size="sm" variant="outline" :disabled="reviewActionBlocked" @click="revertPage"><Undo2 class="mr-1 h-3.5 w-3.5" />{{ t('review.revertPage') }}</Button>
            <Button v-if="(bundle?.stats?.by_llm ?? 0) > 0" size="sm" variant="outline" :disabled="reviewActionBlocked" @click="revertLlm"><RotateCcw class="mr-1 h-3.5 w-3.5" />{{ t('review.revertLlm') }}</Button>
            <Button size="sm" variant="outline" :disabled="reviewActionBlocked" @click="proofreadPage"><Sparkles class="mr-1 h-3.5 w-3.5" />{{ t('review.proofreadPage') }}</Button>
          </div>
          <article v-for="(block, index) in blocks" :key="block.block_id" class="rounded-md border border-line p-3" :class="selectedBlockId === block.block_id ? 'bg-accent-soft' : ''" @click="selectedBlockId = block.block_id">
            <div class="mb-2 flex flex-wrap items-center justify-between gap-2"><p class="text-xs font-medium text-ink-soft">#{{ block.order_index ?? index }} · {{ block.block_kind || 'body' }} · {{ block.text_origin || 'original' }}<span v-if="block.confidence != null"> · {{ Math.round(Number(block.confidence) * 100) }}%</span></p><Button size="sm" variant="ghost" :disabled="pageBusy || (edits[block.block_id] ?? '') === text(block.effective_text)" @click.stop="saveBlock(block)"><Save class="mr-1 h-3.5 w-3.5" />{{ t('review.saveBlock') }}</Button></div>
            <div v-if="showDiff && diffMap.has(block.block_id)" class="mb-2 rounded bg-panel-soft p-2 text-xs leading-relaxed text-ink"><span v-for="(segment, segmentIndex) in opsFor(block.block_id)" :key="segmentIndex" :class="segment.kind === 'added' ? 'bg-success/20 text-ink' : segment.kind === 'removed' ? 'bg-danger/15 text-danger line-through' : ''">{{ segment.text }}</span></div>
            <div class="grid gap-2 lg:grid-cols-2"><div class="rounded bg-panel-soft p-2"><p class="mb-1 text-[11px] font-semibold uppercase text-ink-soft">{{ t('review.original') }}</p><p class="whitespace-pre-wrap wrap-anywhere text-sm text-ink">{{ block.original_text }}</p></div><label class="space-y-1"><span class="block text-[11px] font-semibold uppercase text-ink-soft">{{ t('review.corrected') }}</span><textarea v-model="edits[block.block_id]" :disabled="pageBusy" rows="4" class="w-full resize-y rounded-md border border-line bg-panel px-2.5 py-2 text-sm text-ink focus:border-pine focus:outline-none" /></label></div>
          </article>
          <p v-if="!blocks.length && !loadingPage" class="py-8 text-center text-sm text-ink-soft">{{ t('review.noBlocks') }}</p>
          <p v-if="loadingPage" class="py-8 text-center text-sm text-ink-soft">{{ t('common.loading') }}</p>
        </CardContent>
      </Card>
    </div>

    <Card>
      <CardHeader><CardTitle class="flex items-center gap-2"><CircleCheck class="h-5 w-5" />{{ t('review.buildTitle') }}</CardTitle><CardDescription>{{ t('review.buildHint') }}</CardDescription></CardHeader>
      <CardContent class="flex flex-wrap items-center gap-3"><label v-for="format in ['epub', 'azw3', 'mobi']" :key="format" class="flex items-center gap-2 text-sm text-ink"><input type="checkbox" :checked="buildFormats.includes(format)" :disabled="!formats.includes(format) || ((format === 'azw3' || format === 'mobi') && !canCalibre)" @change="toggleFormat(format)" />{{ format.toUpperCase() }}</label><Button :disabled="reviewActionBlocked || !buildFormats.length" @click="build"><CircleCheck class="mr-2 h-4 w-4" />{{ t('review.build') }}</Button><a v-for="format in (['epub', 'azw3', 'mobi'] as const)" :key="`download-${format}`" v-show="(review && review.doc_id)" class="inline-flex items-center rounded-md border border-line px-3 py-2 text-sm text-ink hover:bg-panel-soft" :href="documentApi.downloadUrl(docId, format)"><Download class="mr-2 h-4 w-4" />{{ t('review.download', { format: format.toUpperCase() }) }}</a></CardContent>
      <p v-if="!canCalibre" class="px-6 pb-3 text-xs text-ink-soft">{{ t('review.calibreRequired') }}</p>
      <p v-if="!buildFormats.length" class="px-6 pb-3 text-xs text-ink-soft">{{ t('review.chooseFormat') }}</p>
    </Card>
    </template>
  </div>
</template>
