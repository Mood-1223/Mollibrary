<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { BookOpen, Download, ExternalLink, FolderOpen, RotateCcw, Save, Trash2 } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { api, downloadUrl, type OutputRow } from '../api'
import { isLayoutSourceOutput } from '../lib/bilingual-outputs'
import EpubReaderPanel from '../components/EpubReaderPanel.vue'
import {
  cloneLayoutSettings,
  createLayoutPreset,
  loadLayoutPresets,
  ORIGINAL_DEFAULT_ID,
  saveLayoutPresets,
  type LayoutPreset,
  type LayoutSettings,
} from '../lib/layout-presets'
import { cssFontStack, ensureAppFontFace, formatFontBytes, NOTO_FONT_ASSETS } from '../lib/noto-fonts'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
// `?source=` 只在首次加载生效；导出产生的排版版仍以导出结果为准。
let sourceQueryApplied = false
const presets = ref<LayoutPreset[]>(loadLayoutPresets())
const selectedId = ref(ORIGINAL_DEFAULT_ID)
const draft = reactive<LayoutSettings>(cloneLayoutSettings(presets.value[0]!.settings))
const presetName = ref('')
const notice = ref('')
const sourceOutputs = ref<OutputRow[]>([])
const selectedSourceName = ref('')
const exportingLayout = ref(false)
const readerKey = ref(0)
const localOpen = ref(false)
const lastExportedName = ref('')

const layoutSources = computed(() => sourceOutputs.value.filter(isLayoutSourceOutput))

// `?source=` 指向合法成品时，把它同时作为阅读器首次打开的文件。
const readerInitialName = computed(() => {
  const requested = typeof route.query.source === 'string' ? route.query.source : ''
  return layoutSources.value.some((output) => output.name === requested) ? requested : undefined
})

const selectedPreset = computed(() => presets.value.find((preset) => preset.id === selectedId.value)
  ?? presets.value[0]!)
const sides = ['source', 'translation'] as const
const previewPairs = [
  { source: 'The room was quiet. Rain tapped against the window.', translation: '房间里很安静。雨点敲打着窗户。' },
  { source: 'Mara set down her book and listened.', translation: '玛拉放下书，静静地听着。' },
  { source: 'Somewhere in the house, the old clock kept time.', translation: '屋子某处，那只老钟仍在滴答作响。' },
]
const previewBlocks = computed(() => {
  if (draft.readingOrder === 'source-only') return previewPairs.map((pair) => ({ side: 'source' as const, text: pair.source }))
  if (draft.readingOrder === 'translation-only') return previewPairs.map((pair) => ({ side: 'translation' as const, text: pair.translation }))
  return previewPairs.flatMap((pair) => draft.readingOrder === 'source-first'
    ? [{ side: 'source' as const, text: pair.source }, { side: 'translation' as const, text: pair.translation }]
    : [{ side: 'translation' as const, text: pair.translation }, { side: 'source' as const, text: pair.source }])
})
const embeddedFontCandidates = computed(() => {
  const values = new Set([draft.source.fontFamily, draft.translation.fontFamily])
  return NOTO_FONT_ASSETS.filter((asset) => values.has(asset.value))
})

function choosePreset(): void {
  Object.assign(draft, cloneLayoutSettings(selectedPreset.value.settings))
}

watch(selectedId, choosePreset)

async function loadLayoutSources(): Promise<void> {
  try {
    sourceOutputs.value = await api.outputs()
    const requested = !sourceQueryApplied && typeof route.query.source === 'string'
      ? route.query.source
      : ''
    sourceQueryApplied = true
    if (requested && layoutSources.value.some((output) => output.name === requested)) {
      selectedSourceName.value = requested
    } else if (!layoutSources.value.some((output) => output.name === selectedSourceName.value)) {
      selectedSourceName.value = layoutSources.value[0]?.name ?? ''
    }
  } catch {
    sourceOutputs.value = []
    selectedSourceName.value = ''
  }
}

onMounted(() => {
  ensureAppFontFace()
  void loadLayoutSources()
  void api.info().then((res) => { localOpen.value = Boolean(res.local_open) }).catch(() => undefined)
})

async function openExportedFile(): Promise<void> {
  if (!lastExportedName.value) return
  try {
    await api.openOutput(lastExportedName.value)
  } catch (error) {
    notice.value = `${t('layout.exportFailed')}: ${error instanceof Error ? error.message : String(error)}`
  }
}

async function revealExportedFolder(): Promise<void> {
  if (!lastExportedName.value) return
  try {
    await api.revealOutput(lastExportedName.value)
  } catch (error) {
    notice.value = `${t('layout.exportFailed')}: ${error instanceof Error ? error.message : String(error)}`
  }
}

function sourceLabel(output: OutputRow): string {
  const kind = output.layout
    ? t('layout.readerLayout')
    : output.study
      ? t(output.study === 'ja-short' ? 'studio.badgeStudyShort' : 'studio.badgeStudyReading')
      : output.preview
        ? t('layout.readerTrial')
        : output.locale
          ? t('layout.readerLocale', { locale: output.locale })
          : t('layout.readerFinal')
  return `${output.book} · ${kind}`
}

async function exportLayout(): Promise<void> {
  if (!selectedSourceName.value || exportingLayout.value) return
  exportingLayout.value = true
  try {
    const result = await api.exportLayout(selectedSourceName.value, cloneLayoutSettings(draft))
    if (!result.ok || !result.name) {
      notice.value = `${t('layout.exportFailed')}${result.error ? `: ${result.error}` : ''}`
      return
    }
    const base = result.epubcheck?.checked && result.epubcheck.ok
      ? t('layout.exportSuccessEpubcheck', { name: result.name, version: result.epubcheck.version ?? '' })
      : t('layout.exportSuccessInternalOnly', { name: result.name })
    const fonts = result.embedded_fonts?.length
      ? ' ' + t('layout.exportFontsEmbedded', {
          names: result.embedded_fonts.map((font) => font.family).join(', '),
          size: formatFontBytes(result.embedded_fonts_size ?? 0),
        })
      : ''
    notice.value = base + fonts
    selectedSourceName.value = result.name
    lastExportedName.value = result.name
    // 清掉入口查询参数，避免 remount 的阅读器被旧 ?source= 拉回原文件。
    if (route.query.source) void router.replace({ query: {} })
    await loadLayoutSources()
    selectedSourceName.value = result.name
    readerKey.value += 1
  } catch (error) {
    notice.value = `${t('layout.exportFailed')}: ${error instanceof Error ? error.message : String(error)}`
  } finally {
    exportingLayout.value = false
  }
}

function fontFamily(side: 'source' | 'translation'): string {
  return cssFontStack(draft[side].fontFamily)
}

function textStyle(side: 'source' | 'translation'): Record<string, string | number> {
  const value = draft[side]
  return {
    fontFamily: fontFamily(side),
    fontSize: `${value.fontSize}px`,
    fontWeight: value.fontWeight,
    color: `rgb(${value.inkGray}, ${value.inkGray}, ${value.inkGray})`,
    lineHeight: value.lineHeight,
    textAlign: value.alignment,
    textIndent: value.indent ? '1.4em' : '0',
    marginBottom: `${value.paragraphGap}px`,
  }
}

function saveSelected(): void {
  if (selectedPreset.value.immutable) return
  presets.value = presets.value.map((preset) => preset.id === selectedPreset.value.id
    ? { ...preset, settings: cloneLayoutSettings(draft) }
    : preset)
  saveLayoutPresets(presets.value)
  notice.value = t('layout.saved')
}

function saveAsNew(): void {
  const name = presetName.value.trim()
  if (!name) {
    notice.value = t('layout.nameRequired')
    return
  }
  const preset = createLayoutPreset(name, draft)
  presets.value = [...presets.value, preset]
  saveLayoutPresets(presets.value)
  selectedId.value = preset.id
  presetName.value = ''
  notice.value = t('layout.saved')
}

function deleteSelected(): void {
  if (selectedPreset.value.immutable) return
  presets.value = presets.value.filter((preset) => preset.id !== selectedPreset.value.id)
  saveLayoutPresets(presets.value)
  selectedId.value = ORIGINAL_DEFAULT_ID
  notice.value = t('layout.deleted')
}

function resetDraft(): void {
  choosePreset()
  notice.value = ''
}
</script>

<template>
  <div class="mx-auto max-w-7xl space-y-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="font-display text-xl font-semibold text-ink">{{ t('layout.title') }}</h2>
        <p class="text-sm text-ink-soft">{{ t('layout.subtitle') }}</p>
      </div>
      <Badge variant="secondary">{{ t('layout.levelOne') }}</Badge>
    </header>

    <p v-if="notice" class="rounded-lg border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-ink" role="status">{{ notice }}</p>

    <div class="grid min-w-0 gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(320px,0.8fr)]">
      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="text-base">{{ t('layout.presets') }}</CardTitle>
            <CardDescription>{{ t('layout.presetHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-3">
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('layout.choosePreset') }}</span>
              <select v-model="selectedId" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                <option v-for="preset in presets" :key="preset.id" :value="preset.id">
                  {{ preset.immutable ? t('layout.originalDefault') : preset.name }}
                </option>
              </select>
            </label>
            <div class="flex flex-wrap gap-2">
              <Button type="button" variant="outline" :disabled="selectedPreset.immutable" @click="saveSelected"><Save class="size-4" />{{ t('layout.saveChanges') }}</Button>
              <Button type="button" variant="ghost" :disabled="selectedPreset.immutable" @click="deleteSelected"><Trash2 class="size-4" />{{ t('layout.deletePreset') }}</Button>
              <Button type="button" variant="ghost" @click="resetDraft"><RotateCcw class="size-4" />{{ t('layout.reset') }}</Button>
            </div>
            <div class="flex flex-wrap gap-2">
              <input v-model="presetName" type="text" maxlength="60" class="min-w-0 flex-1 rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="t('layout.presetName')" />
              <Button type="button" variant="outline" @click="saveAsNew"><Save class="size-4" />{{ t('layout.saveAs') }}</Button>
            </div>
          </CardContent>
        </Card>

        <div class="grid gap-4 md:grid-cols-2">
          <Card v-for="side in sides" :key="side">
            <CardHeader>
              <CardTitle class="text-base">{{ side === 'source' ? t('layout.sourceText') : t('layout.translationText') }}</CardTitle>
            </CardHeader>
            <CardContent class="space-y-3">
              <label class="block space-y-1 text-sm text-ink">
                <span>{{ t('layout.font') }}</span>
                <select v-model="draft[side].fontFamily" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                  <option value="original">{{ t('layout.fontOriginal') }}</option>
                  <option value="serif">{{ t('layout.fontSerif') }}</option>
                  <option value="sans">{{ t('layout.fontSans') }}</option>
                  <option value="noto-sans-sc">{{ t('layout.fontNotoSans') }}</option>
                  <option value="noto-serif-sc">{{ t('layout.fontNotoSerif') }}</option>
                </select>
              </label>
              <label class="block space-y-1 text-sm text-ink">
                <span>{{ t('layout.fontSize') }} · {{ draft[side].fontSize }} px</span>
                <input v-model.number="draft[side].fontSize" type="range" min="12" max="28" class="w-full accent-pine" />
              </label>
              <label class="block space-y-1 text-sm text-ink">
                <span>{{ t('layout.weight') }}</span>
                <select v-model="draft[side].fontWeight" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                  <option value="normal">{{ t('layout.weightRegular') }}</option>
                  <option value="bold">{{ t('layout.weightBold') }}</option>
                </select>
              </label>
              <label class="block space-y-1 text-sm text-ink">
                <span>{{ t('layout.gray') }} · {{ draft[side].inkGray }}</span>
                <input v-model.number="draft[side].inkGray" type="range" min="0" max="180" class="w-full accent-pine" />
              </label>
              <label class="block space-y-1 text-sm text-ink">
                <span>{{ t('layout.lineHeight') }} · {{ draft[side].lineHeight.toFixed(1) }}</span>
                <input v-model.number="draft[side].lineHeight" type="range" min="1.2" max="2.2" step="0.1" class="w-full accent-pine" />
              </label>
              <label class="block space-y-1 text-sm text-ink">
                <span>{{ t('layout.paragraphGap') }} · {{ draft[side].paragraphGap }} px</span>
                <input v-model.number="draft[side].paragraphGap" type="range" min="0" max="32" class="w-full accent-pine" />
              </label>
              <div class="flex flex-wrap items-center justify-between gap-2 text-sm text-ink">
                <label class="inline-flex items-center gap-2">
                  <span>{{ t('layout.alignment') }}</span>
                  <select v-model="draft[side].alignment" class="rounded-md border border-line bg-panel px-2 py-1">
                    <option value="left">{{ t('layout.alignLeft') }}</option>
                    <option value="justify">{{ t('layout.alignJustify') }}</option>
                  </select>
                </label>
                <label class="inline-flex items-center gap-2"><input v-model="draft[side].indent" type="checkbox" class="accent-pine" />{{ t('layout.indent') }}</label>
              </div>
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardHeader><CardTitle class="text-base">{{ t('layout.page') }}</CardTitle></CardHeader>
          <CardContent class="space-y-3">
            <label class="block space-y-1 text-sm text-ink">
              <span>{{ t('layout.margin') }} · {{ draft.pageMargin }} px</span>
              <input v-model.number="draft.pageMargin" type="range" min="16" max="80" class="w-full accent-pine" />
            </label>
            <label class="block space-y-1 text-sm text-ink">
              <span>{{ t('layout.readingOrder') }}</span>
              <select v-model="draft.readingOrder" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                <option value="source-first">{{ t('layout.sourceFirst') }}</option>
                <option value="translation-first">{{ t('layout.translationFirst') }}</option>
                <option value="translation-only">{{ t('layout.translationOnly') }}</option>
                <option value="source-only">{{ t('layout.sourceOnly') }}</option>
              </select>
            </label>
          </CardContent>
        </Card>
      </div>

      <Card class="h-fit xl:sticky xl:top-4">
        <CardHeader>
          <CardTitle class="flex items-center gap-2 text-base"><BookOpen class="size-4 text-pine" />{{ t('layout.preview') }}</CardTitle>
          <CardDescription>{{ t('layout.previewHint') }}</CardDescription>
        </CardHeader>
        <CardContent class="flex flex-col items-center gap-3">
          <Badge variant="secondary">{{ t('layout.exampleText') }}</Badge>
          <article class="w-full max-w-[27rem] overflow-auto rounded-xl border border-line bg-white text-left shadow-inner" style="aspect-ratio: 79 / 105; color-scheme: light" :style="{ padding: `${draft.pageMargin}px` }">
            <h3 class="mb-5 text-center text-base font-semibold" style="color: rgb(52, 52, 52)">{{ t('layout.previewChapter') }}</h3>
            <p v-for="(block, index) in previewBlocks" :key="`${block.side}-${index}`" :style="textStyle(block.side)">{{ block.text }}</p>
          </article>
          <p class="max-w-[27rem] text-center text-xs text-ink-soft">{{ t('layout.deviceRatio') }}</p>
        </CardContent>
      </Card>
    </div>

    <Card>
      <CardHeader>
        <CardTitle class="text-base">{{ t('layout.exportTitle') }}</CardTitle>
        <CardDescription>{{ t('layout.exportHint') }}</CardDescription>
      </CardHeader>
      <CardContent class="flex flex-wrap items-end gap-3">
        <p v-if="layoutSources.length === 0" class="w-full text-sm text-ink-soft">
          {{ t('layout.noLayoutSources') }}
        </p>
        <label class="grid min-w-64 flex-1 gap-1.5 text-sm">
          <span>{{ t('layout.chooseLayoutSource') }}</span>
          <select v-model="selectedSourceName" class="w-full rounded-md border border-line bg-panel px-3 py-2">
            <option value="" disabled>{{ t('layout.readerChooseBook') }}</option>
            <option v-for="output in layoutSources" :key="output.name" :value="output.name">
              {{ sourceLabel(output) }} · {{ output.name }}
            </option>
          </select>
        </label>
        <div class="flex min-w-64 flex-1 flex-col gap-1.5">
          <label class="inline-flex items-center gap-2 text-sm text-ink">
            <input v-model="draft.embedFonts" type="checkbox" class="accent-pine" />{{ t('layout.embedFonts') }}
          </label>
          <p class="text-xs text-ink-soft">{{ t('layout.embedFontsHint') }}</p>
          <ul v-if="draft.embedFonts && embeddedFontCandidates.length" class="space-y-0.5 text-xs text-ink-soft">
            <li v-for="asset in embeddedFontCandidates" :key="asset.value">
              {{ asset.family }} · {{ formatFontBytes(asset.bytes) }}
            </li>
          </ul>
        </div>
        <Button type="button" :disabled="!selectedSourceName || exportingLayout" @click="void exportLayout()">
          {{ exportingLayout ? t('layout.exportingLayout') : t('layout.exportLayout') }}
        </Button>
        <div v-if="lastExportedName" class="flex w-full flex-wrap items-center justify-between gap-2 rounded-lg border border-pine/30 bg-accent-soft/50 px-3 py-2 text-xs">
          <span class="truncate font-medium text-ink" :title="lastExportedName">{{ lastExportedName }}</span>
          <div class="flex flex-wrap items-center gap-1.5">
            <Button variant="outline" size="xs" as-child>
              <a :href="downloadUrl('/api/download', { name: lastExportedName })">
                <Download class="size-3.5" />{{ t('common.download') }}
              </a>
            </Button>
            <Button v-if="localOpen" variant="outline" size="xs" @click="void openExportedFile()">
              <ExternalLink class="size-3.5" />{{ t('common.openFile') }}
            </Button>
            <Button v-if="localOpen" variant="outline" size="xs" @click="void revealExportedFolder()">
              <FolderOpen class="size-3.5" />{{ t('common.revealFolder') }}
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>

    <EpubReaderPanel :key="readerKey" :settings="draft" :presets="presets" :initial-name="readerInitialName" />
  </div>
</template>
