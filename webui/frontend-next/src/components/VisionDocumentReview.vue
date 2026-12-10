<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { ExternalLink, FolderOpen } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { api } from '../api'
import { documentApi, type VisionPage, type VisionPages } from '../api/documents'

const props = defineProps<{ docId: string; initial: VisionPages; canCalibre: boolean }>()
const { t } = useI18n()
const listing = ref(props.initial)
const current = ref(listing.value.selected?.[0] ?? 1)
const rows = ref<VisionPage[]>([])
const edits = ref<Record<number, string>>({})
const pending = ref(false)
const active = ref(Boolean(listing.value.busy))
const formats = ref(['epub'])
const completedFormats = ref<string[]>([])
const message = ref('')
const error = ref('')
const onlyReview = ref(false)
const preview = ref(false)
const localOpen = ref(false)
const dirty = computed(() => rows.value.some((row) => edits.value[row.split_part] !== savedText(row)))
const flaggedPages = computed(() => new Set(listing.value.rows.filter(flagged).map((row) => row.page_number)))
const visiblePages = computed(() => (listing.value.selected || []).filter((page) => !onlyReview.value || flaggedPages.value.has(page)))
const previous = computed(() => visiblePages.value.filter((page) => page < current.value).at(-1))
const next = computed(() => visiblePages.value.find((page) => page > current.value))
let timer: ReturnType<typeof setInterval> | undefined

function flagged(row: VisionPage): boolean {
  return row.status === 'needs_review' && !row.edited && row.edited_md == null
}

function savedText(row: VisionPage): string {
  return row.edited_md ?? row.raw_markdown ?? ''
}

function canDiscard(): boolean {
  return !dirty.value || window.confirm(t('review.visionDiscard'))
}

function openPage(page: number | undefined): void {
  if (page && page !== current.value && !pending.value && canDiscard()) void handle(() => loadPage(page))
}

function pickPage(event: Event): void {
  const control = event.target as HTMLSelectElement
  openPage(Number(control.value))
  control.value = String(current.value)
}

function keyNavigation(event: KeyboardEvent): void {
  if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  if (event.target instanceof HTMLElement &&
      event.target.closest('input, textarea, select, [contenteditable]')) return
  event.preventDefault()
  openPage(event.key === 'ArrowLeft' ? previous.value : next.value)
}

function beforeUnload(event: BeforeUnloadEvent): void {
  if (dirty.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

// Vue escapes every text node. The preview never injects model-generated HTML.
function previewLines(value: string) {
  return value.split('\n').flatMap((line) => {
    if (!line.trim()) return []
    const heading = line.match(/^#{1,4}\s+(.+)/)
    const list = line.match(/^\s*([-*+]|\d+\.)\s+(.+)/)
    const quote = line.match(/^>\s*(.+)/)
    if (heading) return [{ kind: 'h4', text: heading[1] }]
    if (list) return [{ kind: 'p', text: `${list[1]?.endsWith('.') ? list[1] : '•'} ${list[2]}` }]
    if (quote) return [{ kind: 'blockquote', text: quote[1] }]
    return [{ kind: 'p', text: line }]
  })
}

function toggleFormat(format: string): void {
  formats.value = formats.value.includes(format) ? formats.value.filter((item) => item !== format) : [...formats.value, format]
}

async function handle(action: () => Promise<void>, clear = true): Promise<void> {
  pending.value = true
  if (clear) {
    error.value = ''
    message.value = ''
  }
  try {
    await action()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    pending.value = false
  }
}

async function loadPage(page: number): Promise<void> {
  const result = await documentApi.visionPages(props.docId, page)
  current.value = page
  rows.value = result.rows
  edits.value = Object.fromEntries(rows.value.map((row) => [row.split_part, row.edited_md ?? row.raw_markdown ?? '']))
}

async function refresh(): Promise<void> {
  const status = await documentApi.status(props.docId)
  listing.value = await documentApi.visionPages(props.docId)
  active.value = ['running', 'stopping', 'building'].includes(status.state || '')
  completedFormats.value = [...new Set((status.outputs ?? []).map((output) => output.format))]
  if (!active.value) {
    if (!dirty.value) await loadPage(current.value)
    if (status.error) error.value = status.error
    else if (status.state) message.value = status.state === 'completed_with_warnings'
      ? t('documents.stateWarnings') : t('documents.visionUpdated')
  }
}

async function save(row: VisionPage, reset = false): Promise<void> {
  if (reset && edits.value[row.split_part] !== savedText(row) && !canDiscard()) return
  await handle(async () => {
    await documentApi.saveVisionPage(props.docId, current.value, row.split_part,
      reset ? null : (edits.value[row.split_part] ?? ''))
    message.value = t('review.blockSaved')
    listing.value = await documentApi.visionPages(props.docId)
    const result = await documentApi.visionPages(props.docId, current.value)
    rows.value = result.rows
    if (reset) edits.value[row.split_part] = rows.value.find((item) => item.split_part === row.split_part)?.raw_markdown ?? ''
  })
}

async function run(retry: boolean): Promise<void> {
  if (dirty.value) {
    if (!retry || !canDiscard()) return
  }
  await handle(async () => {
    if (retry) {
      await documentApi.retryVisionPage(props.docId, current.value)
      edits.value = Object.fromEntries(rows.value.map((row) => [row.split_part, savedText(row)]))
    } else {
      await documentApi.build(props.docId, props.canCalibre ? formats.value : ['epub'])
    }
    active.value = true
  })
}

onMounted(() => {
  window.addEventListener('keydown', keyNavigation)
  window.addEventListener('beforeunload', beforeUnload)
  void api.info().then((res) => { localOpen.value = Boolean(res.local_open) }).catch(() => undefined)
  void handle(refresh)
  timer = setInterval(() => {
    if (active.value && !pending.value) void handle(refresh, false)
  }, 1500)
})
onBeforeRouteLeave(canDiscard)
onBeforeRouteUpdate((to, from) => to.params.id === from.params.id || canDiscard())
onUnmounted(() => {
  clearInterval(timer)
  window.removeEventListener('keydown', keyNavigation)
  window.removeEventListener('beforeunload', beforeUnload)
})
</script>

<template>
  <section class="space-y-4">
    <div class="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel p-4">
      <label class="flex items-center gap-2 text-sm">
        {{ t('review.visionPage') }}
        <select :value="current" :disabled="pending" class="rounded-md border border-line bg-panel px-3 py-2"
          @change="pickPage">
          <option v-if="onlyReview && !flaggedPages.has(current)" :value="current" disabled>{{ current }}</option>
          <option v-for="page in visiblePages" :key="page" :value="page">
            {{ page }}{{ flaggedPages.has(page) ? ' · !' : '' }}
          </option>
        </select>
      </label>
      <Button variant="outline" :disabled="pending || previous == null" aria-keyshortcuts="Alt+ArrowLeft" @click="openPage(previous)">{{ t('review.visionPrevious') }}</Button>
      <Button variant="outline" :disabled="pending || next == null" aria-keyshortcuts="Alt+ArrowRight" @click="openPage(next)">{{ t('review.visionNext') }}</Button>
      <label class="flex items-center gap-2 text-sm"><input v-model="onlyReview" type="checkbox" />{{ t('review.onlyNeedsReview') }}</label>
      <Button variant="outline" :disabled="active || pending" @click="run(true)">{{ t('review.visionRetry') }}</Button>
      <span v-if="active" role="status" class="text-sm">{{ t('documents.stateRunning') }}</span>
      <span class="text-sm text-ink-soft">{{ t('review.visionCounts', { total: listing.selected?.length || 0, review: flaggedPages.size }) }}</span>
    </div>

    <p v-if="error" role="alert" class="rounded border border-danger/30 p-3 text-sm text-danger">{{ error }}</p>
    <p v-if="message" role="status" class="text-sm text-ink-soft">{{ message }}</p>

    <div class="grid gap-4 lg:grid-cols-2">
      <div class="max-h-[72vh] overflow-auto rounded-lg border border-line bg-panel-soft p-3">
        <img :src="documentApi.pageImageUrl(docId, current - 1, 150)" :alt="t('review.sourcePage') + ' ' + current" class="mx-auto max-w-full" />
      </div>
      <div class="space-y-4 rounded-lg border border-line bg-panel p-4">
        <Button variant="outline" size="sm" :aria-pressed="preview" @click="preview = !preview">{{ t(preview ? 'review.visionEdit' : 'review.visionPreview') }}</Button>
        <p v-if="dirty" role="status" class="text-sm text-ink-soft">{{ t('review.visionUnsaved') }}</p>
        <p v-if="listing.mode === 'bilingual'" class="text-xs text-ink-soft">{{ t('review.visionBilingualHint') }}</p>
        <p v-if="!rows.length" class="text-sm text-ink-soft">{{ t('review.visionEmpty') }}</p>
        <article v-for="row in rows" :key="row.split_part" class="space-y-2">
          <div v-if="preview" class="space-y-2 rounded-md border border-line p-3 text-sm">
            <component :is="line.kind" v-for="(line, index) in previewLines(edits[row.split_part] || '')" :key="index"
              :class="{ 'font-semibold': line.kind === 'h4', 'border-l-2 border-line pl-3': line.kind === 'blockquote' }">{{ line.text }}</component>
          </div>
          <label v-else class="block text-sm">
            {{ t('review.visionMarkdown') }} <template v-if="row.split_part"> · {{ row.split_part }}</template>
            {{ flagged(row) ? ' · ' + t('review.systemReviewHint') : '' }}
            <textarea v-model="edits[row.split_part]" rows="11" :disabled="active || pending"
              class="mt-2 block w-full rounded border border-line bg-panel p-2 font-mono text-sm" />
          </label>
          <p v-if="row.model_key" class="text-xs text-ink-soft">
            {{ row.model_key }}<template v-if="row.duration_ms != null"> · {{ t('review.visionDuration', { seconds: (row.duration_ms / 1000).toFixed(1) }) }}</template>
          </p>
          <p v-if="row.error_msg" class="text-sm text-danger">
            {{ row.finish_reason && ['empty', 'repeated', 'format', 'length', 'invalid', 'drawing_code'].includes(row.finish_reason)
              ? t(`review.visionReason_${row.finish_reason}`) : row.error_msg }}
          </p>
          <div class="flex flex-wrap gap-2">
            <Button size="sm" :disabled="active || pending || !edits[row.split_part]?.trim()" @click="save(row)">{{ t('review.saveBlock') }}</Button>
            <Button size="sm" variant="outline" :disabled="active || pending || row.edited_md == null" @click="save(row, true)">{{ t('review.visionReset') }}</Button>
          </div>
        </article>
      </div>
    </div>

    <div class="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel p-4">
      <label v-for="format in ['azw3', 'mobi']" :key="format" class="flex items-center gap-2 text-sm">
        <input type="checkbox" :checked="formats.includes(format)" :disabled="active || pending || !canCalibre" @change="toggleFormat(format)" />{{ format.toUpperCase() }}
      </label>
      <p v-if="!canCalibre" class="text-xs text-ink-soft">{{ t('review.calibreRequired') }}</p>
      <Button :disabled="active || pending || dirty" @click="run(false)">{{ t('review.visionBuild') }}</Button>
      <a v-for="format in completedFormats" :key="format" :href="documentApi.downloadUrl(docId, format)"
        class="rounded border border-line px-3 py-2 text-sm">{{ t('review.download', { format: format.toUpperCase() }) }}</a>
      <template v-if="localOpen && completedFormats.length">
        <Button v-for="format in completedFormats" :key="`open-${format}`" variant="outline" size="sm"
          @click="void api.openOutput({ kind: 'doc', doc_id: docId, fmt: format })">
          <ExternalLink class="mr-1.5 size-3.5" />{{ t('common.openFile') }} ({{ format.toUpperCase() }})
        </Button>
        <Button variant="ghost" size="sm"
          @click="void api.revealOutput({ kind: 'doc', doc_id: docId, fmt: completedFormats[0]! })">
          <FolderOpen class="mr-1.5 size-3.5" />{{ t('common.revealFolder') }}
        </Button>
      </template>
    </div>
  </section>
</template>
