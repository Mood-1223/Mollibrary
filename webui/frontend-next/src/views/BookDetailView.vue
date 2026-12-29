<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  ArrowLeft,
  BookOpen,
  Clock3,
  RotateCcw,
  Save,
  Download,
  ExternalLink,
  FolderOpen,
  Loader2,
  Languages,
  Trash2,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import JapaneseStudy from '../components/JapaneseStudy.vue'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import UiEmptyState from '../components/UiEmptyState.vue'
import TocTree from '../components/TocTree.vue'
import BookCover from '../components/BookCover.vue'
import { api, downloadUrl } from '../api'
import type { OutputRow, VersionRow } from '../api'
import { isConvertibleOutput } from '../lib/bilingual-outputs'
import { useLibraryStore, errorMessage } from '../stores/library'
import { formatSize, formatTimestamp, formatIsoTime } from '../utils/format'

const props = defineProps<{ name: string }>()
const { t } = useI18n()
const router = useRouter()
const lib = useLibraryStore()

const outputs = ref<OutputRow[] | null>(null)
const outputsError = ref<string | null>(null)
const versions = ref<VersionRow[]>([])
const versionError = ref('')
const versionAction = ref<VersionRow | 'save' | null>(null)
const saveProgress = ref(false)
const progressSupported = ref(false)
const progressAvailable = ref(false)
const versionTitle = computed(() => versionAction.value === 'save'
  ? t(saveProgress.value ? 'history.saveProgress' : 'history.save')
  : t(versionAction.value?.status === 'progress' ? 'history.restoreProgress' : 'history.restore'))
const label = ref('')
const versionBusy = ref(false)
const versionProblem = ref('')
const versionNotice = ref('')
const editionRevision = ref(0)
const versionsLoaded = ref(false)
const actionBusy = ref(false)
const localOpen = ref(false)
const outdated = ref(false)
const notice = ref<{ kind: 'ok' | 'fail'; text: string } | null>(null)

const book = computed(() => lib.books.find((b) => b.name === props.name) ?? null)
const metaState = computed(() => lib.metaFor(props.name))
const bookOutputs = computed(() => (outputs.value ?? [])
  .filter((o) => o.book === props.name)
  .sort((a, b) => {
    const rank = (o: OutputRow) => (o.study && !o.preview ? 0 : o.study ? 1 : o.canonical ? 2 : o.temp ? 4 : 3)
    return rank(a) - rank(b) || b.mtime - a.mtime
  }))
const hasStudyOutput = computed(() => bookOutputs.value.some((o) => !!o.study))

async function load(): Promise<void> {
  if (lib.books.length === 0 && !lib.loading && !lib.loadError) {
    void lib.loadBooks()
  }
  void lib.loadMeta(props.name)
  outputsError.value = null
  try {
    outputs.value = await api.outputs()
  } catch (err) {
    outputsError.value = errorMessage(err)
  } finally {
    versionsLoaded.value = false
    versionError.value = ''
    try {
      const v = await api.versions(props.name)
      versions.value = v.versions
    } catch (err) {
      versionError.value = errorMessage(err)
      versions.value = []
    } finally {
      versionsLoaded.value = true
      if (progressSupported.value) void refreshProgress()
    }
  }
}

onMounted(load)
async function refreshProgress() {
  const name = props.name
  try {
    const state = await api.progress(name)
    if (name === props.name) progressAvailable.value = state.active && !state.changed
  } catch {
    if (name === props.name) progressAvailable.value = false
  }
}

onMounted(() => { void api.info().then((value) => {
  localOpen.value = !!value.local_open
  outdated.value = !value.library_tools
  progressSupported.value = !!value.progress_versions
  if (progressSupported.value) void refreshProgress()
}).catch(() => undefined) })
watch(() => props.name, () => {
  versionAction.value = null
  versionNotice.value = ''
  versions.value = []
  progressAvailable.value = false
  void load()
})

function askVersion(target: VersionRow | 'save', progress = false) {
  saveProgress.value = progress
  versionAction.value = target
  label.value = ''
  versionProblem.value = ''
  versionNotice.value = ''
}

async function applyVersion() {
  const action = versionAction.value
  if (!action || versionBusy.value) return
  versionBusy.value = true
  versionProblem.value = ''
  try {
    if (action === 'save') {
      await api.saveVersion(props.name, label.value.trim(), saveProgress.value)
      versionNotice.value = t(saveProgress.value ? 'history.progressSaved' : 'history.saved')
    } else {
      const result = await api.restoreVersion(props.name, action.version_id)
      editionRevision.value++
      versionNotice.value = t(action.status === 'progress' ? 'history.progressRestored' : result.backup ? 'history.backedUp' : 'history.restored')
    }
    versionAction.value = null
    await lib.loadBooks()
    await load()
  } catch (err) {
    versionProblem.value = errorMessage(err)
  } finally {
    versionBusy.value = false
  }
}

function flash(kind: 'ok' | 'fail', text: string): void {
  notice.value = { kind, text }
  window.setTimeout(() => {
    if (notice.value?.text === text) notice.value = null
  }, 4000)
}

const exportable = computed(() => (bookOutputs.value ?? []).filter(isConvertibleOutput))

function canConvertOutput(output: OutputRow): boolean {
  return isConvertibleOutput(output)
}

async function exportOutput(o: OutputRow, fmt: string): Promise<void> {
  actionBusy.value = true
  try {
    const res = await api.exportOutput(o.name, fmt)
    if (res.ok) {
      flash('ok', t('detail.exportOk', { name: res.name }))
      outputs.value = await api.outputs()
    } else {
      flash('fail', t('detail.exportFailed') + (res.error ? `: ${res.error}` : ''))
    }
  } catch (err) {
    flash('fail', `${t('detail.exportFailed')}: ${errorMessage(err)}`)
  } finally {
    actionBusy.value = false
  }
}

async function openFolder(): Promise<void> {
  actionBusy.value = true
  try {
    const outputName = exportable.value[0]?.name || bookOutputs.value[0]?.name
    if (!outputName) return
    const loc = await api.outputLocation(outputName)
    if (!loc.local_open) {
      flash('fail', t('detail.localOpenDisabled'))
    } else {
      await api.revealOutput(outputName)
      flash('ok', t('detail.revealOk'))
    }
  } catch (err) {
    flash('fail', `${t('detail.revealFailed')}: ${errorMessage(err)}`)
  } finally {
    actionBusy.value = false
  }
}

async function openOutputFile(name: string): Promise<void> {
  actionBusy.value = true
  try {
    await api.openOutput(name)
  } catch (err) {
    flash('fail', `${t('detail.revealFailed')}: ${errorMessage(err)}`)
  } finally {
    actionBusy.value = false
  }
}

async function revealOutputFolder(name: string): Promise<void> {
  actionBusy.value = true
  try {
    await api.revealOutput(name)
    flash('ok', t('detail.revealOk'))
  } catch (err) {
    flash('fail', `${t('detail.revealFailed')}: ${errorMessage(err)}`)
  } finally {
    actionBusy.value = false
  }
}

// ---- 删除 ----
const confirmOpen = ref(false)
const deleting = ref(false)
const deleteError = ref<string | null>(null)

async function confirmDelete(): Promise<void> {
  deleting.value = true
  deleteError.value = null
  try {
    await lib.deleteBook(props.name)
    confirmOpen.value = false
    void router.push({ name: 'library' })
  } catch (err) {
    deleteError.value = errorMessage(err)
  } finally {
    deleting.value = false
  }
}

const metaAuthor = computed(() => (metaState.value.status === 'loaded' ? (metaState.value.meta.author ?? '') : ''))
const metaLanguage = computed(() => (metaState.value.status === 'loaded' ? (metaState.value.meta.language ?? '') : ''))
const metaNote = computed(() => (metaState.value.status === 'loaded' ? (metaState.value.meta.note ?? '') : ''))
const metaParagraphs = computed(() =>
  metaState.value.status === 'loaded' ? metaState.value.meta.paragraphs : null,
)
const metaChapters = computed(() => (metaState.value.status === 'loaded' ? metaState.value.meta.chapters : []))
const metaToc = computed(() => (metaState.value.status === 'loaded' ? metaState.value.meta.toc : []))
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-4">
    <Button variant="ghost" size="sm" as-child>
      <RouterLink to="/library" class="flex items-center gap-1.5">
        <ArrowLeft class="size-4" />{{ t('detail.back') }}
      </RouterLink>
    </Button>

    <p v-if="outdated" role="status" class="rounded-lg border border-line bg-panel p-3 text-sm text-ink-soft">{{ t('shelf.restart') }}</p>
    <div v-if="notice" class="rounded-lg border px-4 py-2.5 text-sm"
      :class="notice.kind === 'ok' ? 'border-pine/40 bg-accent-soft text-pine' : 'border-danger/40 bg-danger/10 text-danger'"
      role="status">
      {{ notice.text }}
    </div>

    <div class="grid min-w-0 grid-cols-1 gap-4 lg:grid-cols-[240px_minmax(0,1fr)]">
      <!-- 封面与源书 -->
      <div class="min-w-0 space-y-3">
        <div class="mx-auto max-w-40 lg:max-w-none">
        <BookCover
          :name="props.name"
          :title="lib.displayTitle({ name: props.name })"
          :author="metaAuthor"
          :format="book?.type"
          :has-cover="book?.has_cover"
        />
        </div>
        <Card v-if="book">
          <CardContent class="space-y-2 text-sm">
            <p class="truncate text-xs text-ink-soft" :title="book.name">{{ book.name }}</p>
            <p v-if="book.folder" class="flex items-center gap-1 truncate text-xs text-pine" :title="book.folder">
              <FolderOpen class="size-3 shrink-0" aria-hidden="true" />
              <span class="truncate">{{ t('detail.folder') }}: {{ book.folder }}</span>
            </p>
            <p class="text-ink-soft">{{ formatSize(book.size) }} · {{ formatTimestamp(book.mtime) }}</p>
            <div class="flex flex-wrap gap-1.5">
              <Badge v-if="book.has_bilingual">{{ t('library.badgeBilingual') }}</Badge>
              <Badge v-if="book.has_preview" variant="outline">{{ t('library.badgePreview') }}</Badge>
              <Badge v-if="book.bin_corrupted" variant="destructive">{{ t('library.checkpointCorrupted') }}</Badge>
              <Badge v-else-if="book.bin_done !== null && book.bin_done > 0" variant="secondary">{{ t('library.badgeCheckpoint') }}</Badge>
            </div>
            <div class="flex flex-wrap gap-2 pt-1">
              <Button variant="default" size="sm" as-child>
                <RouterLink :to="{ name: 'translation', query: { book: book.name } }" class="flex items-center gap-1.5">
                  <Languages class="size-3.5" />{{ t(progressAvailable ? 'resumePlan.resume' : 'detail.translate') }}
                </RouterLink>
              </Button>
              <Button variant="outline" size="sm" as-child>
                <a :href="downloadUrl('/api/download', { name: book.name })" class="flex items-center gap-1.5">
                  <Download class="size-3.5" />{{ t('common.download') }}
                </a>
              </Button>
              <Button v-if="!outdated" variant="ghost" size="sm" :aria-label="`${t('shelf.move')} ${lib.displayTitle(book)}`" @click="confirmOpen = true">
                <Trash2 class="size-3.5 text-danger" />{{ t('shelf.move') }}
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>

      <div class="min-w-0 space-y-4">
        <!-- 元数据 -->
        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base">
              <BookOpen class="size-4 text-pine" aria-hidden="true" />{{ t('detail.metaTitle') }}
            </CardTitle>
          </CardHeader>
          <CardContent class="space-y-2 text-sm">
            <template v-if="metaState.status === 'loaded'">
              <p class="text-lg font-semibold text-ink">{{ metaState.meta.title || lib.displayTitle({ name: props.name }) }}</p>
              <p class="text-ink-soft">
                {{ t('detail.author') }}: {{ metaAuthor || t('detail.unknown') }}
                · {{ t('detail.language') }}: {{ book?.is_japanese ? 'ja' : (metaLanguage || t('detail.unknown')) }}
              </p>
              <p v-if="metaParagraphs !== null" class="text-xs text-ink-soft">
                {{ t('library.chapters', { n: metaState.meta.reading_chapters ?? metaChapters.length }) }} · {{ t('library.paragraphs', { n: metaParagraphs }) }}
              </p>
              <p v-if="metaNote && book?.type === 'epub'" class="text-xs text-warn">{{ metaNote }}</p>
            </template>
            <p v-else-if="metaState.status === 'failed'" class="text-ink-soft">
              {{ t('detail.metaMissing') }}
              <Button variant="ghost" size="xs" @click="void lib.loadMeta(props.name)">{{ t('common.retry') }}</Button>
            </p>
            <p v-else class="flex items-center gap-2 text-ink-soft">
              <Loader2 class="size-4 animate-spin" aria-hidden="true" />{{ t('common.loading') }}
            </p>
          </CardContent>
        </Card>

        <JapaneseStudy v-if="!outdated && book && ['epub', 'txt'].includes(book.type)" :key="name + editionRevision" :book="book" :chapters="metaChapters" @saved="void load()" />

        <!-- 目录 -->
        <Card v-if="book?.type === 'epub'">
          <CardHeader>
            <CardTitle class="text-base">{{ t('detail.tocTitle') }}</CardTitle>
          </CardHeader>
          <CardContent>
            <TocTree v-if="metaToc.length > 0" :entries="metaToc" class="max-h-80 overflow-y-auto pr-1" />
            <p v-else class="text-sm text-ink-soft">{{ t('detail.tocEmpty') }}</p>
          </CardContent>
        </Card>
      </div>
    </div>

    <!-- 成品 -->
    <Card>
      <CardHeader class="flex flex-row items-center justify-between gap-3">
        <CardTitle class="text-base">{{ t('detail.outputsTitle') }}</CardTitle>
        <Button v-if="localOpen && bookOutputs.length" variant="outline" size="sm" :disabled="actionBusy" @click="void openFolder()">
          <FolderOpen class="size-3.5" />{{ t('common.openFolder') }}
        </Button>
      </CardHeader>
      <CardContent class="space-y-3">
        <div v-if="outputsError" class="flex items-center gap-3">
          <p class="text-sm text-danger">{{ outputsError }}</p>
          <Button variant="outline" size="sm" @click="void load()">{{ t('common.retry') }}</Button>
        </div>
        <UiEmptyState v-else-if="bookOutputs.length === 0" :icon="BookOpen" :title="t('detail.outputsEmpty')" />
        <template v-else>
          <p v-if="hasStudyOutput" class="rounded-md border border-pine/25 bg-accent-soft/45 px-3 py-2 text-xs leading-relaxed text-ink">
            {{ t('studio.studyOutputHint') }}
          </p>
          <div
            v-for="o in bookOutputs"
            :key="o.name"
            class="space-y-2 rounded-lg border px-3.5 py-2.5"
            :class="o.study && !o.preview ? 'border-pine/35 bg-accent-soft/30' : 'border-line bg-panel-soft/50'"
          >
            <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
              <p class="min-w-0 flex-1 truncate text-sm font-medium text-ink" :title="o.name">{{ o.name }}</p>
              <div class="flex shrink-0 flex-wrap items-center gap-1.5">
                <Badge v-if="o.canonical" :variant="hasStudyOutput ? 'outline' : 'default'">
                  {{ t(hasStudyOutput ? 'detail.badgeCanonicalPlain' : 'detail.badgeCanonical') }}
                </Badge>
                <Badge v-if="o.temp" variant="secondary">{{ t('detail.badgeTemp') }}</Badge>
                <Badge v-if="o.preview" variant="outline">{{ t('detail.badgePreview') }}</Badge>
                <Badge v-if="o.study" :variant="o.preview ? 'secondary' : 'default'">{{ t(o.study === 'ja-short' ? 'detail.badgeStudyShort' : 'detail.badgeStudyReading') }}</Badge>
                <Badge v-if="o.layout" variant="secondary">{{ t('detail.badgeLayout') }}</Badge>
                <Badge v-if="o.locale" variant="outline">{{ t('detail.badgeLocale', { locale: o.locale }) }}</Badge>
                <span class="whitespace-nowrap text-xs text-ink-soft">{{ formatSize(o.size) }} · {{ formatTimestamp(o.mtime) }}</span>
              </div>
            </div>
            <div class="flex flex-wrap items-center gap-1.5 border-t border-line/50 pt-2">
              <a
                :href="downloadUrl('/api/download', { name: o.name })"
                class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-pine hover:bg-accent-soft"
              >
                <Download class="size-3.5" />{{ t('common.download') }} {{ o.format.toUpperCase() }}
              </a>
              <Button
                v-if="localOpen"
                variant="ghost"
                size="xs"
                :disabled="actionBusy"
                :title="t('common.openFile')"
                @click="void openOutputFile(o.name)"
              >
                <ExternalLink class="size-3" />{{ t('common.openFile') }}
              </Button>
              <Button
                v-if="localOpen"
                variant="ghost"
                size="xs"
                :disabled="actionBusy"
                :title="t('common.revealFolder')"
                @click="void revealOutputFolder(o.name)"
              >
                <FolderOpen class="size-3" />{{ t('common.revealFolder') }}
              </Button>
              <span v-if="canConvertOutput(o)" class="mx-1 hidden h-3.5 w-px bg-line sm:inline-block" aria-hidden="true" />
              <Button
                v-for="fmt in canConvertOutput(o) ? ['azw3', 'pdf', 'mobi', 'txt'].filter((f) => f !== o.format) : []"
                :key="fmt"
                :variant="fmt === 'azw3' ? 'outline' : 'ghost'"
                size="xs"
                :disabled="actionBusy"
                :title="t('detail.exportAs', { fmt })"
                @click="void exportOutput(o, fmt)"
              >
                <ExternalLink class="size-3" />{{ t('studio.convertAction', { fmt: fmt.toUpperCase() }) }}
              </Button>
            </div>
          </div>
        </template>
      </CardContent>
    </Card>

    <!-- 历史版本 -->
    <Card id="versions">
      <CardHeader class="flex flex-wrap items-center justify-between gap-2">
        <CardTitle class="flex items-center gap-2 text-base">
          <Clock3 class="size-4 text-pine" aria-hidden="true" />{{ t('detail.versionsTitle') }}
        </CardTitle>
        <Button size="sm" variant="outline" v-if="progressAvailable" :disabled="versionBusy" @click="askVersion('save', true)">
          <Save />{{ t('history.saveProgress') }}
        </Button>
        <Button size="sm" variant="outline" v-if="!outdated && book?.has_bilingual" :disabled="versionBusy" @click="askVersion('save')">
          <Save />{{ t('history.save') }}
        </Button>
      </CardHeader>
      <CardContent class="space-y-2">
        <p v-if="!outdated" class="text-xs text-ink-soft">{{ t('history.hint') }}</p>
        <p v-if="versionNotice" role="status" class="rounded-md bg-accent-soft px-3 py-2 text-sm text-pine">{{ versionNotice }}</p>
        <p v-if="versionError" role="alert" class="text-sm text-danger">
          {{ versionError }} <Button size="sm" variant="ghost" @click="load">{{ t('common.retry') }}</Button>
        </p>
        <p v-else-if="versionsLoaded && versions.length === 0" class="text-sm text-ink-soft">{{ t('detail.versionsEmpty') }}</p>
        <p v-else-if="!versionsLoaded" class="text-sm text-ink-soft">{{ t('common.loading') }}</p>
        <div v-for="v in versions" :key="v.version_id" class="flex flex-wrap items-center gap-2 rounded-md border border-line px-3 py-2">
          <div class="min-w-0 basis-full sm:flex-1">
            <p class="truncate text-sm font-medium text-ink" :title="v.file_name">{{ v.label || (v.status === 'progress' ? v.count ? t('resumePlan.count', { n: v.count }) : t('history.archive') : v.file_name) }}</p>
            <p class="text-xs text-ink-soft">
              {{ formatIsoTime(v.created_at) }} · {{ formatSize(v.size) }}
              <template v-if="v.status === 'progress' && v.count">
                <span v-if="v.label"> · {{ t('resumePlan.count', { n: v.count }) }}</span>
                <span v-if="v.max_segment_chars != null && v.format === 'epub'"> · {{ v.single_sentence ? t('studio.segmentSentence') : v.max_segment_chars ? t('resumePlan.chars', { n: v.max_segment_chars }) : t('studio.segmentOff') }}</span>
              </template>
              <template v-if="v.run_id"> · {{ v.run_id }}</template>
            </p>
          </div>
          <Badge v-if="v.status" variant="secondary">{{ ['manual', 'completed', 'before_restore', 'progress'].includes(v.status) ? t('history.' + v.status) : v.status }}</Badge>
          <Button v-if="!outdated && (v.status !== 'progress' || v.count)" variant="outline" size="xs" :disabled="versionBusy" @click="askVersion(v)">
            <RotateCcw />{{ t(v.status === 'progress' ? 'history.restoreProgress' : 'history.restore') }}
          </Button>
          <a
            :href="`/api/versions/${encodeURIComponent(v.version_id)}/download`"
            class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-pine hover:bg-accent-soft"
          >
            <Download class="size-3.5" />{{ t(v.status === 'progress' ? 'history.downloadZip' : 'detail.downloadVersion') }}
          </a>
        </div>
      </CardContent>
    </Card>

    <Dialog :open="!!versionAction" @update:open="open => { if (!open && !versionBusy) versionAction = null }">
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{{ versionTitle }}</DialogTitle>
          <DialogDescription class="break-all">
            {{ versionAction === 'save' ? t(saveProgress ? 'history.saveProgressHint' : 'history.hint') : versionAction?.status === 'progress' ? t('history.confirmProgress', { n: versionAction.count }) : t('history.confirm', { name: versionAction?.label || versionAction?.file_name }) }}
          </DialogDescription>
        </DialogHeader>
        <Input v-if="versionAction === 'save'" v-model="label" :maxlength="80" :placeholder="t('history.label')" :aria-label="t('history.label')" @keydown.enter="applyVersion" />
        <p v-if="versionProblem" role="alert" class="text-sm text-danger">{{ versionProblem }}</p>
        <DialogFooter>
          <Button variant="outline" :disabled="versionBusy" @click="versionAction = null">{{ t('common.cancel') }}</Button>
          <Button :disabled="versionBusy" @click="applyVersion">
            <Loader2 v-if="versionBusy" class="animate-spin" />{{ versionTitle }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <!-- 删除确认 -->
    <Dialog :open="confirmOpen" @update:open="(v: boolean) => { if (!v) confirmOpen = false }">
      <DialogContent class="max-w-md">
        <DialogHeader>
          <DialogTitle>{{ t('library.deleteTitle') }}</DialogTitle>
          <DialogDescription>{{ t('library.deleteBody', { name: lib.displayTitle({ name: props.name }) }) }}</DialogDescription>
        </DialogHeader>
        <p v-if="deleteError" class="text-sm text-danger">{{ deleteError }}</p>
        <DialogFooter class="gap-2">
          <Button variant="outline" :disabled="deleting" @click="confirmOpen = false">{{ t('common.cancel') }}</Button>
          <Button variant="destructive" :disabled="deleting" @click="void confirmDelete()">{{ t('shelf.move') }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
