<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Book, Contents, Rendition } from 'epubjs'
import { useI18n } from 'vue-i18n'
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'
import { api, downloadUrl, type OutputRow } from '../api'
import type { LayoutSettings } from '../lib/layout-presets'
import { flattenNavigation, prepareEpubDocument, readerTheme, type ReaderChapter } from '../lib/epub-reader'

const props = defineProps<{ settings: LayoutSettings }>()
const { t } = useI18n()
type ScreenMode = 'single' | 'dual'

const outputs = ref<OutputRow[]>([])
const selectedName = ref('')
const screenMode = ref<ScreenMode>('single')
const chapters = ref<ReaderChapter[]>([])
const chapterHref = ref('')
const loadingList = ref(false)
const loadingBook = ref(false)
const error = ref('')
const leftContainer = ref<HTMLDivElement | null>(null)
const rightContainer = ref<HTMLDivElement | null>(null)

const epubOutputs = computed(() => outputs.value.filter((output) =>
  output.format.toLowerCase() === 'epub' && output.name.toLowerCase().endsWith('.epub')))
const outputLabel = (output: OutputRow): string => {
  const kind = output.layout ? t('layout.readerLayout')
    : output.preview ? t('layout.readerTrial') : output.canonical ? t('layout.readerFinal') : output.name
  return `${output.book} · ${kind}`
}

let activeBooks: Book[] = []
let activeRenditions: Rendition[] = []
let loadGeneration = 0
let fetchController: AbortController | null = null
let skipChapterWatchFor: string | null = null

function disposeReader(): void {
  activeRenditions.forEach((rendition) => rendition.destroy())
  activeBooks.forEach((book) => book.destroy())
  activeRenditions = []
  activeBooks = []
}

async function loadOutputs(): Promise<void> {
  loadingList.value = true
  error.value = ''
  try {
    const rows = await api.outputs()
    outputs.value = rows.filter((row) => row.format.toLowerCase() === 'epub'
      && row.name.toLowerCase().endsWith('.epub'))
    if (!outputs.value.some((row) => row.name === selectedName.value)) {
      selectedName.value = outputs.value[0]?.name ?? ''
    }
  } catch {
    outputs.value = []
    error.value = t('layout.readerLoadFailed')
  } finally {
    loadingList.value = false
  }
}

function makeRendition(book: Book, element: HTMLElement, pane: 'both' | 'source' | 'translation'): Rendition {
  const options = {
    width: '100%',
    height: '100%',
    flow: 'paginated',
    spread: 'none',
    minSpreadWidth: 0,
    allowScriptedContent: false,
    allowPopups: false,
  } as NonNullable<Parameters<Book['renderTo']>[1]> & { allowPopups: false }
  const rendition = book.renderTo(element, options)
  rendition.themes.default(readerTheme(props.settings, pane))
  return rendition
}

async function openSelected(): Promise<void> {
  const generation = ++loadGeneration
  fetchController?.abort()
  fetchController = null
  disposeReader()
  chapters.value = []
  chapterHref.value = ''
  error.value = ''
  loadingBook.value = false
  if (!selectedName.value) return

  await nextTick()
  if (!leftContainer.value) return
  loadingBook.value = true
  const controller = new AbortController()
  fetchController = controller

  try {
    const response = await fetch(downloadUrl('/api/download', { name: selectedName.value }), {
      signal: controller.signal,
      credentials: 'same-origin',
    })
    if (!response.ok) throw new Error('download failed')
    const bytes = await response.arrayBuffer()
    const { default: ePub } = await import('epubjs')
    const books = screenMode.value === 'dual'
      ? [ePub(bytes.slice(0)), ePub(bytes.slice(0))]
      : [ePub(bytes)]
    await Promise.all(books.map((book) => book.ready))
    if (generation !== loadGeneration) {
      books.forEach((book) => book.destroy())
      return
    }
    activeBooks = books
    books.forEach((book) => {
      book.spine.hooks.content.register((document: Document) =>
        prepareEpubDocument(document, props.settings.readingOrder))
    })

    const navigation = await books[0]!.loaded.navigation
    chapters.value = flattenNavigation(navigation.toc)
    const firstHref = chapters.value[0]?.href ?? books[0]!.spine.get(0)?.href ?? ''
    chapterHref.value = firstHref
    await nextTick()
    if (generation !== loadGeneration || !leftContainer.value) {
      books.forEach((book) => book.destroy())
      return
    }

    activeRenditions = [
      makeRendition(books[0]!, leftContainer.value, screenMode.value === 'dual' ? 'source' : 'both'),
    ]
    if (screenMode.value === 'dual' && rightContainer.value && books[1]) {
      activeRenditions.push(makeRendition(books[1], rightContainer.value, 'translation'))
    }
    await Promise.all(activeRenditions.map((rendition) =>
      firstHref ? rendition.display(firstHref) : rendition.display()))
  } catch {
    if (controller.signal.aborted || generation !== loadGeneration) return
    disposeReader()
    error.value = t('layout.readerLoadFailed')
  } finally {
    if (generation === loadGeneration) loadingBook.value = false
  }
}

function applySettings(): void {
  activeRenditions.forEach((rendition, index) => {
    const pane = screenMode.value === 'dual' ? (index === 0 ? 'source' : 'translation') : 'both'
    rendition.themes.default(readerTheme(props.settings, pane))
    const contentPages = rendition.getContents() as unknown as Contents[]
    contentPages.forEach((contents) =>
      prepareEpubDocument(contents.document, props.settings.readingOrder))
  })
}

async function displayChapter(): Promise<void> {
  if (!chapterHref.value || !activeRenditions.length) return
  try {
    await Promise.all(activeRenditions.map((rendition) => rendition.display(chapterHref.value)))
  } catch {
    error.value = t('layout.readerLoadFailed')
  }
}

async function keepDualChapterInSync(): Promise<void> {
  if (screenMode.value !== 'dual' || activeRenditions.length < 2) return
  const sourceLocation = activeRenditions[0]!.location
  const translationLocation = activeRenditions[1]!.location
  if (!sourceLocation?.start?.cfi || !translationLocation?.start) return

  if (sourceLocation.start.href !== translationLocation.start.href) {
    await activeRenditions[1]!.display(sourceLocation.start.cfi)
  }
  const sourcePath = sourceLocation.start.href.split('#')[0]
  const chapter = chapters.value.find((item) => item.href.split('#')[0] === sourcePath)
  if (chapter && chapterHref.value !== chapter.href) {
    skipChapterWatchFor = chapter.href
    chapterHref.value = chapter.href
  }
}

async function turnPage(direction: 'previous' | 'next'): Promise<void> {
  if (!activeRenditions.length) return
  try {
    await Promise.all(activeRenditions.map((rendition) =>
      direction === 'previous' ? rendition.prev() : rendition.next()))
    await keepDualChapterInSync()
  } catch {
    error.value = t('layout.readerLoadFailed')
  }
}

watch([selectedName, screenMode], () => void openSelected(), { flush: 'post' })
watch(() => props.settings, applySettings, { deep: true })
watch(chapterHref, (href) => {
  if (skipChapterWatchFor === href) {
    skipChapterWatchFor = null
    return
  }
  void displayChapter()
})

onMounted(() => void loadOutputs())
onBeforeUnmount(() => {
  loadGeneration += 1
  fetchController?.abort()
  disposeReader()
})
</script>

<template>
  <section class="rounded-xl border border-line bg-panel shadow-sm">
    <header class="flex flex-wrap items-start justify-between gap-3 border-b border-line px-4 py-4 sm:px-5">
      <div>
        <h3 class="text-base font-semibold text-ink">{{ t('layout.readerTitle') }}</h3>
        <p class="mt-1 text-sm text-ink-soft">{{ t('layout.readerHint') }}</p>
      </div>
      <span class="rounded-full bg-accent-soft px-2.5 py-1 text-xs font-medium text-ink">{{ t('layout.levelTwo') }}</span>
    </header>

    <div class="space-y-4 p-4 sm:p-5">
      <div class="grid gap-3 md:grid-cols-[minmax(220px,1fr)_minmax(220px,1fr)_auto] md:items-end">
        <label class="block space-y-1.5 text-sm font-medium text-ink">
          <span>{{ t('layout.readerChooseBook') }}</span>
          <select v-model="selectedName" :disabled="loadingList || !epubOutputs.length" class="w-full rounded-md border border-line bg-panel px-3 py-2">
            <option value="" disabled>{{ t('layout.readerChooseBook') }}</option>
            <option v-for="output in epubOutputs" :key="output.name" :value="output.name">{{ outputLabel(output) }}</option>
          </select>
        </label>

        <label class="block space-y-1.5 text-sm font-medium text-ink">
          <span>{{ t('layout.readerChapter') }}</span>
          <select v-model="chapterHref" :disabled="!chapters.length || loadingBook" class="w-full rounded-md border border-line bg-panel px-3 py-2">
            <option v-for="chapter in chapters" :key="chapter.id" :value="chapter.href">
              {{ `${'　'.repeat(Math.min(chapter.depth, 6))}${chapter.label}` }}
            </option>
          </select>
        </label>

        <div class="flex flex-wrap gap-2">
          <button type="button" class="rounded-md border border-line px-3 py-2 text-sm text-ink hover:bg-accent-soft" :aria-pressed="screenMode === 'single'" @click="screenMode = 'single'">{{ t('layout.readerSingle') }}</button>
          <button type="button" class="rounded-md border border-line px-3 py-2 text-sm text-ink hover:bg-accent-soft" :aria-pressed="screenMode === 'dual'" @click="screenMode = 'dual'">{{ t('layout.readerDual') }}</button>
        </div>
      </div>

      <p v-if="loadingList || loadingBook" class="text-sm text-ink-soft" role="status">{{ t('layout.readerLoading') }}</p>
      <p v-if="error" class="rounded-md border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800" role="alert">{{ error }}</p>
      <p v-if="!loadingList && !epubOutputs.length && !error" class="rounded-md border border-dashed border-line px-4 py-8 text-center text-sm text-ink-soft">
        {{ t('layout.readerNoBooks') }}
      </p>

      <div v-if="epubOutputs.length" class="flex items-center justify-center gap-3">
        <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-2 text-sm text-ink disabled:opacity-50" :disabled="loadingBook || !activeRenditions.length" :aria-label="t('layout.readerPrevious')" @click="turnPage('previous')">
          <ChevronLeft class="size-4" />{{ t('layout.readerPrevious') }}
        </button>
        <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-2 text-sm text-ink disabled:opacity-50" :disabled="loadingBook || !activeRenditions.length" :aria-label="t('layout.readerNext')" @click="turnPage('next')">
          {{ t('layout.readerNext') }}<ChevronRight class="size-4" />
        </button>
      </div>

      <div v-if="epubOutputs.length" class="grid min-w-0 gap-4 md:grid-cols-2">
        <section v-if="screenMode === 'dual'" class="min-w-0 space-y-2">
          <h4 class="text-center text-sm font-medium text-ink">{{ t('layout.sourceText') }}</h4>
          <div ref="leftContainer" class="mx-auto aspect-[79/105] w-full max-w-[32rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
        </section>
        <section class="min-w-0 space-y-2" :class="screenMode === 'single' ? 'md:col-span-2' : ''">
          <h4 v-if="screenMode === 'dual'" class="text-center text-sm font-medium text-ink">{{ t('layout.translationText') }}</h4>
          <div v-if="screenMode === 'single'" ref="leftContainer" class="mx-auto aspect-[79/105] w-full max-w-[36rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
          <div v-else ref="rightContainer" class="mx-auto aspect-[79/105] w-full max-w-[32rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
        </section>
      </div>
      <p v-if="chapters.length === 0 && selectedName && !loadingBook && !error && epubOutputs.length" class="text-center text-xs text-ink-soft">
        {{ t('layout.readerNoChapters') }}
      </p>
    </div>
  </section>
</template>
