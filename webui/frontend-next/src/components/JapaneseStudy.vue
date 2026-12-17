<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ChevronDown, ChevronLeft, ChevronRight, Download, Languages, Loader2 } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { api, downloadUrl, type BookRow, type ChapterInfo, type JapanesePage } from '../api'
import { errorDetail } from '../api/client'
import { errorMessage } from '../stores/library'

const props = defineProps<{ book: BookRow; chapters: ChapterInfo[] }>()
const { t } = useI18n()
const open = ref(/^(ja|jpn)(-|_|$)/i.test(props.book.language ?? ''))
const edition = ref('source')
const kana = ref(true)
const loans = ref(true)
const page = ref<JapanesePage | null>(null)
const titles = computed(() => {
  const lookup = new Map(props.chapters.map((entry) => [entry.file_name, entry.title]))
  return page.value?.chapters.map((name, i) => {
    const fallback = t('study.section', { n: i + 1 })
    if (props.book.type === 'txt') return fallback
    const title = lookup.get(name) || props.chapters.find(entry => name.endsWith('/' + entry.file_name))?.title
    return title ? `${i + 1} · ${title}` : fallback
  })
})
const busy = ref(false)
const exporting = ref(false)
const problem = ref('')
const exportError = ref('')
const annotations = computed(() => page.value?.tokens.some(([, , kind]) =>
  (kind === 'kana' && kana.value) || (kind === 'loan' && loans.value)))
const enabled = (kind: string) => kind === 'existing' || (kind === 'kana' && kana.value) || (kind === 'loan' && loans.value)
let requested = -1

async function show(chapter = -1) {
  if (busy.value) return
  requested = chapter
  busy.value = true
  problem.value = ''
  exportError.value = ''
  try {
    page.value = await api.japanese(props.book.name, edition.value, chapter)
  } catch (err) {
    problem.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

function toggle() {
  open.value = !open.value
  if (open.value && !page.value) void show()
}

async function download() {
  exporting.value = true
  exportError.value = ''
  try {
    const url = downloadUrl('/api/books/japanese', {
      name: props.book.name, edition: edition.value, kana: String(kana.value), loans: String(loans.value), download: 'true',
    })
    const res = await fetch(url)
    if (!res.ok || !res.headers.get('content-type')?.includes('application/epub+zip')) {
      throw new Error(errorDetail(await res.json().catch(() => null), t('detail.exportFailed')))
    }
    const link = document.createElement('a')
    link.href = URL.createObjectURL(await res.blob())
    const suffix = edition.value === 'source' ? '' : '_bilingual'
    link.download = props.book.name.replace(/\.[^.]+$/, '') + suffix + '_ja-reading.epub'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 60000)
  } catch (err) {
    exportError.value = errorMessage(err)
  } finally {
    exporting.value = false
  }
}

onMounted(() => { if (open.value) void show() })
</script>

<template>
  <Card class="gap-0 overflow-hidden py-0">
    <button type="button" class="flex w-full items-center gap-3 px-4 py-4 text-left hover:bg-panel-soft sm:px-6"
      :aria-expanded="open" @click="toggle">
      <span class="rounded-lg bg-accent-soft p-2 text-pine"><Languages class="size-5" /></span>
      <span class="min-w-0 flex-1">
        <span class="block font-semibold text-ink">{{ t('study.title') }}</span>
        <span class="mt-0.5 block text-xs text-ink-soft">{{ t('study.subtitle') }}</span>
      </span>
      <ChevronDown class="size-4 text-ink-soft transition-transform" :class="{ 'rotate-180': open }" />
    </button>
    <CardContent v-if="open" class="space-y-3 border-t border-line px-4 py-4 sm:px-6">
      <div class="flex flex-wrap items-center gap-3 text-sm">
        <label class="flex cursor-pointer items-center gap-1.5 font-medium text-pine">
          <input v-model="kana" type="checkbox" class="size-4 accent-current" :disabled="exporting" />{{ t('study.kana') }}
        </label>
        <label class="flex cursor-pointer items-center gap-1.5 font-medium text-indigo-700 dark:text-indigo-300">
          <input v-model="loans" type="checkbox" class="size-4 accent-current" :disabled="exporting" />{{ t('study.loans') }}
        </label>
        <select v-if="book.type === 'epub' && book.has_bilingual" v-model="edition" :disabled="busy || exporting"
          class="max-w-full rounded-md border border-line bg-panel px-2 py-1.5 text-sm text-ink sm:ml-auto"
          :aria-label="t('study.edition')" @change="page = null; show()">
          <option v-for="v in ['source', 'bilingual', 'translation']" :key="v" :value="v">{{ t('study.' + v) }}</option>
        </select>
      </div>
      <div v-if="page" class="flex items-center gap-1">
        <Button size="icon-sm" variant="outline" :aria-label="t('shelf.prev')" :disabled="busy || page.chapter === 0" @click="show(page.chapter - 1)"><ChevronLeft /></Button>
        <select :value="page.chapter" class="min-w-0 flex-1 truncate rounded-md border border-line bg-panel px-2 py-1.5 text-sm text-ink"
          :disabled="busy" :aria-label="t('study.chapter')" @change="show(Number(($event.target as HTMLSelectElement).value))">
          <option v-for="(title, i) in titles" :key="i" :value="i">{{ title }}</option>
        </select>
        <span class="px-1 text-xs tabular-nums text-ink-soft">{{ page.chapter + 1 }} / {{ page.chapters.length }}</span>
        <Button size="icon-sm" variant="outline" :aria-label="t('shelf.next')" :disabled="busy || page.chapter >= page.chapters.length - 1" @click="show(page.chapter + 1)"><ChevronRight /></Button>
      </div>
      <p v-if="busy" role="status" class="flex items-center gap-2 py-6 text-sm text-ink-soft">
        <Loader2 class="size-4 animate-spin" />{{ t('common.loading') }}
      </p>
      <p v-else-if="problem" role="alert" class="text-sm text-danger">
        {{ problem }} <Button variant="outline" size="sm" @click="show(requested)">{{ t('common.retry') }}</Button>
      </p>
      <template v-else-if="page">
        <div :key="page.chapter" class="reading max-h-96 overflow-y-auto whitespace-pre-line rounded-lg border border-line bg-panel-soft/50 px-4 py-4 text-ink sm:px-6"
          lang="ja" tabindex="0" role="region" :aria-label="t('study.preview')">
          <template v-for="([base, label, kind], i) in page.tokens" :key="i"><ruby v-if="label && enabled(kind)">{{ base }}<rt
            :class="kind === 'loan' ? 'text-indigo-700 dark:text-indigo-300' : kind === 'kana' ? 'text-pine' : 'text-ink-soft'">{{ label }}</rt></ruby><template v-else>{{ base }}</template></template>
        </div>
        <p v-if="!annotations && (kana || loans)" class="text-xs text-ink-soft">{{ t('study.none') }}</p>
      </template>
      <div class="flex flex-wrap items-center gap-3">
        <p class="min-w-40 flex-1 text-xs leading-relaxed text-ink-soft">{{ t('study.hint') }}</p>
        <Button size="sm" :disabled="busy || exporting || !page || !!problem || (!kana && !loans)" @click="download">
          <Loader2 v-if="exporting" class="animate-spin" /><Download v-else />{{ t('study.download') }}
        </Button>
      </div>
      <p v-if="exportError" role="alert" class="text-sm text-danger">{{ exportError }}</p>
    </CardContent>
  </Card>
</template>

<style scoped>
.reading {
  font-family: "Yu Mincho", "Hiragino Mincho ProN", "Noto Serif CJK JP", serif;
  font-size: 1.2rem;
  line-height: 2.45;
  overflow-wrap: anywhere;
  line-break: strict;
  ruby-position: over;
}
rt {
  font-family: "Yu Gothic", "Hiragino Kaku Gothic ProN", "Noto Sans CJK JP", sans-serif;
  font-size: 0.56em;
  font-weight: 500;
}
</style>
