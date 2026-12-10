<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Button } from '@/components/ui/button'
import { ApiError, api, downloadUrl, type LanguageRow } from '../api'
import {
  referenceMergeApi,
  type MergeInputs, type ReferenceChapterMatch, type ReferenceJob, type ReferencePlan, type ReferenceRow,
} from '../api/book-merge'
import { errorMessage } from '../stores/library'

const props = defineProps<{ inputs: MergeInputs; sourceChapter: string; translationChapter: string }>()
const emit = defineEmits<{
  matches: [rows: ReferenceChapterMatch[]]
  editing: [busy: boolean, hasDrafts: boolean]
}>()
const { t } = useI18n()
const jobKey = 'mollibrary.reference-merge.job'
const languages = ref<LanguageRow[]>([])
const language = ref('zh-hans')
const job = ref<ReferenceJob | null>(null)
const error = ref('')
const polling = ref(false)
const busy = ref<'chapters' | 'plan' | 'start' | null>(null)
const chapterSeconds = ref<number | null>(null)
const drafts = ref<{ source: string; target: string; data: ReferencePlan; confirmed: boolean }[]>([])
const matchCount = ref<number | null>(null)
const jobActive = computed(() => !!job.value && !['completed', 'failed'].includes(job.value.stage))
const locked = computed(() => !!busy.value || jobActive.value)
const active = computed(() => drafts.value.find(draft => draft.source === props.sourceChapter && draft.target === props.translationChapter))
const approved = computed(() => drafts.value.filter(draft => draft.confirmed))
const approvedSeconds = computed(() => (chapterSeconds.value ?? 0) + approved.value.reduce((sum, draft) => sum + draft.data.seconds, 0))
const validPlan = computed(() => {
  const draft = active.value
  if (!draft) return false
  let last = 0
  for (const row of draft.data.rows) {
    if (row.action === 'translate') continue
    const a = row.translation_from
    const b = row.translation_to
    if (a == null || b == null || !Number.isInteger(a) || !Number.isInteger(b)
      || last >= a || a > b || b > draft.data.target.length) return false
    last = b
  }
  return true
})
const stats = computed(() => {
  const rows = approved.value.flatMap(draft => draft.data.rows)
  return {
    reuse: rows.filter(row => row.action === 'reuse').reduce((n, row) => n + row.source_to - row.source_from + 1, 0),
    reference: rows.filter(row => row.action === 'reference').reduce((n, row) => n + row.source_to - row.source_from + 1, 0),
    translate: rows.filter(row => row.action === 'translate').reduce((n, row) => n + row.source_to - row.source_from + 1, 0),
  }
})
let timer: ReturnType<typeof setTimeout> | undefined
let mounted = true

watch([locked, drafts, job], () => emit('editing', locked.value, drafts.value.length > 0 && !job.value?.output && !jobActive.value), { deep: true })
onMounted(async () => {
  void api.languages().then(rows => { languages.value = rows }).catch(() => undefined)
  const pending = sessionStorage.getItem(jobKey)
  if (pending) await refreshJob(pending)
})
onBeforeUnmount(() => {
  mounted = false
  clearTimeout(timer)
  emit('editing', false, false)
})

async function matchChapters(): Promise<void> {
  busy.value = 'chapters'
  error.value = ''
  try {
    const result = await referenceMergeApi.chapters(props.inputs)
    chapterSeconds.value = result.seconds
    matchCount.value = result.matches.length
    emit('matches', result.matches)
  } catch (cause) { error.value = errorMessage(cause) }
  finally { busy.value = null }
}

async function analyze(): Promise<void> {
  if (!props.sourceChapter || locked.value) return
  if (active.value && !window.confirm(t('bookRef.rerun'))) return
  busy.value = 'plan'
  error.value = ''
  try {
    const result = await referenceMergeApi.plan({ ...props.inputs, source_chapter: props.sourceChapter, translation_chapter: props.translationChapter })
    const draft = { source: props.sourceChapter, target: props.translationChapter, data: result, confirmed: false }
    drafts.value = [...drafts.value.filter(item => item.source !== draft.source), draft]
  } catch (cause) { error.value = errorMessage(cause) }
  finally { busy.value = null }
}

function markEdited(): void {
  if (active.value) active.value.confirmed = false
  if (!jobActive.value) job.value = null
}

function adjustReference(row: ReferenceRow): void {
  row.score = null
  markEdited()
}

function split(row: ReferenceRow): void {
  const draft = active.value
  if (!draft) return
  const replacements = Array.from({ length: row.source_to - row.source_from + 1 }, (_, offset) => ({
    ...row, source_from: row.source_from + offset, source_to: row.source_from + offset,
    translation_from: null, translation_to: null, score: null, action: 'translate' as const,
  }))
  draft.data.rows.splice(draft.data.rows.indexOf(row), 1, ...replacements)
  markEdited()
}

function span(a: number, b: number): string { return a === b ? String(a) : `${a}–${b}` }

function excerpt(rows: ReferencePlan['source'], a: number | null, b: number | null): string {
  return a == null || b == null || a < 1 || b < a ? '' : rows.slice(a - 1, b).map(row => row.text).join('\n\n')
}

async function refreshJob(id: string): Promise<void> {
  try {
    const state = await referenceMergeApi.status(id)
    if (!mounted) return
    polling.value = false
    job.value = state
    if (jobActive.value) timer = setTimeout(() => void refreshJob(id), 1000)
    else sessionStorage.removeItem(jobKey)
  } catch (cause) {
    if (!mounted) return
    if (cause instanceof ApiError && cause.status === 404) {
      sessionStorage.removeItem(jobKey)
      job.value = null
      error.value = errorMessage(cause)
      polling.value = false
    } else {
      polling.value = true
      timer = setTimeout(() => void refreshJob(id), 3000)
    }
  }
}

async function start(): Promise<void> {
  if (!approved.value.length || locked.value) return
  busy.value = 'start'
  error.value = ''
  try {
    job.value = await referenceMergeApi.start({
      ...props.inputs, target_language: language.value,
      chapters: approved.value.map(draft => ({ source_chapter: draft.source, translation_chapter: draft.target, rows: draft.data.rows })),
    })
    sessionStorage.setItem(jobKey, job.value.id)
    void refreshJob(job.value.id)
  } catch (cause) { error.value = errorMessage(cause) }
  finally { busy.value = null }
}
</script>

<template>
  <section class="space-y-4 rounded-md border border-line p-3">
    <div class="flex flex-wrap gap-2">
      <Button variant="outline" :disabled="locked" @click="matchChapters">{{ t('bookRef.match') }}</Button>
      <Button :disabled="locked || !sourceChapter" @click="analyze">{{ t('bookRef.analyze') }}</Button>
    </div>
    <p v-if="busy" role="status" class="text-xs text-ink-soft">{{ t('common.loading') }}</p>
    <p v-else-if="matchCount !== null" role="status" class="text-xs text-ink-soft">{{ t('bookRef.matched', { count: matchCount }) }}</p>
    <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
    <p v-if="!active && !busy" class="text-xs text-ink-soft">{{ t('bookRef.help') }}</p>

    <div v-if="active" class="space-y-3">
      <p class="text-sm text-ink-soft">{{ t('bookRef.reviewHint', { seconds: active.data.seconds }) }}</p>
      <fieldset class="max-h-[42rem] space-y-2 overflow-y-auto pr-2" :disabled="locked">
        <div v-for="row in active.data.rows" :key="row.source_from" class="rounded-md border border-line p-2 text-sm">
          <div class="flex flex-wrap items-center gap-2">
            <strong>#{{ span(row.source_from, row.source_to) }}</strong>
            <span v-if="row.kind === 'quoted'" class="text-xs font-medium text-pine">{{ t('bookRef.quoted') }}</span>
            <span v-if="row.score !== null" class="text-xs text-ink-soft">{{ t('bookRef.score', { score: row.score }) }}</span>
            <Button v-if="row.source_from !== row.source_to" variant="ghost" size="sm" @click="split(row)">{{ t('bookRef.split') }}</Button>
            <select v-model="row.action" :aria-label="t('bookRef.actionFor', { row: row.source_from })" class="rounded border border-line bg-panel p-1" @change="markEdited">
              <option value="reuse" :disabled="!active.data.target.length">{{ t('bookRef.reuse') }}</option>
              <option value="reference" :disabled="!active.data.target.length">{{ t('bookRef.reference') }}</option>
              <option value="translate">{{ t('bookRef.translate') }}</option>
            </select>
            <template v-if="row.action !== 'translate'">
              <input v-model.number="row.translation_from" type="number" min="1" :max="active.data.target.length" :aria-label="t('bookRef.targetStart', { row: row.source_from })" class="w-16 rounded border border-line bg-panel p-1" @input="adjustReference(row)">
              <input v-model.number="row.translation_to" type="number" min="1" :max="active.data.target.length" :aria-label="t('bookRef.targetEnd', { row: row.source_from })" class="w-16 rounded border border-line bg-panel p-1" @input="adjustReference(row)">
            </template>
          </div>
          <details class="mt-1" :open="row.kind === 'quoted'">
            <summary class="cursor-pointer truncate text-ink-soft">{{ active.data.source[row.source_from - 1]?.text }}</summary>
            <div class="grid gap-2 sm:grid-cols-2">
              <p class="whitespace-pre-wrap">{{ excerpt(active.data.source, row.source_from, row.source_to) }}</p>
              <p class="whitespace-pre-wrap text-pine">{{ row.action === 'translate' ? t('bookRef.noReference') : excerpt(active.data.target, row.translation_from, row.translation_to) }}</p>
            </div>
          </details>
        </div>
      </fieldset>
      <details class="text-xs">
        <summary class="cursor-pointer text-pine">{{ t('bookRef.referenceList') }}</summary>
        <ol class="max-h-60 space-y-1 overflow-y-auto">
          <li v-for="row in active.data.target" :key="row.index" class="whitespace-pre-wrap">#{{ row.index }} · {{ row.text }}</li>
        </ol>
      </details>
      <div class="flex flex-wrap items-center gap-2">
        <Button variant="outline" :disabled="!validPlan || locked" @click="active.confirmed = true">{{ t('bookRef.confirm') }}</Button>
        <span v-if="active.confirmed" role="status" class="text-sm text-pine">{{ t('bookRef.confirmed') }}</span>
        <span v-else-if="!validPlan" class="text-sm text-warn">{{ t('bookRef.badRanges') }}</span>
      </div>
    </div>

    <div class="space-y-2 border-t border-line pt-3">
      <p class="text-sm">{{ t('bookRef.summary', { chapters: approved.length, ...stats }) }}</p>
      <div class="flex flex-wrap items-end gap-2">
        <label class="grid gap-1 text-xs">{{ t('bookRef.language') }}
          <select v-model="language" :disabled="locked" class="rounded border border-line bg-panel p-2">
            <option v-if="!languages.some(row => row.code === 'zh-hans')" value="zh-hans">简体中文</option>
            <option v-for="row in languages" :key="row.code" :value="row.code">{{ row.code }} · {{ row.name }}</option>
          </select>
        </label>
        <Button :disabled="!approved.length || locked" @click="start">{{ t('bookRef.run') }}</Button>
      </div>
      <p v-if="!approved.length" class="text-xs text-ink-soft">{{ t('bookRef.needChapter') }}</p>
      <p v-if="polling" role="status" class="text-sm text-warn">{{ t('bookRef.polling') }}</p>
      <p v-if="jobActive && job" role="status" class="text-sm">{{ t(`bookRef.${job.stage}`, job) }}</p>
      <p v-if="job?.error" role="alert" class="text-sm text-danger">{{ job.error }}</p>
      <div v-if="job?.output" class="space-y-2 rounded-md bg-accent-soft p-3" role="status">
        <p class="break-all text-sm font-medium">{{ job.output.name }}</p>
        <p class="text-sm">{{ t('bookRef.result', job.output) }}</p>
        <p v-if="approved.length" class="text-xs text-ink-soft">{{ t('bookRef.alignmentTime', { seconds: approvedSeconds.toFixed(1) }) }}</p>
        <div class="flex flex-wrap gap-2">
          <Button size="sm" as-child><a :href="downloadUrl('/api/download', { name: job.output.name })">{{ t('common.download') }}</a></Button>
          <Button size="sm" variant="outline" as-child><RouterLink :to="{path:'/layout',query:{source:job.output.name}}">{{ t('shell.navLayout') }}</RouterLink></Button>
        </div>
      </div>
    </div>
  </section>
</template>
