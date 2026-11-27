<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { appState, fmtBytes } from '../store'

const router = useRouter()

const books = ref([])
const loading = ref(true)
const query = ref('')
const uploading = ref(false)
const uploadPct = ref(0)
const dragOver = ref(false)
const fileInput = ref(null)
const snack = reactive({ show: false, text: '', color: 'success' })

const toc = ref(null)
const tocLoading = ref(false)
const checkedChapters = ref({})
const readerOpen = ref(false)
const reader = ref(null)
const readerLoading = ref(false)
const readerError = ref('')
let readerBook = ''
let readerPreview = false
let readerRequest = 0

async function loadChapter(chapter) {
  const request = ++readerRequest
  readerLoading.value = true
  readerError.value = ''
  try {
    const result = await api.readTranslation(readerBook, readerPreview, chapter)
    if (request === readerRequest) reader.value = result
  } catch (e) {
    if (request === readerRequest) readerError.value = e.message
  } finally {
    if (request === readerRequest) readerLoading.value = false
  }
}

function openReader(preview) {
  readerBook = selected.value.name
  readerPreview = preview
  reader.value = null
  readerOpen.value = true
  loadChapter()
}

const filtered = computed(() =>
  books.value.filter((b) => b.name.toLowerCase().includes(query.value.toLowerCase())))

const selected = computed(() => books.value.find((b) => b.name === appState.selectedBook))

async function load() {
  books.value = await api.books()
  loading.value = false
}

function fmtDate(ts) {
  const d = new Date(ts * 1000), p = (x) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

const typeIcon = { epub: 'mdi-book-open-variant', txt: 'mdi-file-document-outline', srt: 'mdi-subtitles-outline' }
const typeColor = { epub: 'primary', txt: 'secondary', srt: 'info' }

async function select(b) {
  appState.selectedBook = b.name
  appState.onlyFilelist = ''
  checkedChapters.value = {}
  toc.value = null
  if (b.type === 'epub') {
    tocLoading.value = true
    try {
      toc.value = await api.toc(b.name)
    } catch (e) {
      toc.value = { title: b.name, toc: [], chapters: [], error: e.message }
    } finally {
      tocLoading.value = false
    }
  }
  appState.selectedToc = toc.value
}

watch(checkedChapters, (v) => {
  const on = Object.keys(v).filter((k) => v[k])
  appState.onlyFilelist = on.length && on.length < (toc.value?.chapters.length || 0)
    ? on.join(',') : ''
})

function checkAll(on) {
  const next = {}
  for (const c of toc.value?.chapters || []) next[c.file_name] = on
  checkedChapters.value = next
}

async function uploadFiles(files) {
  for (const f of files) {
    if (!/\.(epub|txt|srt)$/i.test(f.name)) continue
    uploading.value = true
    uploadPct.value = 0
    try {
      await api.upload(f, (p) => (uploadPct.value = p))
      snack.text = `${f.name} 上传成功`; snack.color = 'success'; snack.show = true
    } catch (e) {
      snack.text = `上传 ${f.name} 失败: ${e.message}`; snack.color = 'error'; snack.show = true
    }
  }
  uploading.value = false
  await load()
}

function onDrop(e) {
  dragOver.value = false
  if (e.dataTransfer?.files?.length) uploadFiles([...e.dataTransfer.files])
}

async function remove(b) {
  await api.delBook(b.name)
  if (appState.selectedBook === b.name) { appState.selectedBook = null; toc.value = null }
  await load()
}
const delTarget = ref(null)

function tocHrefFile(href) { return (href || '').split('#')[0] }

const checkedCount = computed(() => Object.values(checkedChapters).filter(Boolean).length)

onMounted(load)
</script>

<template>
  <div>
    <v-snackbar v-model="snack.show" :color="snack.color" timeout="3000" location="bottom right">{{ snack.text }}</v-snackbar>

    <v-dialog v-model="readerOpen" max-width="760" scrollable>
      <v-card>
        <v-card-title>{{ readerPreview ? '阅读试译' : '阅读译本' }}</v-card-title>
        <div v-if="reader" class="px-6">
          <v-select :model-value="reader.chapter" :items="reader.chapters" label="章节"
                    density="compact" :disabled="readerLoading" @update:model-value="loadChapter" />
        </div>
        <v-card-text>
          <v-progress-linear v-if="readerLoading" indeterminate color="primary" />
          <v-alert v-else-if="readerError" type="error" variant="tonal">{{ readerError }}</v-alert>
          <article v-else-if="reader" :key="reader.chapter" class="reader-text">
            <template v-for="(block, index) in reader.blocks" :key="index">
              <h2 v-if="block.heading">{{ block.text }}</h2>
              <p v-else>{{ block.text }}</p>
            </template>
            <p v-if="!reader.blocks.length">本章没有可显示的文字。</p>
          </article>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn @click="readerOpen = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 删除确认 -->
    <v-dialog v-model="delTarget" max-width="420">
      <v-card v-if="delTarget">
        <v-card-title class="text-h6">删除书籍？</v-card-title>
        <v-card-text>将删除《{{ delTarget.name }}》及其译文 / 进度文件，不可恢复。</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="delTarget = null">取消</v-btn>
          <v-btn color="error" variant="flat" @click="remove(delTarget); delTarget = null">删除</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <input ref="fileInput" type="file" multiple accept=".epub,.txt,.srt" hidden
           @change="uploadFiles([...fileInput.files]); fileInput.value = ''" />

    <v-row>
      <!-- 左：书架 -->
      <v-col cols="12" lg="7">
        <div class="d-flex ga-3 mb-4 flex-wrap">
          <v-text-field v-model="query" placeholder="搜索书名…" prepend-inner-icon="mdi-magnify"
                        style="max-width:260px" density="compact" hide-details />
          <v-spacer />
          <v-btn variant="outlined" prepend-icon="mdi-refresh" @click="load()">刷新</v-btn>
          <v-btn color="primary" prepend-icon="mdi-upload" @click="fileInput.click()">上传书籍</v-btn>
        </div>

        <v-progress-linear v-if="uploading" :model-value="uploadPct * 100" color="primary"
                           height="6" rounded class="mb-4" />

        <v-sheet
          :class="{ 'dropzone-over': dragOver }"
          rounded="lg"
          class="d-flex align-center justify-center pa-6 mb-4"
          style="border:1.5px dashed rgba(var(--v-border-color), .6); background:transparent"
          @dragover.prevent="dragOver = true" @dragleave="dragOver = false"
          @drop.prevent="onDrop" @click="fileInput.click()"
        >
          <div class="text-center text-medium-emphasis" :style="dragOver ? 'color:rgb(var(--v-theme-primary))' : ''">
            <v-icon size="30" class="mb-1">mdi-cloud-upload-outline</v-icon>
            <div>拖拽 EPUB / TXT / SRT 到此处，或点击上传</div>
          </div>
        </v-sheet>

        <div v-if="loading" class="text-center text-medium-emphasis pa-8">正在打开书架…</div>

        <v-row v-else>
          <v-col v-for="b in filtered" :key="b.name" cols="12" sm="6" md="4">
            <v-card
              class="book-card h-100"
              :color="appState.selectedBook === b.name ? 'primary' : undefined"
              :variant="appState.selectedBook === b.name ? 'tonal' : 'elevated'"
              @click="select(b)"
            >
              <v-card-text class="pb-2">
                <div class="d-flex align-start ga-2">
                  <v-icon :color="typeColor[b.type]" size="26">{{ typeIcon[b.type] }}</v-icon>
                  <div class="flex-grow-1">
                    <div class="text-body-2 font-weight-bold text-truncate-2" style="line-height:1.45;min-height:40px">
                      {{ b.name.replace(/\.[^.]+$/, '') }}
                    </div>
                  </div>
                  <v-btn icon size="x-small" variant="text" @click.stop="delTarget = b">
                    <v-icon size="16">mdi-delete-outline</v-icon>
                  </v-btn>
                </div>
                <div class="text-caption text-medium-emphasis mt-1">
                  <span style="font-family:'Roboto Mono',monospace">{{ fmtBytes(b.size) }}</span>
                  <span class="ml-3">{{ fmtDate(b.mtime) }}</span>
                  <span class="ml-2 text-uppercase" style="font-size:10px;letter-spacing:1px;color:rgb(var(--v-theme-info))">{{ b.type }}</span>
                </div>
                <div class="d-flex ga-1 mt-2 flex-wrap">
                  <v-chip v-if="b.has_bilingual" size="x-small" color="success" variant="tonal"
                          prepend-icon="mdi-check">已有译本</v-chip>
                  <v-chip v-if="b.bin_done" size="x-small" color="warning" variant="tonal">译至 {{ b.bin_done }} 段</v-chip>
                  <v-chip v-if="b.terms_count" size="x-small" color="info" variant="tonal"
                          prepend-icon="mdi-format-list-text">术语 {{ b.terms_count }}</v-chip>
                  <v-chip v-if="!b.has_bilingual && !b.bin_done" size="x-small" variant="outlined">未翻译</v-chip>
                </div>
              </v-card-text>
            </v-card>
          </v-col>
        </v-row>
      </v-col>

      <!-- 右：目录面板 -->
      <v-col cols="12" lg="5">
        <v-card>
          <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
            <v-icon start color="primary">mdi-table-of-contents</v-icon>书籍目录
            <v-spacer />
            <v-btn v-if="selected?.has_bilingual" size="small" variant="outlined" prepend-icon="mdi-download"
                   :href="api.downloadUrl(selected.name.replace(/\.[^.]+$/, '') + '_bilingual.' + selected.type)">
              下载译本
            </v-btn>
          </v-card-title>
          <v-card-text>
            <v-btn v-if="selected?.has_bilingual && selected.type === 'epub'" class="mb-3" size="small"
                   variant="text" prepend-icon="mdi-book-open-variant" @click="openReader(false)">
              阅读译本
            </v-btn>
            <v-btn v-if="selected?.has_preview && selected.type === 'epub'" class="mb-3" size="small"
                   variant="text" prepend-icon="mdi-book-open-variant" @click="openReader(true)">
              阅读试译
            </v-btn>
            <v-btn v-if="selected?.has_preview" class="mb-3" size="small" variant="text" prepend-icon="mdi-file-eye-outline"
                   :href="api.downloadUrl(selected.name.replace(/\.[^.]+$/, '') + '_bilingual_preview.' + selected.type)">
              下载试译
            </v-btn>
            <v-btn v-if="selected?.has_bilingual && selected.type === 'epub'" class="mb-3" size="small"
                   variant="text" prepend-icon="mdi-book-arrow-right-outline"
                   href="https://www.amazon.co.jp/sendtokindle" target="_blank" rel="noopener noreferrer">
              打开 Send to Kindle
            </v-btn>
            <div v-if="!selected" class="text-center text-medium-emphasis pa-8">
              <v-icon size="40" class="mb-3" style="opacity:.5">mdi-book-search-outline</v-icon>
              <div>从左侧选择一本书，</div>
              <div>这里将生成它的目录与章节统计</div>
            </div>

            <div v-else-if="tocLoading" class="text-center text-medium-emphasis pa-8">
              <v-progress-circular indeterminate color="primary" class="mb-3" />
              <div>正在解析 EPUB 结构…</div>
            </div>

            <div v-else-if="toc">
              <div class="d-flex align-center justify-space-between mb-4">
                <div>
                  <div class="text-h6 font-weight-bold" style="font-family:'Noto Sans SC',serif;line-height:1.4">
                    {{ toc.title }}
                  </div>
                  <div class="text-caption text-medium-emphasis">
                    {{ toc.author || '佚名' }}<span v-if="toc.language"> · {{ toc.language }}</span>
                  </div>
                </div>
                <div class="text-right">
                  <div class="text-h4 font-weight-bold" style="color:rgb(var(--v-theme-primary))">
                    {{ toc.paragraphs ?? '—' }}
                  </div>
                  <div class="text-caption text-medium-emphasis">段落</div>
                </div>
              </div>

              <v-row no-gutters class="mb-3">
                <v-col cols="4">
                  <v-sheet rounded="lg" class="pa-2 text-center" color="surface-variant">
                    <div class="text-subtitle-1 font-weight-bold">{{ toc.chapters.length }}</div>
                    <div class="text-caption text-medium-emphasis">章节文件</div>
                  </v-sheet>
                </v-col>
                <v-col cols="4">
                  <v-sheet rounded="lg" class="pa-2 text-center" color="surface-variant">
                    <div class="text-subtitle-1 font-weight-bold">{{ toc.toc.length }}</div>
                    <div class="text-caption text-medium-emphasis">目录条目</div>
                  </v-sheet>
                </v-col>
                <v-col cols="4">
                  <v-sheet rounded="lg" class="pa-2 text-center" color="surface-variant">
                    <div class="text-subtitle-1 font-weight-bold">{{ fmtBytes(selected.size) }}</div>
                    <div class="text-caption text-medium-emphasis">文件大小</div>
                  </v-sheet>
                </v-col>
              </v-row>

              <v-expansion-panels v-if="toc.toc.length" variant="accordion" class="mb-3">
                <v-expansion-panel title="目录树（TOC）">
                  <v-expansion-panel-text>
                    <v-list density="compact" class="bg-transparent pa-0">
                      <template v-for="n in toc.toc" :key="n.href">
                        <v-list-item :title="n.title" :subtitle="tocHrefFile(n.href)" class="px-2" />
                        <v-list-item v-for="c in n.children" :key="c.href"
                                     :title="c.title" :subtitle="tocHrefFile(c.href)" class="px-6" />
                      </template>
                    </v-list>
                  </v-expansion-panel-text>
                </v-expansion-panel>
              </v-expansion-panels>

              <v-divider class="my-3" />
              <div class="d-flex align-center justify-space-between mb-2">
                <div class="text-body-2 font-weight-bold">
                  翻译章节
                  <span class="text-caption text-medium-emphasis font-weight-regular">（不勾选 = 全书）</span>
                </div>
                <div class="d-flex ga-2">
                  <v-btn size="x-small" variant="text" @click="checkAll(true)">全选</v-btn>
                  <v-btn size="x-small" variant="text" @click="checkAll(false)">清空</v-btn>
                </div>
              </div>
              <v-list density="compact" class="bg-transparent pa-0" style="max-height:250px;overflow-y:auto">
                <v-list-item v-for="c in toc.chapters" :key="c.file_name" class="px-1">
                  <template #prepend>
                    <v-checkbox-btn v-model="checkedChapters[c.file_name]" density="compact" color="success" />
                  </template>
                  <v-list-item-title class="text-body-2 text-truncate">{{ c.title }}</v-list-item-title>
                  <template #append>
                    <span class="text-caption text-medium-emphasis" style="font-family:'Roboto Mono',monospace">
                      {{ c.paragraphs }} 段
                    </span>
                  </template>
                </v-list-item>
              </v-list>
              <div v-if="checkedCount" class="text-caption mt-2" style="color:rgb(var(--v-theme-success))">
                已选 {{ checkedCount }} 章，将仅翻译勾选章节
              </div>

              <v-btn color="primary" size="large" block class="mt-4" prepend-icon="mdi-lightning-bolt"
                     @click="router.push('/task')">
                配置并开始翻译
              </v-btn>
            </div>
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>

<style scoped>
.reader-text { font-size: 1.0625rem; line-height: 1.8; overflow-wrap: anywhere; }
.reader-text p, .reader-text h2 { margin: 0 0 1em; white-space: pre-wrap; }

.dropzone-over { border-color: rgb(var(--v-theme-primary)) !important; background: rgba(var(--v-theme-primary), 0.06) !important; }
.text-truncate-2 {
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
</style>
