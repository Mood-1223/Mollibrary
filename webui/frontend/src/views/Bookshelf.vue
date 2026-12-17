<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { appState, fmtBytes, payloadFromConfig, toast } from '../store'
import OutputLocationActions from '../components/OutputLocationActions.vue'
import VersionsPanel from '../components/VersionsPanel.vue'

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
  try {
    await api.delBook(b.name)
  } catch (error) {
    toast(error.message, 'error')
    return
  }
  if (appState.selectedBook === b.name) { appState.selectedBook = null; toc.value = null }
  await load()
}
const delTarget = ref(null)

function tocHrefFile(href) { return (href || '').split('#')[0] }

const checkedCount = computed(() => Object.values(checkedChapters).filter(Boolean).length)

const bilingualName = computed(() => selected.value
  ? selected.value.name.replace(/\.[^.]+$/, '') + '_bilingual.' + selected.value.type
  : '')

// ---- 每次任务选语言：auto 置顶；其余默认值取已保存配置 ----
const languages = ref([])
const savedCfg = ref({})
const langItems = computed(() => languages.value.map((l) => ({ code: l.code, label: `${l.code} · ${l.name}` })))
const sourceLangItems = computed(() => [
  { code: 'auto', label: 'auto · 自动识别（推荐）' },
  ...langItems.value,
])
const quickForm = reactive({ source_language: 'auto', language: 'zh-hans', glossary: false })
const quickBusy = ref(false)
const quickErr = ref('')

async function loadQuickDefaults() {
  try {
    const [c, langs] = await Promise.all([api.config(), api.languages()])
    savedCfg.value = c
    languages.value = langs
    quickForm.language = c.language || 'zh-hans'
    quickForm.glossary = !!c.glossary
  } catch { /* 默认值取不到时保持内置默认，不阻塞选书 */ }
}

async function startQuick() {
  if (!appState.selectedBook) return
  quickBusy.value = true
  quickErr.value = ''
  try {
    const payload = payloadFromConfig(savedCfg.value, {
      book: appState.selectedBook,
      only_filelist: appState.onlyFilelist || '',
      language: quickForm.language,
      source_language: quickForm.source_language,
      glossary: quickForm.glossary,
    })
    await api.startTask(payload)
    appState.lastPayload = payload
    toast('任务已启动 —— 前往「翻译任务」查看进度')
    router.push('/task')
  } catch (e) {
    quickErr.value = e.message
  } finally {
    quickBusy.value = false
  }
}

onMounted(() => { load(); loadQuickDefaults() })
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
        <v-card-title class="text-h6">移入回收站？</v-card-title>
        <v-card-text>《{{ delTarget.name }}》和相关文件将移到回收站。可在新版「我的书库 → 回收站」还原。</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="delTarget = null">取消</v-btn>
          <v-btn color="error" variant="flat" @click="remove(delTarget); delTarget = null">移入回收站</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <input ref="fileInput" type="file" multiple accept=".epub,.txt,.srt" hidden
           @change="uploadFiles([...fileInput.files]); fileInput.value = ''" />

    <!-- 编辑部落页眉 -->
    <header class="page-head">
      <div style="min-width:0">
        <div class="eyebrow">Mollibrary · 译书房</div>
        <h1 class="page-title">书库</h1>
        <p class="page-lede">选择一本书 —— 查看目录、勾选章节，或直接开始翻译。</p>
      </div>
      <div class="d-flex ga-2 flex-wrap">
        <v-btn variant="outlined" prepend-icon="mdi-refresh" @click="load()">刷新</v-btn>
        <v-btn color="primary" prepend-icon="mdi-upload" @click="fileInput.click()">上传书籍</v-btn>
      </div>
    </header>

    <v-row>
      <!-- 左：书架 -->
      <v-col cols="12" lg="7">
        <v-text-field v-model="query" placeholder="搜索书名…" prepend-inner-icon="mdi-magnify"
                      style="max-width:280px" density="compact" hide-details class="mb-4" />

        <v-progress-linear v-if="uploading" :model-value="uploadPct * 100" color="primary"
                           height="6" rounded class="mb-4" />

        <div
          :class="{ 'dropzone-over': dragOver }"
          class="dropzone d-flex align-center justify-center pa-5 mb-5"
          role="button" tabindex="0"
          @keydown.enter="fileInput.click()"
          @dragover.prevent="dragOver = true" @dragleave="dragOver = false"
          @drop.prevent="onDrop" @click="fileInput.click()"
        >
          <div class="d-flex align-center ga-3 flex-wrap justify-center" style="min-width:0">
            <div class="dropzone-icon d-flex align-center justify-center flex-none">
              <v-icon size="22">mdi-cloud-upload-outline</v-icon>
            </div>
            <div class="text-body-2" style="min-width:0">
              拖拽 EPUB / TXT / SRT 到此处，<span class="text-medium-emphasis">或点击上传</span>
            </div>
          </div>
        </div>

        <div v-if="loading" class="text-center text-medium-emphasis pa-8">正在打开书架…</div>

        <div v-else-if="!filtered.length" class="text-center text-medium-emphasis pa-8">
          <v-icon size="36" class="mb-2" style="opacity:.5">mdi-book-search-outline</v-icon>
          <div class="text-body-2">书架空空如也 —— 上传第一本书开始翻译</div>
        </div>

        <v-row v-else>
          <v-col v-for="b in filtered" :key="b.name" cols="12" sm="6" md="4">
            <v-card
              class="book-card h-100"
              :class="{ 'is-selected': appState.selectedBook === b.name }"
              :style="{ '--spine': `rgb(var(--v-theme-${typeColor[b.type] || 'primary'}))` }"
              @click="select(b)"
            >
              <span class="spine" />
              <v-card-text class="pb-3 pt-4 pl-7 pr-3">
                <div class="d-flex align-start ga-2" style="min-width:0">
                  <div class="flex-grow-1" style="min-width:0">
                    <div class="book-title text-truncate-2">{{ b.name.replace(/\.[^.]+$/, '') }}</div>
                  </div>
                  <v-btn icon size="x-small" variant="text" aria-label="移入回收站"
                         @click.stop="delTarget = b">
                    <v-icon size="16">mdi-delete-outline</v-icon>
                  </v-btn>
                </div>
                <div class="book-meta mt-1">
                  <span class="mono">{{ fmtBytes(b.size) }}</span>
                  <span class="dot-sep">·</span>
                  <span>{{ fmtDate(b.mtime) }}</span>
                  <span class="type-badge">{{ b.type }}</span>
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
        <v-card class="mb-4">
          <v-card-title class="d-flex align-center">
            <v-icon start color="primary">mdi-table-of-contents</v-icon>书籍目录
            <v-spacer />
            <v-btn v-if="selected?.has_bilingual" size="small" variant="outlined" prepend-icon="mdi-download"
                   :href="api.downloadUrl(selected.name.replace(/\.[^.]+$/, '') + '_bilingual.' + selected.type)">
              下载译本
            </v-btn>
          </v-card-title>
          <v-card-text v-if="selected?.has_bilingual" class="pb-0">
            <OutputLocationActions kind="translation" :name="bilingualName" />
            <v-divider class="mt-3" />
          </v-card-text>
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
              <div>在书架中选择一本书，</div>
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

              <v-btn variant="outlined" size="large" block class="mt-4" prepend-icon="mdi-tune"
                     @click="router.push('/task')">
                更多设置后开始（策略 / 分段 / 试译）
              </v-btn>
            </div>
          </v-card-text>
        </v-card>

        <!-- 快速开始：每次任务现场选语言，其余用已保存的模型配置 -->
        <v-card>
          <v-card-title class="d-flex align-center flex-wrap ga-2">
            <v-icon start color="primary">mdi-lightning-bolt</v-icon>开始翻译
            <v-chip v-if="selected" size="x-small" variant="tonal" color="secondary"
                    style="max-width:100%;overflow-wrap:anywhere">
              {{ selected.name }}
            </v-chip>
          </v-card-title>
          <v-card-text>
            <div v-if="!selected" class="text-caption text-medium-emphasis text-center pa-4">
              先在左侧选择一本书
            </div>
            <template v-else>
              <v-alert v-if="quickErr" type="error" variant="tonal" density="compact" class="mb-3" closable
                       @click:close="quickErr = ''">
                <b>启动失败：</b>{{ quickErr }}
              </v-alert>
              <v-row dense>
                <v-col cols="12" sm="6">
                  <v-select v-model="quickForm.source_language" :items="sourceLangItems"
                            item-title="label" item-value="code"
                            label="源语言（本次任务）" prepend-inner-icon="mdi-translate"
                            hint="auto = 模型自动判断" persistent-hint />
                </v-col>
                <v-col cols="12" sm="6">
                  <v-select v-model="quickForm.language" :items="langItems"
                            item-title="label" item-value="code"
                            label="目标语言（本次任务）" prepend-inner-icon="mdi-earth" />
                </v-col>
              </v-row>
              <v-switch v-model="quickForm.glossary" color="primary" hide-details density="compact" class="mb-1">
                <template #label>
                  <span class="text-body-2">术语库（AI 预扫描）</span>
                </template>
              </v-switch>
              <div class="text-caption text-medium-emphasis mb-3">
                <template v-if="appState.onlyFilelist">仅翻译勾选章节；</template>
                模型 / 接口 / 策略沿用「模型设置」已保存配置 —— 语言按本次任务选择。
              </div>
              <v-btn color="primary" size="large" block prepend-icon="mdi-lightning-bolt"
                     :loading="quickBusy" data-test="quick-start" @click="startQuick">
                开始翻译
              </v-btn>

              <v-divider class="my-4" />
              <VersionsPanel :book="selected.name" />
            </template>
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>

<style scoped>
.reader-text { font-size: 1.0625rem; line-height: 1.8; overflow-wrap: anywhere; }
.reader-text p, .reader-text h2 { margin: 0 0 1em; white-space: pre-wrap; }

/* ---- 上传拖放区 ---- */
.dropzone {
  border: 1.5px dashed var(--line-strong);
  border-radius: 14px;
  background: transparent;
  cursor: pointer;
  transition: border-color 0.18s ease, background 0.18s ease;
  min-width: 0;
}
.dropzone:hover { border-color: var(--accent); }
.dropzone-over {
  border-color: var(--accent) !important;
  background: var(--accent-soft) !important;
}
.dropzone-icon {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  flex: none;
  color: var(--accent-ink);
  background: var(--accent-soft);
}

/* ---- 书籍卡片 ---- */
.book-title {
  font-family: var(--font-display);
  font-size: 15.5px;
  font-weight: 700;
  line-height: 1.5;
  color: var(--ink);
  min-height: 46px;
  overflow-wrap: anywhere;
}
.book-meta {
  font-size: 12px;
  color: var(--ink-soft);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  column-gap: 6px;
  min-width: 0;
}
.dot-sep { opacity: 0.6; }
.type-badge {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--accent-ink);
  background: var(--accent-soft);
  border-radius: 4px;
  padding: 1px 6px;
}
.text-truncate-2 {
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
</style>
