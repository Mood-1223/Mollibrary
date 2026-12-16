<script setup lang="ts">
import { computed, onMounted, reactive, ref, useTemplateRef } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BookOpen,
  FileText,
  FolderOpen,
  Grid2x2,
  List as ListIcon,
  Loader2,
  RefreshCw,
  Search,
  Trash2,
  Upload,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import UiEmptyState from '../components/UiEmptyState.vue'
import BookCover from '../components/BookCover.vue'
import { useLibraryStore, errorMessage } from '../stores/library'
import { api, documentApi, type BookRow } from '../api'
import { formatSize, formatTimestamp } from '../utils/format'

const { t } = useI18n()
const lib = useLibraryStore()
const localOpen = ref(false)
const uploadedPdf = ref<{ docId: string; name: string } | null>(null)

void lib.loadBooks()
onMounted(() => {
  void api.info().then((res) => { localOpen.value = Boolean(res.local_open) }).catch(() => undefined)
})

async function openBooksDir(): Promise<void> {
  try {
    await api.revealDirectory('books')
  } catch (err) {
    deleteError.value = errorMessage(err)
  }
}

// ---- 筛选 / 排序 / 视图 ----
const search = ref('')
const view = ref<'grid' | 'list'>('grid')
const typeFilter = ref('all')
const statusFilter = ref('all')
const sortBy = ref('newest')

const filtered = computed<BookRow[]>(() => {
  const q = search.value.trim().toLowerCase()
  let rows = lib.books.filter((b) => {
    if (typeFilter.value !== 'all' && b.type !== typeFilter.value) return false
    if (statusFilter.value === 'translated' && !b.has_bilingual) return false
    if (statusFilter.value === 'plain' && b.has_bilingual) return false
    if (!q) return true
    const title = lib.displayTitle(b).toLowerCase()
    const author = lib.displayAuthor(b).toLowerCase()
    return b.name.toLowerCase().includes(q) || title.includes(q) || author.includes(q)
  })
  rows = [...rows].sort((a, b) => {
    switch (sortBy.value) {
      case 'oldest':
        return a.mtime - b.mtime
      case 'name':
        return lib.displayTitle(a).localeCompare(lib.displayTitle(b))
      case 'size':
        return b.size - a.size
      default:
        return b.mtime - a.mtime
    }
  })
  return rows
})

// ---- 上传 ----
interface UploadJob {
  id: number
  file: string
  pct: number
  kindle: boolean
  layoutOutput?: string
  state: 'uploading' | 'done' | 'failed'
  error?: string
}
const uploads = ref<UploadJob[]>([])
const dragging = ref(false)
let uploadSeq = 0
const fileInput = useTemplateRef<HTMLInputElement>('fileInput')

async function uploadFiles(files: FileList | File[] | null): Promise<void> {
  if (!files) return
  for (const file of Array.from(files)) {
    const job = reactive<UploadJob>({
      id: ++uploadSeq, file: file.name, pct: 0, kindle: /\.(?:azw3|mobi)$/i.test(file.name), state: 'uploading',
    })
    uploads.value.push(job)
    try {
      if (file.name.toLowerCase().endsWith('.pdf')) {
        const res = await documentApi.upload(file, (pct) => {
          job.pct = pct
        })
        uploadedPdf.value = { docId: res.doc_id, name: file.name }
        job.state = 'done'
      } else {
        const row = await lib.uploadWithProgress(file, (pct) => {
          job.pct = pct
        })
        if (row.layout_output) job.layoutOutput = row.name
        job.state = 'done'
      }
    } catch (err) {
      job.state = 'failed'
      job.error = errorMessage(err)
    }
  }
  // 清理成功的条目，保留错误以便用户阅读。
  window.setTimeout(() => {
    uploads.value = uploads.value.filter((u) => u.state !== 'done' || u.layoutOutput)
  }, 5000)
}

function onPick(ev: Event): void {
  const input = ev.target as HTMLInputElement
  void uploadFiles(input.files)
  input.value = ''
}

function onDrop(ev: DragEvent): void {
  dragging.value = false
  if (ev.dataTransfer?.files?.length) void uploadFiles(ev.dataTransfer.files)
}

// ---- 删除确认 ----
const deleteTarget = ref<BookRow | null>(null)
const deleting = ref(false)
const deleteError = ref<string | null>(null)

function askDelete(book: BookRow): void {
  deleteError.value = null
  deleteTarget.value = book
}

async function confirmDelete(): Promise<void> {
  if (!deleteTarget.value) return
  deleting.value = true
  deleteError.value = null
  try {
    await lib.deleteBook(deleteTarget.value.name)
    deleteTarget.value = null
  } catch (err) {
    deleteError.value =
      err instanceof Error && 'status' in err && (err as { status?: number }).status === 409
        ? t('library.deleteBlocked')
        : errorMessage(err)
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <section class="studio-hero px-5 py-4 sm:px-6 sm:py-5">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="font-display text-2xl font-semibold text-ink">{{ t('library.title') }}</h2>
          <p class="mt-0.5 text-sm text-ink-soft">{{ t('library.subtitle') }}</p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <Button v-if="localOpen" variant="outline" @click="void openBooksDir()">
            <FolderOpen />{{ t('library.openBooksDir') }}
          </Button>
          <Button variant="outline" as-child>
            <RouterLink to="/library/merge"><BookOpen />{{ t('bookMerge.title') }}</RouterLink>
          </Button>
          <Button @click="fileInput?.click()">
            <Upload />{{ t('library.upload') }}
          </Button>
        </div>
      </div>
      <input
        ref="fileInput"
        type="file"
        class="hidden"
        accept=".epub,.txt,.srt,.pdf,.mobi,.azw3"
        multiple
        :aria-label="t('library.upload')"
        @change="onPick"
      />
    </section>

    <div
      v-if="uploadedPdf"
      class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-pine/40 bg-accent-soft px-4 py-2.5 text-sm text-ink"
      role="status"
    >
      <span class="flex items-center gap-2">
        <FileText class="size-4 text-pine" />
        {{ t('library.pdfRedirected', { name: uploadedPdf.name }) }}
      </span>
      <Button size="sm" as-child>
        <RouterLink :to="{ path: '/documents', query: { id: uploadedPdf.docId } }">
          {{ t('library.goDocuments') }}
        </RouterLink>
      </Button>
    </div>

    <!-- 上传进度 -->
    <div v-if="uploads.length > 0" class="space-y-2 rounded-lg border border-line bg-panel p-3">
      <p class="text-xs font-medium text-ink-soft">{{ t('library.uploadsTitle') }}</p>
      <div v-for="u in uploads" :key="u.id" class="space-y-1">
        <p class="flex items-center gap-1.5 text-sm text-ink">
          <Loader2 v-if="u.state === 'uploading'" class="size-3.5 animate-spin text-pine" aria-hidden="true" />
          <span class="truncate">{{ u.file }}</span>
          <span class="ml-auto shrink-0 text-xs" :class="u.state === 'failed' ? 'text-danger' : 'text-ink-soft'">
            {{ u.state === 'uploading' ? (u.kindle && u.pct === 100 ? t('library.convertingKindle') : `${t('library.uploading')} ${u.pct}%`) : u.state === 'done' ? t('library.uploadDone') : t('library.uploadFailed') }}
          </span>
        </p>
        <Progress v-if="u.state === 'uploading'" :model-value="u.pct" class="h-1.5" />
        <div v-if="u.layoutOutput" class="flex flex-wrap items-center gap-2 text-xs" role="status">
          <span>{{ t('library.bilingualImported') }}</span>
          <Button as-child size="sm" variant="outline">
            <RouterLink :to="{ path: '/layout', query: { source: u.layoutOutput } }">
              {{ t('library.openImportedLayout') }}
            </RouterLink>
          </Button>
          <Button variant="ghost" size="xs" @click="uploads = uploads.filter((job) => job.id !== u.id)">{{ t('common.close') }}</Button>
        </div>
        <div v-if="u.error" class="flex items-center justify-between gap-2" role="alert">
          <p class="text-xs text-danger">{{ u.error }}</p>
          <Button variant="ghost" size="xs" @click="uploads = uploads.filter((job) => job.id !== u.id)">{{ t('common.close') }}</Button>
        </div>
      </div>
    </div>

    <!-- 工具栏 -->
    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-line/75 bg-panel/72 p-2.5 backdrop-blur-md">
      <div class="relative min-w-48 flex-1">
        <Search class="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-ink-soft" aria-hidden="true" />
        <Input v-model="search" class="pl-8" :placeholder="t('library.searchPlaceholder')" type="search" />
      </div>
      <Select v-model="typeFilter">
        <SelectTrigger class="w-28" :aria-label="t('library.filterType')">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="all">{{ t('common.all') }}</SelectItem>
          <SelectItem value="epub">EPUB</SelectItem>
          <SelectItem value="txt">TXT</SelectItem>
          <SelectItem value="srt">SRT</SelectItem>
        </SelectContent>
      </Select>
      <Select v-model="statusFilter">
        <SelectTrigger class="w-32" :aria-label="t('library.filterStatus')">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="all">{{ t('common.all') }}</SelectItem>
          <SelectItem value="translated">{{ t('library.statusBilingual') }}</SelectItem>
          <SelectItem value="plain">{{ t('library.statusPlain') }}</SelectItem>
        </SelectContent>
      </Select>
      <Select v-model="sortBy">
        <SelectTrigger class="w-36" :aria-label="t('library.sortNewest')">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="newest">{{ t('library.sortNewest') }}</SelectItem>
          <SelectItem value="oldest">{{ t('library.sortOldest') }}</SelectItem>
          <SelectItem value="name">{{ t('library.sortName') }}</SelectItem>
          <SelectItem value="size">{{ t('library.sortSize') }}</SelectItem>
        </SelectContent>
      </Select>
      <div class="flex overflow-hidden rounded-md border border-line">
        <Button
          variant="ghost"
          size="icon-sm"
          class="rounded-none"
          :class="view === 'grid' ? 'bg-accent-soft text-pine' : ''"
          :aria-pressed="view === 'grid'"
          :aria-label="t('library.viewGrid')"
          @click="view = 'grid'"
        >
          <Grid2x2 />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          class="rounded-none"
          :class="view === 'list' ? 'bg-accent-soft text-pine' : ''"
          :aria-pressed="view === 'list'"
          :aria-label="t('library.viewList')"
          @click="view = 'list'"
        >
          <ListIcon />
        </Button>
      </div>
    </div>

    <!-- 错误 / 加载 / 空 -->
    <div v-if="lib.loadError" class="flex flex-wrap items-center gap-3 rounded-lg border border-danger/40 bg-danger/10 px-4 py-3">
      <p class="text-sm text-danger">{{ lib.loadError }}</p>
      <Button variant="outline" size="sm" @click="void lib.loadBooks()">
        <RefreshCw class="size-3.5" />{{ t('common.retry') }}
      </Button>
    </div>

    <div
      v-else-if="lib.loading"
      class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5"
      role="status"
      :aria-label="t('common.loading')"
    >
      <div v-for="i in 5" :key="i" class="space-y-2">
        <div class="aspect-[3/4] animate-pulse rounded-md bg-panel-soft" />
        <div class="h-4 w-3/4 animate-pulse rounded bg-panel-soft" />
      </div>
    </div>

    <UiEmptyState
      v-else-if="lib.books.length === 0"
      :icon="BookOpen"
      :title="t('library.emptyLibrary')"
      :hint="t('library.emptyLibraryHint')"
    >
      <Button @click="fileInput?.click()">
        <Upload />{{ t('library.upload') }}
      </Button>
    </UiEmptyState>

    <UiEmptyState
      v-else-if="filtered.length === 0"
      :icon="Search"
      :title="t('library.emptyFiltered')"
    />

    <!-- 网格 -->
    <div
      v-else-if="view === 'grid'"
      class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5"
      @dragover.prevent="dragging = true"
      @dragleave.self="dragging = false"
      @drop.prevent="onDrop"
    >
      <article
        v-for="b in filtered"
        :key="b.name"
        class="group relative space-y-2.5 rounded-xl border p-2.5 transition-all duration-200"
        :class="dragging ? 'border-pine bg-accent-soft' : 'border-transparent hover:border-line/80 hover:bg-panel/80 hover:shadow-md hover:backdrop-blur-md'"
      >
        <RouterLink :to="`/books/${encodeURIComponent(b.name)}`" class="block" :title="lib.displayTitle(b)">
          <BookCover
            :name="b.name"
            :title="lib.displayTitle(b)"
            :author="lib.displayAuthor(b)"
            :format="b.type"
            :has-cover="b.has_cover"
          />
        </RouterLink>
        <div class="min-w-0">
          <RouterLink :to="`/books/${encodeURIComponent(b.name)}`" class="block truncate text-sm font-medium text-ink hover:text-pine">
            {{ lib.displayTitle(b) }}
          </RouterLink>
          <p class="truncate text-xs text-ink-soft">{{ lib.displayAuthor(b) || formatSize(b.size) }}</p>
        </div>
        <div class="flex flex-wrap gap-1">
          <Badge v-if="b.has_bilingual">{{ t('library.badgeBilingual') }}</Badge>
          <Badge v-if="b.has_preview" variant="outline">{{ t('library.badgePreview') }}</Badge>
          <Badge v-if="b.bin_corrupted" variant="destructive">{{ t('library.checkpointCorrupted') }}</Badge>
          <Badge v-else-if="b.bin_done !== null && b.bin_done > 0" variant="secondary">{{ t('library.badgeCheckpoint') }}</Badge>
        </div>
        <Button
          variant="ghost"
          size="icon-xs"
          class="absolute right-1 top-1 text-ink-soft opacity-0 transition-opacity focus:opacity-100 group-hover:opacity-100"
          :aria-label="`${t('common.delete')} ${lib.displayTitle(b)}`"
          @click="askDelete(b)"
        >
          <Trash2 />
        </Button>
      </article>
    </div>

    <!-- 列表 -->
    <div v-else class="overflow-hidden rounded-lg border border-line bg-panel" @dragover.prevent="dragging = true" @dragleave.self="dragging = false" @drop.prevent="onDrop">
      <table class="w-full text-sm">
        <thead>
          <tr class="border-b border-line text-left text-xs text-ink-soft">
            <th scope="col" class="px-3 py-2 font-medium">{{ t('library.colTitle') }}</th>
            <th scope="col" class="px-3 py-2 font-medium">{{ t('common.size') }}</th>
            <th scope="col" class="px-3 py-2 font-medium">{{ t('common.modifiedAt') }}</th>
            <th scope="col" class="px-3 py-2 font-medium">{{ t('library.colStatus') }}</th>
            <th scope="col" class="px-3 py-2 font-medium">{{ t('common.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="b in filtered" :key="b.name" class="border-b border-line/60 last:border-b-0 hover:bg-panel-soft/60">
            <td class="min-w-0 px-3 py-2">
              <RouterLink :to="`/books/${encodeURIComponent(b.name)}`" class="block max-w-60 truncate font-medium text-ink hover:text-pine">
                {{ lib.displayTitle(b) }}
              </RouterLink>
              <p class="truncate text-xs text-ink-soft">{{ lib.displayAuthor(b) || b.name }} · {{ b.type.toUpperCase() }}</p>
            </td>
            <td class="whitespace-nowrap px-3 py-2 text-ink-soft">{{ formatSize(b.size) }}</td>
            <td class="whitespace-nowrap px-3 py-2 text-ink-soft">{{ formatTimestamp(b.mtime) }}</td>
            <td class="px-3 py-2">
              <div class="flex flex-wrap gap-1">
                <Badge v-if="b.has_bilingual">{{ t('library.badgeBilingual') }}</Badge>
                <Badge v-if="b.has_preview" variant="outline">{{ t('library.badgePreview') }}</Badge>
                <Badge v-if="b.bin_corrupted" variant="destructive">{{ t('library.checkpointCorrupted') }}</Badge>
              </div>
            </td>
            <td class="px-3 py-2">
              <Button variant="ghost" size="icon-sm" :aria-label="`${t('common.delete')} ${lib.displayTitle(b)}`" @click="askDelete(b)">
                <Trash2 />
              </Button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 删除确认 -->
    <Dialog :open="deleteTarget !== null" @update:open="(v: boolean) => { if (!v) deleteTarget = null }">
      <DialogContent class="max-w-md">
        <DialogHeader>
          <DialogTitle>{{ t('library.deleteTitle') }}</DialogTitle>
          <DialogDescription>{{ t('library.deleteBody', { name: deleteTarget ? lib.displayTitle(deleteTarget) : '' }) }}</DialogDescription>
        </DialogHeader>
        <p v-if="deleteError" class="text-sm text-danger">{{ deleteError }}</p>
        <DialogFooter class="gap-2">
          <Button variant="outline" :disabled="deleting" @click="deleteTarget = null">
            {{ t('common.cancel') }}
          </Button>
          <Button variant="destructive" :disabled="deleting" @click="void confirmDelete()">
            {{ t('common.delete') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
