<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BookOpenText, ChevronLeft, ChevronRight, Cpu, LoaderCircle, Plus, X } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { api, type BookRow, type GlossaryTerm } from '../api'
import { errorMessage } from '../stores/library'

const props = defineProps<{
  book: BookRow
  language: string
  targetName: string
  onlyFilelist: string
  translateTags: string
  local: boolean
  ready: boolean
  mismatch: boolean
  locked: boolean
}>()
const enabled = defineModel<boolean>({ required: true })
const emit = defineEmits<{ saved: [count: number, language: string] }>()
const { t } = useI18n()
const open = ref(false)
const pending = ref<'read' | 'generate' | 'save' | ''>('')
const error = ref('')
const feedback = ref('')
const saved = ref(false)
const revision = ref('')
const query = ref('')
const page = ref(0)
const pageSize = 20
type Row = GlossaryTerm & { id: number; candidate?: boolean }
const rows = ref<Row[]>([])
let nextId = 0
let requestId = 0

// Keep the row in view while the user replaces the word they searched for.
const matches = ref<Set<number> | null>(null)
watch(query, value => {
  page.value = 0
  const q = value.trim().toLowerCase()
  matches.value = q ? new Set(rows.value
    .filter(r => [r.src, r.dst, r.reading, r.note].some(v => v?.toLowerCase().includes(q)))
    .map(r => r.id)) : null
})
const matching = computed(() => matches.value ? rows.value.filter(r => matches.value?.has(r.id)) : rows.value)
const visible = computed(() => matching.value.slice(page.value * pageSize, (page.value + 1) * pageSize))
const readingFields = ref(/^(ja|jpn)(-|_|$)/i.test(props.book.language ?? ''))
const pages = computed(() => Math.ceil(matching.value.length / pageSize))
const invalid = computed(() => {
  const keys = new Set<string>()
  for (const row of rows.value) {
    const key = row.src.trim().toLowerCase()
    if (!key || !row.dst.trim()) return t('terms.incomplete')
    if (keys.has(key)) return t('terms.duplicate', { term: row.src.trim() })
    keys.add(key)
  }
  return ''
})
const canGenerate = computed(() => props.local && props.ready && !props.locked && !props.mismatch)

function close() {
  if (pending.value === 'save') return
  ++requestId
  open.value = false
  pending.value = ''
}

async function review(generate: boolean) {
  const id = ++requestId
  open.value = true
  error.value = feedback.value = revision.value = query.value = ''
  rows.value = []
  page.value = 0
  pending.value = 'read'
  try {
    const data = await api.glossary(props.book.name)
    if (id !== requestId) return
    if (data.terms.some(term => term.reading)) readingFields.value = true
    rows.value = data.terms.map(term => ({ ...term, id: nextId++ }))
    emit('saved', data.count, data.language || '')
    if (!data.revision) {
      error.value = t('terms.restart')
      return
    }
    if (data.count && data.language && data.language !== props.targetName) {
      error.value = t('terms.mismatch', { language: data.language })
      return
    }
    revision.value = data.revision
    if (generate && canGenerate.value) await suggest()
  } catch (err) {
    if (id === requestId) error.value = errorMessage(err)
  } finally {
    if (id === requestId) pending.value = ''
  }
}

async function suggest() {
  if (!canGenerate.value || !revision.value) return
  const id = requestId
  pending.value = 'generate'
  error.value = feedback.value = ''
  try {
    const draft = await api.suggestTerms(props.book.name, props.language, props.onlyFilelist, props.translateTags)
    if (id !== requestId) return
    const known = new Set(rows.value.map(row => row.src.trim().toLowerCase()))
    const added = draft.terms.filter(term => !known.has(term.src.toLowerCase())).slice(0, 2000 - rows.value.length)
    if (added.some(term => term.reading)) readingFields.value = true
    rows.value.unshift(...added.map(term => ({ ...term, id: nextId++, candidate: true })))
    query.value = ''
    page.value = 0
    feedback.value = t(added.length ? 'terms.generated' : 'terms.noNew', { n: added.length, chars: draft.sample_chars })
  } catch (err) {
    if (id === requestId) error.value = errorMessage(err)
  } finally {
    if (id === requestId) pending.value = ''
  }
}

function add() {
  rows.value.unshift({ id: nextId++, src: '', dst: '' })
  query.value = ''
  page.value = 0
}

function remove(row: Row) {
  rows.value = rows.value.filter(item => item.id !== row.id)
  page.value = Math.max(0, Math.min(page.value, pages.value - 1))
}

async function save() {
  if (pending.value || !revision.value || invalid.value || !rows.value.length) return
  pending.value = 'save'
  error.value = ''
  try {
    const terms = rows.value.map(({ src, dst, count, note, reading }) => ({ src: src.trim(), dst: dst.trim(), count, note, reading: reading?.trim() || undefined }))
    const result = await api.saveTerms(props.book.name, props.language, revision.value, terms)
    emit('saved', result.count, props.targetName)
    enabled.value = true
    saved.value = true
    open.value = false
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    pending.value = ''
  }
}
</script>

<template>
  <section class="space-y-2 rounded-xl border border-line bg-panel-soft/40 p-3 text-sm text-ink">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <label class="inline-flex items-center gap-2 font-medium">
        <input type="checkbox" :checked="enabled && !mismatch" class="size-4 accent-pine"
          :disabled="locked || mismatch" @change="enabled = !enabled; saved = false" />
        {{ t('studio.glossary') }}
        <span class="rounded-full bg-accent-soft px-2 text-xs tabular-nums text-pine">{{ book.terms_count || 0 }}</span>
      </label>
      <div class="flex flex-wrap gap-1.5">
        <Button v-if="local" size="sm" variant="outline" :disabled="!canGenerate" @click="review(true)">
          <Cpu />{{ t('terms.generate') }}
        </Button>
        <Button size="sm" variant="ghost" :disabled="locked" @click="review(false)">
          <BookOpenText />{{ t('terms.review') }}
        </Button>
      </div>
    </div>
    <p v-if="mismatch" class="text-xs text-warn">{{ t('terms.mismatch', { language: book.terms_language }) }}</p>
    <p v-else-if="saved && enabled" role="status" class="text-xs text-pine">{{ t('terms.saved', { n: book.terms_count }) }}</p>
    <p v-else class="text-xs leading-relaxed text-ink-soft">
      {{ book.terms_count ? t('studio.glossaryHint') : t(local ? 'terms.quickHint' : 'terms.cloudHint') }}
    </p>

    <Dialog :open="open" @update:open="v => { if (!v) close() }">
      <DialogContent class="flex max-h-[90dvh] min-w-0 flex-col gap-3 overflow-hidden p-4 sm:max-w-2xl sm:p-6">
        <DialogHeader class="min-w-0 pr-6 text-left">
          <DialogTitle class="truncate">{{ t('terms.title') }} · {{ book.name }}</DialogTitle>
          <DialogDescription>
            {{ t('terms.description', { language }) }}
            {{ local ? t(onlyFilelist ? 'terms.selected' : 'terms.sample') : '' }}
          </DialogDescription>
        </DialogHeader>
        <div v-if="pending === 'read' || pending === 'generate'" role="status" class="flex items-center gap-2 rounded-lg bg-accent-soft p-4 text-sm text-pine">
          <LoaderCircle class="size-4 shrink-0 animate-spin" />{{ t(pending === 'read' ? 'common.loading' : 'terms.working') }}
        </div>
        <template v-else>
          <div class="flex flex-wrap gap-2">
            <Input v-model="query" type="search" class="min-w-32 flex-1" :placeholder="t('terms.search')" :aria-label="t('terms.search')" />
            <Button v-if="local" size="sm" variant="outline" :disabled="!canGenerate || !revision || !!pending || rows.length >= 2000" @click="suggest"><Cpu />{{ t('terms.generate') }}</Button>
            <Button variant="outline" size="sm" :disabled="!revision || !!pending || rows.length >= 2000" @click="add"><Plus />{{ t('terms.add') }}</Button>
          </div>
          <p v-if="feedback" role="status" class="rounded-lg bg-accent-soft px-3 py-2 text-xs text-pine">{{ feedback }}</p>
          <label class="flex items-center gap-2 text-xs text-ink-soft">
            <input v-model="readingFields" type="checkbox" class="accent-pine" />
            {{ t('terms.readingHelp') }}
          </label>
          <div class="min-h-0 space-y-2 overflow-y-auto pr-1">
            <div v-if="visible.length" class="sticky top-0 grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_2rem] gap-2 bg-panel py-1 text-xs font-medium text-ink-soft">
              <span>{{ t('terms.source') }}</span><span>{{ t('terms.target') }} · {{ language }}</span>
            </div>
            <div v-for="row in visible" :key="row.id" class="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_2rem] items-center gap-2">
              <Input v-model="row.src" :aria-label="t('terms.source')" :maxlength="200" :disabled="!revision || !!pending"
                :class="row.candidate ? 'border-pine/50 bg-accent-soft/40' : ''" />
              <Input v-model="row.dst" :aria-label="t('terms.target')" :maxlength="200" :disabled="!revision || !!pending" />
              <Button variant="ghost" size="icon-sm" :disabled="!revision || !!pending" :aria-label="t('terms.remove', { term: row.src })" @click="remove(row)"><X /></Button>
              <Input v-if="readingFields" v-model="row.reading" class="col-span-2 h-8 text-sm" :maxlength="80"
                :aria-label="t('terms.reading') + ' ' + row.src" :placeholder="t('terms.reading')" :disabled="!revision || !!pending" />
            </div>
            <p v-if="!visible.length" class="py-5 text-center text-sm text-ink-soft">{{ t(query ? 'terms.noMatch' : 'terms.empty') }}</p>
          </div>
          <div v-if="pages > 1" class="flex items-center justify-center gap-3 text-sm">
            <Button variant="ghost" size="icon-sm" :disabled="!page" :aria-label="t('shelf.prev')" @click="page--"><ChevronLeft /></Button>
            <span>{{ page + 1 }} / {{ pages }}</span>
            <Button variant="ghost" size="icon-sm" :disabled="page >= pages - 1" :aria-label="t('shelf.next')" @click="page++"><ChevronRight /></Button>
          </div>
          <p v-if="error || invalid" role="alert" class="break-words text-sm text-danger">{{ error || invalid }}</p>
        </template>
        <DialogFooter class="flex-wrap gap-2">
          <Button variant="outline" :disabled="pending === 'save'" @click="close">{{ t('common.cancel') }}</Button>
          <Button :disabled="!!pending || !revision || !rows.length || !!invalid || locked" @click="save">{{ t('terms.save', { n: rows.length }) }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </section>
</template>
