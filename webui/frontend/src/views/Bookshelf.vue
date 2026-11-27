<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { icons } from '../icons'
import { appState, fmtBytes } from '../store'

const router = useRouter()

const books = ref([])
const loading = ref(true)
const query = ref('')
const uploading = ref(false)
const uploadPct = ref(0)
const dragOver = ref(false)
const fileInput = ref(null)

const toc = ref(null)
const tocLoading = ref(false)
const expanded = ref({})
const checkedChapters = ref({})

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

async function select(b) {
  appState.selectedBook = b.name
  appState.onlyFilelist = ''
  checkedChapters.value = {}
  toc.value = null
  if (b.type === 'epub') {
    tocLoading.value = true
    try {
      toc.value = await api.toc(b.name)
      for (const c of toc.value.chapters) expanded.value[c.file_name] = false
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

function toggleNode(key) { expanded.value[key] = !expanded.value[key] }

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
    } catch (e) {
      alert(`上传 ${f.name} 失败: ${e.message}`)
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
  if (!confirm(`删除《${b.name}》及其译文/进度文件？`)) return
  await api.delBook(b.name)
  if (appState.selectedBook === b.name) { appState.selectedBook = null; toc.value = null }
  await load()
}

function goTranslate() {
  router.push('/task')
}

function tocTitleHref(href) {
  return (href || '').split('#')[0]
}

function chaptersByFile() {
  const m = {}
  for (const c of toc.value?.chapters || []) m[c.file_name] = c
  return m
}

const checkedCount = computed(() => Object.values(checkedChapters).filter(Boolean).length)

onMounted(load)
</script>

<template>
  <div class="grid-2" style="grid-template-columns: minmax(0,1.25fr) minmax(280px, 1fr); align-items:start">
    <!-- 左：书架 -->
    <div class="col">
      <div class="row">
        <input v-model="query" class="input" placeholder="搜索书名…" style="max-width:260px" />
        <span class="spacer" style="flex:1"></span>
        <button class="btn" @click="load()">
          <span v-html="icons.refresh"></span> 刷新
        </button>
        <button class="btn btn-primary" @click="fileInput.click()">
          <span v-html="icons.upload"></span> 上传书籍
        </button>
        <input ref="fileInput" type="file" multiple accept=".epub,.txt,.srt" hidden
               @change="uploadFiles([...fileInput.files])" />
      </div>

      <div v-if="uploading" class="panel" style="padding:12px 16px">
        <div class="row" style="justify-content:space-between;margin-bottom:8px">
          <span style="font-size:12.5px;color:var(--ink-2)">正在上传…</span>
          <span class="num" style="font-size:12px;color:var(--amber)">{{ Math.round(uploadPct * 100) }}%</span>
        </div>
        <div class="progress-track thin">
          <div class="progress-fill" :style="{ width: uploadPct * 100 + '%' }"></div>
        </div>
      </div>

      <div class="dropzone" :class="{ over: dragOver }"
           @dragover.prevent="dragOver = true" @dragleave="dragOver = false" @drop.prevent="onDrop"
           @click="fileInput.click()">
        <span v-html="icons.upload" style="width:22px;height:22px;vertical-align:-5px"></span>
        拖拽 EPUB / TXT / SRT 到此处，或点击上传
      </div>

      <div v-if="loading" class="muted" style="padding:30px;text-align:center">正在打开书架…</div>

      <div v-else class="book-grid">
        <div v-for="(b, i) in filtered" :key="b.name"
             class="book-card rise" :class="{ on: appState.selectedBook === b.name }"
             :style="{ animationDelay: i * 40 + 'ms' }"
             @click="select(b)">
          <span class="ext">{{ b.type }}</span>
          <div class="title">{{ b.name.replace(/\.[^.]+$/, '') }}</div>
          <div class="meta">
            <span class="num">{{ fmtBytes(b.size) }}</span>
            <span>{{ fmtDate(b.mtime) }}</span>
          </div>
          <div class="tags">
            <span v-if="b.has_bilingual" class="tag tag-jade">
              <span v-html="icons.check" style="width:11px;height:11px"></span>已有译本
            </span>
            <span v-if="b.bin_done" class="tag tag-amber">译至 {{ b.bin_done }} 段</span>
            <span v-if="!b.has_bilingual && !b.bin_done" class="tag tag-dim">未翻译</span>
          </div>
          <button class="btn btn-ghost" style="position:absolute;right:10px;bottom:10px;padding:4px 8px"
                  title="删除" @click.stop="remove(b)">
            <span v-html="icons.trash" style="width:14px;height:14px"></span>
          </button>
        </div>
      </div>
    </div>

    <!-- 右：目录面板 -->
    <div class="col" style="position:sticky;top:0">
      <div class="panel">
        <div class="panel-h">
          <span class="dot"></span> 书籍目录
          <small v-if="toc?.author">· {{ toc.author }}</small>
          <span class="right">
            <a v-if="selected?.has_bilingual" class="btn btn-ghost" style="padding:5px 12px;font-size:12px"
               :href="api.downloadUrl(selected.name.replace(/\.[^.]+$/, '') + '_bilingual.' + selected.type)">
              <span v-html="icons.download" style="width:14px;height:14px"></span> 下载译本
            </a>
          </span>
        </div>
        <div class="panel-b">
          <div v-if="!selected" class="muted" style="text-align:center;padding:36px 10px">
            <span v-html="icons.book" style="width:34px;height:34px;display:block;margin:0 auto 12px;opacity:.5"></span>
            从左侧选择一本书，<br>这里将生成它的目录与章节统计
          </div>

          <div v-else-if="tocLoading" class="muted" style="text-align:center;padding:36px">
            正在解析 EPUB 结构…
          </div>

          <div v-else-if="toc">
            <div class="row mb" style="justify-content:space-between">
              <div>
                <div style="font-family:var(--serif);font-size:19px;font-weight:700;line-height:1.4">
                  {{ toc.title }}
                </div>
                <div class="muted" style="font-size:12px;margin-top:2px">
                  {{ toc.author || '佚名' }}
                  <span v-if="toc.language"> · {{ toc.language }}</span>
                </div>
              </div>
              <div style="text-align:right">
                <div class="num" style="font-size:26px;font-weight:700;color:var(--amber);font-family:var(--serif)">
                  {{ toc.paragraphs ?? '—' }}
                </div>
                <div class="muted" style="font-size:11px">段落</div>
              </div>
            </div>

            <div class="grid-3 mb" style="gap:8px">
              <div class="panel" style="padding:9px 12px;border-radius:9px">
                <div class="num" style="font-size:17px;font-weight:700">{{ toc.chapters.length }}</div>
                <div class="muted" style="font-size:10.5px">章节文件</div>
              </div>
              <div class="panel" style="padding:9px 12px;border-radius:9px">
                <div class="num" style="font-size:17px;font-weight:700">{{ toc.toc.length }}</div>
                <div class="muted" style="font-size:10.5px">目录条目</div>
              </div>
              <div class="panel" style="padding:9px 12px;border-radius:9px">
                <div class="num" style="font-size:17px;font-weight:700">{{ fmtBytes(selected.size) }}</div>
                <div class="muted" style="font-size:10.5px">文件大小</div>
              </div>
            </div>

            <!-- 目录树 -->
            <div v-if="toc.toc.length" class="toc-tree mb" style="max-height:200px;overflow-y:auto">
              <template v-for="n in toc.toc" :key="n.href">
                <div class="toc-node">
                  <div class="toc-line" @click="n.children.length && toggleNode('toc-' + n.href)">
                    <span class="tw">{{ n.children.length ? (expanded['toc-' + n.href] ? '▾' : '▸') : '·' }}</span>
                    <span class="nm">{{ n.title }}</span>
                    <span class="ct">{{ tocTitleHref(n.href) }}</span>
                  </div>
                  <div v-if="n.children.length && expanded['toc-' + n.href]" class="toc-children">
                    <div v-for="c in n.children" :key="c.href" class="toc-line">
                      <span class="tw">·</span>
                      <span class="nm">{{ c.title }}</span>
                      <span class="ct">{{ tocTitleHref(c.href) }}</span>
                    </div>
                  </div>
                </div>
              </template>
            </div>

            <!-- 章节选择 -->
            <hr class="hr" />
            <div class="row mb" style="justify-content:space-between">
              <span style="font-size:12.5px;font-weight:700;color:var(--ink-2)">
                翻译章节
                <span class="muted" style="font-weight:400">（不勾选 = 全书）</span>
              </span>
              <span style="display:flex;gap:6px">
                <button class="btn btn-ghost" style="padding:3px 10px;font-size:11.5px" @click="checkAll(true)">全选</button>
                <button class="btn btn-ghost" style="padding:3px 10px;font-size:11.5px" @click="checkAll(false)">清空</button>
              </span>
            </div>
            <div class="toc-tree" style="max-height:230px;overflow-y:auto">
              <div v-for="c in toc.chapters" :key="c.file_name" class="toc-line">
                <input type="checkbox" class="chapter-check" v-model="checkedChapters[c.file_name]" />
                <span class="nm">{{ c.title }}</span>
                <span class="ct num">{{ c.paragraphs }} 段</span>
              </div>
            </div>
            <div v-if="checkedCount" class="hint mt">
              已选 <b style="color:var(--jade)">{{ checkedCount }}</b> 章，仅翻译勾选章节（<code>--only_filelist</code>）
            </div>

            <button class="btn btn-primary btn-big mt" style="width:100%;justify-content:center" @click="goTranslate">
              <span v-html="icons.zap"></span>
              配置并开始翻译 →
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
