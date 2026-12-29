<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Book, Contents, Rendition } from 'epubjs'
import { useI18n } from 'vue-i18n'
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'
import { api, downloadUrl, type OutputRow } from '../api'
import { cloneLayoutSettings, ORIGINAL_DEFAULT_ID, type LayoutPreset, type LayoutSettings } from '../lib/layout-presets'
import {
  CURRENT_DRAFT_ID,
  ensureReaderFontFace,
  flattenNavigation,
  prepareEpubDocument,
  readerTheme,
  type ReaderChapter,
  type ReaderPane,
} from '../lib/epub-reader'
import { loadNotoFontFaceCss, selectedNotoAssets } from '../lib/noto-fonts'

const props = defineProps<{ settings: LayoutSettings, presets: LayoutPreset[], initialName?: string }>()
const { t } = useI18n()
type ScreenMode = 'single' | 'dual' | 'compare'

const outputs = ref<OutputRow[]>([])
const selectedName = ref('')
// 外部入口（如翻译工作台的“排版试读”）带指定成品名时优先选中；
// 父组件与面板各自异步加载 outputs，这里等名字与可用列表都就绪后再消费一次。
let pendingInitialName = props.initialName ?? ''

function tryApplyInitialName(): void {
  if (!pendingInitialName) return
  if (!outputs.value.some((row) => row.name === pendingInitialName)) return
  selectedName.value = pendingInitialName
  pendingInitialName = ''
}

watch(() => props.initialName, (name) => {
  if (name && !pendingInitialName) pendingInitialName = name
  tryApplyInitialName()
})
const screenMode = ref<ScreenMode>('single')
const chapters = ref<ReaderChapter[]>([])
const chapterHref = ref('')
const loadingList = ref(false)
const loadingBook = ref(false)
const error = ref('')
const leftContainer = ref<HTMLDivElement | null>(null)
const rightContainer = ref<HTMLDivElement | null>(null)
const leftPresetId = ref<string>(ORIGINAL_DEFAULT_ID)
const rightPresetId = ref<string>(CURRENT_DRAFT_ID)

const epubOutputs = computed(() => outputs.value.filter((output) =>
  output.format.toLowerCase() === 'epub' && output.name.toLowerCase().endsWith('.epub')))
const outputLabel = (output: OutputRow): string => {
  const kind = output.layout ? t('layout.readerLayout')
    : output.study
      ? t(output.study === 'ja-short' ? 'studio.badgeStudyShort' : 'studio.badgeStudyReading')
      : output.preview
        ? t('layout.readerTrial')
        : output.locale
          ? t('layout.readerLocale', { locale: output.locale })
          : output.canonical ? t('layout.readerFinal') : output.name
  return `${output.book} · ${kind}`
}

const screenPresetOptions = computed(() => [
  ...props.presets.map((preset) => ({
    id: preset.id,
    label: preset.immutable ? t('layout.originalDefault') : preset.name,
  })),
  { id: CURRENT_DRAFT_ID, label: t('layout.readerCurrentDraft') },
])

function resolveScreenSettings(presetId: string): LayoutSettings {
  if (presetId === CURRENT_DRAFT_ID) return cloneLayoutSettings(props.settings)
  const preset = props.presets.find((item) => item.id === presetId)
    ?? props.presets.find((item) => item.id === ORIGINAL_DEFAULT_ID)
  return cloneLayoutSettings(preset?.settings ?? props.settings)
}

const leftSettings = computed(() => resolveScreenSettings(leftPresetId.value))
const rightSettings = computed(() => resolveScreenSettings(rightPresetId.value))

function renditionSettings(index: number): LayoutSettings {
  if (screenMode.value === 'compare') return index === 0 ? leftSettings.value : rightSettings.value
  return props.settings
}

function renditionPane(index: number): ReaderPane {
  if (screenMode.value !== 'dual') return 'both'
  return index === 0 ? 'source' : 'translation'
}

let activeBooks: Book[] = []
let activeRenditions: Rendition[] = []
let loadGeneration = 0
let fontCssGeneration = 0
let fetchController: AbortController | null = null
let skipChapterWatchFor: string | null = null
const fontFaceCss = ref('')

async function refreshReaderFontCss(): Promise<void> {
  const generation = ++fontCssGeneration
  const assets = selectedNotoAssets([props.settings, leftSettings.value, rightSettings.value])
  const css = assets.length
    ? await loadNotoFontFaceCss(assets.map((asset) => asset.value))
    : ''
  if (generation === fontCssGeneration) fontFaceCss.value = css
}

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
    tryApplyInitialName()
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

function makeRendition(book: Book, element: HTMLElement, index: number): Rendition {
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
  rendition.themes.default(readerTheme(renditionSettings(index), renditionPane(index)))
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
    const books = screenMode.value === 'single'
      ? [ePub(bytes)]
      : [ePub(bytes.slice(0)), ePub(bytes.slice(0))]
    await Promise.all(books.map((book) => book.ready))
    if (generation !== loadGeneration) {
      books.forEach((book) => book.destroy())
      return
    }
    activeBooks = books
    await refreshReaderFontCss()
    books.forEach((book, index) => {
      book.spine.hooks.content.register((document: Document) => {
        prepareEpubDocument(document, renditionSettings(index).readingOrder)
        ensureReaderFontFace(document, fontFaceCss.value)
      })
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

    activeRenditions = [makeRendition(books[0]!, leftContainer.value, 0)]
    if (screenMode.value !== 'single' && rightContainer.value && books[1]) {
      activeRenditions.push(makeRendition(books[1], rightContainer.value, 1))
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

async function applySettings(): Promise<void> {
  await refreshReaderFontCss()
  activeRenditions.forEach((rendition, index) => {
    const settings = renditionSettings(index)
    rendition.themes.default(readerTheme(settings, renditionPane(index)))
    const contentPages = rendition.getContents() as unknown as Contents[]
    contentPages.forEach((contents) => {
      prepareEpubDocument(contents.document, settings.readingOrder)
      ensureReaderFontFace(contents.document, fontFaceCss.value)
    })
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

async function turnSharedPage(direction: 'previous' | 'next'): Promise<void> {
  if (!activeRenditions.length) return
  try {
    await Promise.all(activeRenditions.map((rendition) =>
      direction === 'previous' ? rendition.prev() : rendition.next()))
    await keepDualChapterInSync()
  } catch {
    error.value = t('layout.readerLoadFailed')
  }
}

async function turnScreenPage(screenIndex: 0 | 1, direction: 'previous' | 'next'): Promise<void> {
  const rendition = activeRenditions[screenIndex]
  if (!rendition) return
  try {
    await (direction === 'previous' ? rendition.prev() : rendition.next())
    const path = rendition.location?.start?.href?.split('#')[0]
    if (!path) return
    const chapter = chapters.value.find((item) => item.href.split('#')[0] === path)
    if (chapter && chapterHref.value !== chapter.href) {
      skipChapterWatchFor = chapter.href
      chapterHref.value = chapter.href
    }
  } catch {
    error.value = t('layout.readerLoadFailed')
  }
}

watch([selectedName, screenMode], () => void openSelected(), { flush: 'post' })
watch(() => props.settings, applySettings, { deep: true })
watch([leftSettings, rightSettings], applySettings)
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

        <div class="flex flex-wrap gap-2" role="group" :aria-label="t('layout.readerModeGroup')">
          <button type="button" class="rounded-md border border-line px-3 py-2 text-sm text-ink hover:bg-accent-soft" :aria-pressed="screenMode === 'single'" @click="screenMode = 'single'">{{ t('layout.readerSingle') }}</button>
          <button type="button" class="rounded-md border border-line px-3 py-2 text-sm text-ink hover:bg-accent-soft" :aria-pressed="screenMode === 'dual'" @click="screenMode = 'dual'">{{ t('layout.readerDual') }}</button>
          <button type="button" class="rounded-md border border-line px-3 py-2 text-sm text-ink hover:bg-accent-soft" :aria-pressed="screenMode === 'compare'" @click="screenMode = 'compare'">{{ t('layout.readerCompare') }}</button>
        </div>
      </div>

      <p v-if="loadingList || loadingBook" class="text-sm text-ink-soft" role="status">{{ t('layout.readerLoading') }}</p>
      <p v-if="error" class="rounded-md border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800" role="alert">{{ error }}</p>
      <p v-if="!loadingList && !epubOutputs.length && !error" class="rounded-md border border-dashed border-line px-4 py-8 text-center text-sm text-ink-soft">
        {{ t('layout.readerNoBooks') }}
      </p>
      <p v-if="screenMode === 'compare' && epubOutputs.length" class="text-sm text-ink-soft">{{ t('layout.readerCompareHint') }}</p>

      <div v-if="epubOutputs.length && screenMode !== 'compare'" class="flex items-center justify-center gap-3">
        <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-2 text-sm text-ink disabled:opacity-50" :disabled="loadingBook || !activeRenditions.length" :aria-label="t('layout.readerPrevious')" @click="turnSharedPage('previous')">
          <ChevronLeft class="size-4" />{{ t('layout.readerPrevious') }}
        </button>
        <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-2 text-sm text-ink disabled:opacity-50" :disabled="loadingBook || !activeRenditions.length" :aria-label="t('layout.readerNext')" @click="turnSharedPage('next')">
          {{ t('layout.readerNext') }}<ChevronRight class="size-4" />
        </button>
      </div>

      <div v-if="epubOutputs.length" class="grid min-w-0 gap-4 md:grid-cols-2">
        <section v-if="screenMode === 'single'" class="min-w-0 space-y-2 md:col-span-2">
          <div ref="leftContainer" class="mx-auto aspect-[79/105] w-full max-w-[36rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
        </section>

        <template v-else-if="screenMode === 'dual'">
          <section class="min-w-0 space-y-2">
            <h4 class="text-center text-sm font-medium text-ink">{{ t('layout.sourceText') }}</h4>
            <div ref="leftContainer" class="mx-auto aspect-[79/105] w-full max-w-[32rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
          </section>
          <section class="min-w-0 space-y-2">
            <h4 class="text-center text-sm font-medium text-ink">{{ t('layout.translationText') }}</h4>
            <div ref="rightContainer" class="mx-auto aspect-[79/105] w-full max-w-[32rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
          </section>
        </template>

        <template v-else>
          <section class="min-w-0 space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h4 class="text-sm font-medium text-ink">{{ t('layout.readerScreenLabel', { screen: 1 }) }}</h4>
              <select v-model="leftPresetId" :aria-label="t('layout.readerScreenPreset', { screen: 1 })" class="min-w-0 max-w-full flex-1 rounded-md border border-line bg-panel px-2 py-1.5 text-xs text-ink sm:max-w-[16rem]">
                <option v-for="option in screenPresetOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
              </select>
            </div>
            <div ref="leftContainer" class="mx-auto aspect-[79/105] w-full max-w-[32rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
            <div class="flex items-center justify-center gap-2">
              <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-1.5 text-sm text-ink hover:bg-accent-soft disabled:opacity-50" :disabled="loadingBook" :aria-label="t('layout.readerScreenPrevious', { screen: 1 })" @click="turnScreenPage(0, 'previous')">
                <ChevronLeft class="size-4" />{{ t('layout.readerPrevious') }}
              </button>
              <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-1.5 text-sm text-ink hover:bg-accent-soft disabled:opacity-50" :disabled="loadingBook" :aria-label="t('layout.readerScreenNext', { screen: 1 })" @click="turnScreenPage(0, 'next')">
                {{ t('layout.readerNext') }}<ChevronRight class="size-4" />
              </button>
            </div>
          </section>
          <section class="min-w-0 space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h4 class="text-sm font-medium text-ink">{{ t('layout.readerScreenLabel', { screen: 2 }) }}</h4>
              <select v-model="rightPresetId" :aria-label="t('layout.readerScreenPreset', { screen: 2 })" class="min-w-0 max-w-full flex-1 rounded-md border border-line bg-panel px-2 py-1.5 text-xs text-ink sm:max-w-[16rem]">
                <option v-for="option in screenPresetOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
              </select>
            </div>
            <div ref="rightContainer" class="mx-auto aspect-[79/105] w-full max-w-[32rem] overflow-hidden rounded-lg border border-line bg-white shadow-inner" />
            <div class="flex items-center justify-center gap-2">
              <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-1.5 text-sm text-ink hover:bg-accent-soft disabled:opacity-50" :disabled="loadingBook" :aria-label="t('layout.readerScreenPrevious', { screen: 2 })" @click="turnScreenPage(1, 'previous')">
                <ChevronLeft class="size-4" />{{ t('layout.readerPrevious') }}
              </button>
              <button type="button" class="inline-flex items-center gap-1 rounded-md border border-line px-3 py-1.5 text-sm text-ink hover:bg-accent-soft disabled:opacity-50" :disabled="loadingBook" :aria-label="t('layout.readerScreenNext', { screen: 2 })" @click="turnScreenPage(1, 'next')">
                {{ t('layout.readerNext') }}<ChevronRight class="size-4" />
              </button>
            </div>
          </section>
        </template>
      </div>
      <p v-if="chapters.length === 0 && selectedName && !loadingBook && !error && epubOutputs.length" class="text-center text-xs text-ink-soft">
        {{ t('layout.readerNoChapters') }}
      </p>
    </div>
  </section>
</template>
