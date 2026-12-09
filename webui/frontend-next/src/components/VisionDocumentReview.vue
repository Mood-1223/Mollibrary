<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Button } from '@/components/ui/button'
import { documentApi, type VisionPage, type VisionPages } from '../api/documents'

const props = defineProps<{ docId: string; initial: VisionPages }>()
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
const visiblePages = computed(() => (listing.value.selected || []).filter((page) =>
  !onlyReview.value || listing.value.rows.some((row) => row.page_number === page && flagged(row))))
let timer: ReturnType<typeof setInterval> | undefined

function flagged(row: VisionPage): boolean {
  return row.status === 'needs_review' && !row.edited && row.edited_md == null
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
    await loadPage(current.value)
    if (status.error) error.value = status.error
    else if (status.state) message.value = status.state === 'completed_with_warnings'
      ? t('documents.stateWarnings') : t('documents.visionUpdated')
  }
}

async function save(row: VisionPage, reset = false): Promise<void> {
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
  await handle(async () => {
    if (retry) await documentApi.retryVisionPage(props.docId, current.value)
    else await documentApi.build(props.docId, formats.value)
    active.value = true
  })
}

onMounted(() => {
  void handle(refresh)
  timer = setInterval(() => {
    if (active.value && !pending.value) void handle(refresh, false)
  }, 1500)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="space-y-4">
    <div class="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel p-4">
      <label class="flex items-center gap-2 text-sm">
        {{ t('review.visionPage') }}
        <select :value="current" :disabled="pending" class="rounded border border-line bg-panel p-2"
          @change="handle(() => loadPage(Number(($event.target as HTMLSelectElement).value)))">
          <option v-for="page in visiblePages" :key="page" :value="page">
            {{ page }}{{ listing.rows.some((row) => row.page_number === page && flagged(row)) ? ' · !' : '' }}
          </option>
        </select>
      </label>
      <label class="flex items-center gap-2 text-sm"><input v-model="onlyReview" type="checkbox" />{{ t('review.onlyNeedsReview') }}</label>
      <Button variant="outline" :disabled="active || pending" @click="run(true)">{{ t('review.visionRetry') }}</Button>
      <span v-if="active" role="status" class="text-sm">{{ t('documents.stateRunning') }}</span>
    </div>

    <p v-if="error" role="alert" class="rounded border border-danger/30 p-3 text-sm text-danger">{{ error }}</p>
    <p v-if="message" role="status" class="text-sm text-ink-soft">{{ message }}</p>

    <div class="grid gap-4 lg:grid-cols-2">
      <div class="max-h-[72vh] overflow-auto rounded-lg border border-line bg-panel-soft p-3">
        <img :src="documentApi.pageImageUrl(docId, current - 1, 150)" :alt="t('review.sourcePage') + ' ' + current" class="mx-auto max-w-full" />
      </div>
      <div class="space-y-4 rounded-lg border border-line bg-panel p-4">
        <p v-if="listing.mode === 'bilingual'" class="text-xs text-ink-soft">{{ t('review.visionBilingualHint') }}</p>
        <p v-if="!rows.length" class="text-sm text-ink-soft">{{ t('review.visionEmpty') }}</p>
        <article v-for="row in rows" :key="row.split_part" class="space-y-2">
          <label class="block text-sm">
            {{ t('review.visionMarkdown') }} <template v-if="row.split_part"> · {{ row.split_part }}</template>
            {{ flagged(row) ? ' · ' + t('review.systemReviewHint') : '' }}
            <textarea v-model="edits[row.split_part]" rows="11" :disabled="active || pending"
              class="mt-2 block w-full rounded border border-line bg-panel p-2 font-mono text-sm" />
          </label>
          <p v-if="row.error_msg" class="text-sm text-danger">{{ row.error_msg }}</p>
          <div class="flex flex-wrap gap-2">
            <Button size="sm" :disabled="active || pending || !edits[row.split_part]?.trim()" @click="save(row)">{{ t('review.saveBlock') }}</Button>
            <Button size="sm" variant="outline" :disabled="active || pending || row.edited_md == null" @click="save(row, true)">{{ t('review.visionReset') }}</Button>
          </div>
        </article>
      </div>
    </div>

    <div class="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel p-4">
      <label v-for="format in ['azw3', 'mobi']" :key="format" class="flex items-center gap-2 text-sm">
        <input type="checkbox" :checked="formats.includes(format)" :disabled="active || pending" @change="toggleFormat(format)" />{{ format.toUpperCase() }}
      </label>
      <Button :disabled="active || pending" @click="run(false)">{{ t('review.visionBuild') }}</Button>
      <a v-for="format in completedFormats" :key="format" :href="documentApi.downloadUrl(docId, format)"
        class="rounded border border-line px-3 py-2 text-sm">{{ t('review.download', { format: format.toUpperCase() }) }}</a>
    </div>
  </section>
</template>
