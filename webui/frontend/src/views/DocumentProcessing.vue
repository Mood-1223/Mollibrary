<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import {
  docTask, startDocStream, stopDocStream, setDocTarget, getDocTarget,
  hydrateDocLogs, clearDocLogs, fmtBytes, fmtDuration,
} from '../docstore'
import { appState } from '../store'

const router = useRouter()

const snack = reactive({ show: false, text: '', color: 'success' })
function notify(text, color = 'success') { snack.text = text; snack.color = color; snack.show = true }

// ---- 能力探测 ----
const info = ref(null)
const infoError = ref('')
async function loadInfo() {
  try { info.value = await api.docInfo() } catch (e) { infoError.value = e.message }
}

// ---- 文档列表 ----
const docs = ref([])
const loadingDocs = ref(true)
async function loadDocs() {
  loadingDocs.value = true
  try {
    const r = await api.docList(100)
    docs.value = Array.isArray(r?.documents) ? r.documents : []
  } catch (e) {
    notify(`文档列表加载失败：${e.message}`, 'error')
  } finally { loadingDocs.value = false }
}

const selectedId = ref(getDocTarget())
const selected = computed(() => docs.value.find((d) => d.doc_id === selectedId.value) || null)
function selectDoc(d) {
  selectedId.value = d.doc_id
  setDocTarget(d.doc_id)
  form.doc_id = d.doc_id
  if (!form.title && d.title) form.title = d.title
  hydrateDocLogs(d.doc_id)
  loadQc(d.doc_id)
}

// ---- 状态口径 ----
const st = computed(() => docTask.status)
const running = computed(() => ['running', 'stopping'].includes(st.value.state))
const active = computed(() => ['running', 'stopping', 'building', 'awaiting_review'].includes(st.value.state))
const stPct = computed(() => {
  if (['completed', 'completed_with_warnings'].includes(st.value.state)) return 100
  const v = Number(st.value.pct)
  return Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : 0
})
// 状态对象只描述「当前这台任务」，界面只在它属于选中文档时才用它的进度
const showConsole = computed(() => !!selectedId.value && st.value.doc_id === selectedId.value && st.value.state !== 'idle')

const STATE_META = {
  pending: { color: 'grey', text: '待处理' },
  running: { color: 'success', text: '运行中', pulse: true },
  stopping: { color: 'warning', text: '正在停止…', pulse: true },
  building: { color: 'primary', text: '建书中', pulse: true },
  awaiting_review: { color: 'info', text: '等待人工校正' },
  completed: { color: 'info', text: '已完成' },
  completed_with_warnings: { color: 'warning', text: '完成（有警告）' },
  failed: { color: 'error', text: '失败' },
  stopped: { color: 'grey', text: '已中断' },
  idle: { color: 'grey', text: '空闲' },
}
const meta = (s) => STATE_META[s] || { color: 'grey', text: s || '未知' }

const STAGES = [
  { key: 'analyze', label: '分析' }, { key: 'extract', label: '文字层' }, { key: 'layout', label: '分栏' },
  { key: 'ocr', label: 'OCR' }, { key: 'order', label: '阅读顺序' }, { key: 'chapters', label: '分章' },
  { key: 'proofread', label: 'LLM 校对' }, { key: 'epub', label: 'EPUB' }, { key: 'convert', label: 'AZW3' },
  { key: 'qc', label: '质检' },
]
const curStageIdx = computed(() => {
  const i = STAGES.findIndex((s) => s.key === st.value.stage)
  return i >= 0 ? i : (Number(st.value.stage_index) - 1)
})
function stageColor(i) {
  if (!active.value && ['completed', 'completed_with_warnings'].includes(st.value.state)) return 'success'
  if (!active.value) return 'grey'
  if (i < curStageIdx.value) return 'success'
  if (i === curStageIdx.value) return st.value.state === 'stopping' ? 'warning' : 'primary'
  return 'grey'
}

const spark = computed(() => {
  const pts = docTask.history.slice(-60)
  if (pts.length < 2) return null
  const w = 220, h = 44
  const vals = pts.map((p) => Number(p.pct) || 0)
  const min = Math.min(...vals), max = Math.max(...vals)
  const rng = max - min || 1
  const step = w / (pts.length - 1)
  const line = pts.map((p, i) =>
    `${i ? 'L' : 'M'}${(i * step).toFixed(1)},${(h - 4 - (((Number(p.pct) || 0) - min) / rng) * (h - 10)).toFixed(1)}`).join('')
  return { line, area: `${line}L${w},${h}L0,${h}Z` }
})

const elapsed = computed(() => {
  if (!st.value.started_at) return '—'
  return fmtDuration((st.value.finished_at || Date.now() / 1000) - Number(st.value.started_at))
})

// ---- 上传 ----
const uploading = ref(false)
const uploadPct = ref(0)
const dragOver = ref(false)
const fileInput = ref(null)
const maxMb = computed(() => Number(info.value?.max_upload_mb) || 500)

async function uploadFiles(files) {
  for (const f of files) {
    if (!/\.pdf$/i.test(f.name)) { notify(`「${f.name}」不是 PDF，已跳过`, 'warning'); continue }
    if (f.size > maxMb.value * 1024 * 1024) {
      notify(`${f.name} 超过上限 ${maxMb.value} MB，已跳过`, 'error'); continue
    }
    uploading.value = true
    uploadPct.value = 0
    try {
      const r = await api.docUpload(f, (p) => (uploadPct.value = p))
      if (r?.duplicate) notify(`这份 PDF 已在库中（${r.filename || f.name}），可直接续跑 / 查看`, 'warning')
      else notify(`${f.name} 上传完成 · doc_id ${(r?.doc_id || '').slice(0, 8)}`, 'success')
      await loadDocs()
      if (r?.doc_id) {
        const row = docs.value.find((d) => d.doc_id === r.doc_id)
        if (row) selectDoc(row)
      }
    } catch (e) {
      notify(`上传 ${f.name} 失败：${e.message}`, 'error')
    } finally {
      uploading.value = false
    }
  }
  if (fileInput.value) fileInput.value.value = ''
}
function onDrop(e) {
  dragOver.value = false
  if (e.dataTransfer?.files?.length) uploadFiles([...e.dataTransfer.files])
}

// ---- 表单 ----
function normItems(raw, fallback) {
  const list = Array.isArray(raw) && raw.length ? raw : fallback
  return list.map((x) => {
    if (x && typeof x === 'object') {
      const v = String(x.value ?? x.name ?? x.id ?? x.code ?? '')
      return { value: v, title: x.title || x.label || v, disabled: x.available === false || x.disabled === true, reason: x.reason || x.note || '' }
    }
    return { value: String(x), title: String(x), disabled: false, reason: '' }
  })
}

const FORMATS = ['epub', 'azw3', 'mobi', 'txt']
const formatItems = computed(() =>
  normItems(info.value?.formats, FORMATS).map((f) => {
    const needCalibre = f.value === 'azw3' || f.value === 'mobi'
    const blocked = needCalibre && info.value && info.value.calibre === false
    return { ...f, disabled: blocked || f.disabled, reason: blocked ? '需安装 Calibre' : f.reason }
  }))
const hasCalibre = computed(() => !info.value || info.value.calibre !== false)

const OCR_ENGINES = ['auto', 'rapidocr', 'pymupdf', 'tesseract', 'force', 'off']
function engineBlock(name) {
  const i = info.value
  if (!i) return ''
  if (name === 'rapidocr') return (i.rapidocr && i.onnxruntime) ? '' : '未探测到 rapidocr / onnxruntime'
  if (name === 'tesseract') return i.tesseract ? '' : (i.tesseract_discovered === false ? '未探测到 tesseract 可执行文件' : '未探测到 tesseract')
  if (name === 'pymupdf') return i.pymupdf ? '' : '未探测到 PyMuPDF'
  return '' // auto / force / off 不依赖具体引擎
}
const ocrItems = computed(() =>
  normItems(info.value?.ocr_engines, OCR_ENGINES).map((e) => {
    const reason = engineBlock(e.value) || e.reason
    return { ...e, disabled: !!reason || e.disabled, reason }
  }))

const CHAPTER_MODES = ['auto', 'bookmarks', 'heuristics', 'llm', 'none']
const chapterItems = computed(() => normItems(info.value?.chapter_modes, CHAPTER_MODES))
const ocrLangItems = computed(() => normItems(info.value?.ocr_langs, ['chinese+english', 'chinese', 'english']))
const tessLangItems = computed(() => normItems(info.value?.tesseract_langs, ['chi_sim+eng', 'eng', 'chi_sim']))

const form = reactive({
  doc_id: '',
  title: '', author: '', language: '',
  ocr: 'auto', ocr_lang: 'chinese+english', tesseract_lang: 'chi_sim+eng', ocr_dpi: 200,
  chapters: 'auto', chapter_split_chars: 0,
  mode: 'auto', stage: null, resume: true,
  formats: ['epub'],
  stitch_paragraphs: true, remove_headers: true, join_lines: true,
  sample_chars: 60, min_header_footer_ratio: 0.6,
  pf_enabled: false, pf_backend: 'ollama', pf_model: '', pf_api_base: '', pf_api_key: '',
  proxy: '',
})

const proofreadBackends = computed(() => normItems(info.value?.proofread?.backends, ['ollama', 'api']))
watch(() => info.value, () => {
  const p = info.value?.proofread
  if (!p) return
  if (!form.pf_backend) form.pf_backend = p.default_backend || 'ollama'
}, { immediate: true })

function startBody() {
  const nullIfEmpty = (v) => (v === '' || v == null ? null : v)
  return {
    doc_id: form.doc_id,
    formats: form.formats.length ? form.formats : ['epub'],
    title: nullIfEmpty(form.title),
    author: nullIfEmpty(form.author),
    language: nullIfEmpty(form.language),
    ocr: form.ocr,
    ocr_lang: form.ocr_lang,
    tesseract_lang: form.tesseract_lang,
    ocr_dpi: Number(form.ocr_dpi) || 200,
    chapters: form.chapters,
    chapter_split_chars: Number(form.chapter_split_chars) || 0,
    mode: form.mode,
    resume: !!form.resume,
    stage: form.stage || null,
    stitch_paragraphs: !!form.stitch_paragraphs,
    remove_headers: !!form.remove_headers,
    join_lines: !!form.join_lines,
    sample_chars: Number(form.sample_chars) || 60,
    min_header_footer_ratio: Number(form.min_header_footer_ratio) || 0.6,
    proofread: {
      enabled: !!form.pf_enabled,
      backend: form.pf_backend || 'ollama',
      model_name: nullIfEmpty(form.pf_model),
      api_base: nullIfEmpty(form.pf_api_base),
      api_key: nullIfEmpty(form.pf_api_key),
    },
    proxy: nullIfEmpty(form.proxy),
    ebook_convert_cmd: null,
    doc_root: null,
  }
}

const busy = ref(false)
const startError = ref('')
async function start() {
  if (!form.doc_id) { notify('请先上传 PDF 或在列表中选择一份文档', 'warning'); return }
  busy.value = true; startError.value = ''
  try {
    const s = await api.docStart(startBody())
    if (s && s.state) docTask.status = s
    setDocTarget(form.doc_id)
    await hydrateDocLogs(form.doc_id)
    notify('任务已启动', 'success')
    await loadDocs()
  } catch (e) {
    startError.value = e.message
  } finally { busy.value = false }
}

const stopConfirm = ref(false)
async function stop() {
  const id = st.value.doc_id || selectedId.value
  try { docTask.status = await api.docStop(id); notify('已请求停止', 'warning') } catch (e) { notify(`停止失败：${e.message}`, 'error') }
}

async function resume(d) {
  const id = d?.doc_id || selectedId.value
  if (!id) return
  try {
    setDocTarget(id)
    const s = await api.docResume(id)
    if (s && s.state) docTask.status = s
    await hydrateDocLogs(id)
    notify('已从断点恢复', 'success')
    await loadDocs()
  } catch (e) { notify(`恢复失败：${e.message}`, 'error') }
}

// 「恢复」对 completed_with_warnings 必须可点（装好 Calibre 后补出 AZW3），也用于 stopped / failed / awaiting_review
function canResume(d) {
  if (!d) return false
  if (['running', 'stopping', 'building'].includes(d.state)) return false
  return ['completed_with_warnings', 'stopped', 'failed', 'awaiting_review', 'pending', 'completed'].includes(d.state)
}

// ---- 仅分析 ----
const analyzing = ref(false)
const analyzeRes = ref(null)
async function analyze() {
  if (!form.doc_id) { notify('请先选择一份文档', 'warning'); return }
  analyzing.value = true
  try {
    analyzeRes.value = await api.docAnalyze(form.doc_id)
    notify(`分析完成：${analyzeRes.value?.page_count ?? '?'} 页 · ${analyzeRes.value?.doc_kind || '未知类型'}`, 'success')
  } catch (e) { notify(`分析失败：${e.message}`, 'error') } finally { analyzing.value = false }
}

// ---- 删除 ----
const delTarget = ref(null)
const delPurge = ref(false)
async function removeDoc() {
  const id = delTarget.value?.doc_id
  if (!id) return
  try {
    const r = await api.docDelete(id, delPurge.value)
    notify(r?.purged ? '已删除（含源 PDF）' : '已删除任务与产物，源 PDF 保留', 'success')
    if (selectedId.value === id) { selectedId.value = ''; setDocTarget(null) }
    await loadDocs()
  } catch (e) { notify(`删除失败：${e.message}`, 'error') } finally { delTarget.value = null }
}

// ---- 日志终端 ----
const logBox = ref(null)
const autoScroll = ref(true)
watch(() => docTask.logs.length, async () => {
  if (!autoScroll.value) return
  await nextTick()
  if (logBox.value) logBox.value.scrollTop = logBox.value.scrollHeight
})

// ---- QC ----
const qcReport = ref(null)
async function loadQc(id) {
  if (!id) { qcReport.value = null; return }
  try {
    const r = await api.docQc(id)
    qcReport.value = r?.report || null
  } catch { qcReport.value = null }
}
const qc = computed(() => docTask.qc || qcReport.value)

// ---- 产物 ----
const outputs = computed(() => {
  const fromStatus = (st.value.doc_id === selectedId.value && Array.isArray(st.value.outputs)) ? st.value.outputs : []
  const fromDoc = Array.isArray(selected.value?.outputs) ? selected.value.outputs : []
  const merged = [...fromStatus, ...fromDoc]
  const seen = new Set()
  return merged.filter((o) => {
    const k = `${o?.format}:${o?.path}`
    if (!o?.format || seen.has(k)) return false
    seen.add(k); return true
  })
})
const outSize = (fmt) => outputs.value.find((o) => o.format === fmt)?.size ?? null

const sendingLib = ref(false)
const libPct = ref(0)
async function sendToLibrary() {
  const id = selectedId.value
  if (!id) return
  sendingLib.value = true; libPct.value = 0
  try {
    const res = await fetch(api.docDownloadUrl(id, 'epub'))
    if (!res.ok) throw new Error(`取回 EPUB 失败：${res.status}`)
    const blob = await res.blob()
    const raw = (st.value.doc_id === id && st.value.title) || selected.value?.title || form.title || 'document'
    const name = String(raw).replace(/[\\/:*?"<>|]/g, '_').trim().slice(0, 80) + '.epub'
    const file = new File([blob], name, { type: 'application/epub+zip' })
    const r = await api.upload(file, (p) => (libPct.value = p))
    appState.selectedBook = r?.name || name
    appState.selectedToc = null
    appState.onlyFilelist = ''
    notify(`已送到翻译书库：${appState.selectedBook}`, 'success')
    router.push('/task')
  } catch (e) {
    notify(`送到翻译书库失败：${e.message}`, 'error')
  } finally { sendingLib.value = false }
}

function gotoReview(d) {
  if (!d) return
  router.push(`/docs/${encodeURIComponent(d.doc_id)}/review`)
}

function fmtDate(ts) {
  if (!ts) return '—'
  const d = new Date(Number(ts) * 1000), p = (x) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const KIND_LABEL = { text: '文字层', scanned: '扫描版', mixed: '混合' }
const KIND_COLOR = { text: 'primary', scanned: 'warning', mixed: 'info' }

onMounted(async () => {
  startDocStream()
  await Promise.all([loadInfo(), loadDocs()])
  if (!selectedId.value && docs.value.length) selectDoc(docs.value[0])
  else if (selectedId.value) { await hydrateDocLogs(selectedId.value); loadQc(selectedId.value) }
})
onUnmounted(() => { stopDocStream() })
</script>

<template>
  <div>
    <v-snackbar v-model="snack.show" :color="snack.color" timeout="3500" location="bottom right">{{ snack.text }}</v-snackbar>

    <!-- 停止确认 -->
    <v-dialog v-model="stopConfirm" max-width="420">
      <v-card>
        <v-card-title class="text-h6">停止处理任务？</v-card-title>
        <v-card-text>已完成的页与阶段 checkpoint 会保留，之后点「恢复」从断点继续，不会重复 OCR。</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="stopConfirm = false">取消</v-btn>
          <v-btn color="error" variant="flat" @click="stopConfirm = false; stop()">确认停止</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 删除确认：默认保留源 PDF -->
    <v-dialog v-model="delTarget" max-width="460">
      <v-card v-if="delTarget">
        <v-card-title class="text-h6">删除文档任务？</v-card-title>
        <v-card-text>
          <div class="mb-3">将删除《{{ delTarget.title || delTarget.doc_id }}》的产物与任务记录。</div>
          <v-switch v-model="delPurge" color="error" hide-details>
            <template #label>
              <span>连源 PDF 一起删除 <span class="text-caption text-medium-emphasis">（默认保留，源文件永不自动删）</span></span>
            </template>
          </v-switch>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="delTarget = null">取消</v-btn>
          <v-btn color="error" variant="flat" @click="removeDoc">删除</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <input ref="fileInput" type="file" accept=".pdf" hidden @change="uploadFiles([...fileInput.files])" />

    <!-- ============ 能力条 ============ -->
    <v-card class="mb-4">
      <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
        <v-icon start color="primary">mdi-puzzle-outline</v-icon>能力探测
        <v-spacer />
        <v-btn variant="text" size="small" prepend-icon="mdi-refresh" @click="loadInfo">重新探测</v-btn>
      </v-card-title>
      <v-card-text class="pt-0">
        <v-alert v-if="infoError" type="warning" variant="tonal" density="compact" class="mb-2">
          能力探测失败（后端 /api/doc/info 未就绪？）：{{ infoError }}
        </v-alert>
        <div v-else-if="!info" class="text-caption text-medium-emphasis">正在探测…</div>
        <div v-else class="d-flex flex-wrap ga-2 align-center">
          <v-chip size="small" variant="tonal" :color="info.pymupdf ? 'success' : 'error'" prepend-icon="mdi-file-pdf-box">
            PyMuPDF {{ info.pymupdf_version || (info.pymupdf ? 'ok' : '缺失') }}
          </v-chip>
          <v-chip size="small" variant="tonal" :color="info.rapidocr && info.onnxruntime ? 'success' : 'warning'">RapidOCR</v-chip>
          <v-chip size="small" variant="tonal" :color="info.tesseract ? 'success' : 'grey'">Tesseract</v-chip>
          <v-chip size="small" variant="tonal" :color="info.calibre ? 'success' : 'warning'"
                 prepend-icon="mdi-book-open-variant">
            Calibre {{ info.calibre ? (info.calibre_version || 'ok') : '未检测到（azw3/mobi 置灰）' }}
          </v-chip>
          <v-chip size="small" variant="tonal" :color="info.ebooklib ? 'success' : 'error'">ebooklib</v-chip>
          <v-chip size="small" variant="tonal" :color="info.pillow ? 'success' : 'grey'">Pillow</v-chip>
          <v-chip size="small" variant="tonal" :color="info.openai_sdk ? 'success' : 'grey'">OpenAI SDK</v-chip>
          <v-chip size="small" variant="tonal" :color="info.ollama_reachable ? 'success' : 'grey'"
                 prepend-icon="mdi-creation-outline">Ollama {{ info.ollama_reachable ? '可达' : '不可达' }}</v-chip>
          <v-chip size="small" variant="outlined">上传上限 {{ maxMb }} MB</v-chip>
          <v-chip v-if="info.doc_root" size="small" variant="outlined" style="max-width:420px">
            <span style="font-family:'Roboto Mono',monospace;font-size:11px;word-break:break-all">{{ info.doc_root }}</span>
          </v-chip>
        </div>
      </v-card-text>
    </v-card>

    <v-row>
      <!-- ============ 左：上传 + 文档列表 ============ -->
      <v-col cols="12" lg="5">
        <v-sheet
          :class="{ 'dropzone-over': dragOver }" rounded="lg"
          class="d-flex align-center justify-center pa-6 mb-3"
          style="border:1.5px dashed rgba(var(--v-border-color), .6); background:transparent"
          @dragover.prevent="dragOver = true" @dragleave="dragOver = false"
          @drop.prevent="onDrop" @click="fileInput.click()"
        >
          <div class="text-center text-medium-emphasis" :style="dragOver ? 'color:rgb(var(--v-theme-primary))' : ''">
            <v-icon size="30" class="mb-1">mdi-file-pdf-box</v-icon>
            <div>拖拽 PDF 到此处，或点击上传（≤ {{ maxMb }} MB）</div>
            <div class="text-caption mt-1">按源文件 SHA-256 查重，重复上传不会堆重复记录</div>
          </div>
        </v-sheet>
        <v-progress-linear v-if="uploading" :model-value="uploadPct * 100" color="primary" height="6" rounded class="mb-3" />

        <div class="d-flex ga-2 mb-3">
          <v-btn variant="outlined" prepend-icon="mdi-upload" @click="fileInput.click()">上传 PDF</v-btn>
          <v-spacer />
          <v-btn variant="outlined" prepend-icon="mdi-refresh" :loading="loadingDocs" @click="loadDocs">刷新</v-btn>
        </div>

        <v-card>
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-clipboard-list-outline</v-icon>文档列表
            <span class="text-caption text-medium-emphasis font-weight-regular ml-2">{{ docs.length }} 份</span>
          </v-card-title>
          <v-card-text class="pa-0 pb-2" style="max-height:56vh;overflow-y:auto">
            <div v-if="loadingDocs" class="text-center text-medium-emphasis pa-6">加载中…</div>
            <div v-else-if="!docs.length" class="text-center text-medium-emphasis pa-8">
              <v-icon size="40" class="mb-2" style="opacity:.5">mdi-file-pdf-box</v-icon>
              <div>还没有文档 —— 上传一份 PDF 开始</div>
            </div>
            <v-list v-else density="compact" class="pa-0">
              <v-list-item
                v-for="d in docs" :key="d.doc_id"
                :active="d.doc_id === selectedId" rounded="lg" class="mb-1 mx-2"
                @click="selectDoc(d)"
              >
                <template #prepend>
                  <v-icon :color="KIND_COLOR[d.doc_kind] || 'grey'" size="24" class="mr-3">
                    {{ d.doc_kind === 'scanned' ? 'mdi-image-outline' : d.doc_kind === 'mixed' ? 'mdi-layers-outline' : 'mdi-file-document-outline' }}
                  </v-icon>
                </template>
                <v-list-item-title class="text-body-2 font-weight-bold text-truncate">
                  {{ d.title || d.source_pdf || d.doc_id }}
                </v-list-item-title>
                <v-list-item-subtitle class="text-caption">
                  {{ d.page_count ?? '?' }} 页 · {{ KIND_LABEL[d.doc_kind] || d.doc_kind || '未分析' }}
                  · {{ fmtDate(d.updated_at || d.created_at) }}
                  <span v-if="d.job_count"> · {{ d.job_count }} 次任务</span>
                </v-list-item-subtitle>
                <template #append>
                  <div class="d-flex align-center ga-1 flex-column">
                    <v-chip size="x-small" :color="meta(d.state).color" variant="tonal">{{ meta(d.state).text }}</v-chip>
                    <div class="d-flex ga-1">
                      <v-tooltip text="人工校正" location="top">
                        <template #activator="{ props: p }">
                          <v-btn v-bind="p" icon size="x-small" variant="text" @click.stop="gotoReview(d)">
                            <v-icon size="16">mdi-spellcheck</v-icon>
                          </v-btn>
                        </template>
                      </v-tooltip>
                      <v-tooltip text="从断点恢复 / 补出 AZW3" location="top">
                        <template #activator="{ props: p }">
                          <v-btn v-bind="p" icon size="x-small" variant="text" color="primary"
                                 :disabled="!canResume(d)" @click.stop="resume(d)">
                            <v-icon size="16">mdi-play-speed</v-icon>
                          </v-btn>
                        </template>
                      </v-tooltip>
                      <v-tooltip text="删除" location="top">
                        <template #activator="{ props: p }">
                          <v-btn v-bind="p" icon size="x-small" variant="text" color="error" @click.stop="delTarget = d">
                            <v-icon size="16">mdi-delete-outline</v-icon>
                          </v-btn>
                        </template>
                      </v-tooltip>
                    </div>
                  </div>
                </template>
              </v-list-item>
            </v-list>
          </v-card-text>
          <v-divider />
          <!-- 产物 -->
          <v-card-text v-if="outputs.length" class="pt-3">
            <div class="text-caption text-medium-emphasis mb-2">选中产物</div>
            <div class="d-flex flex-wrap ga-2 align-center">
              <v-btn v-for="o in outputs" :key="o.format" size="small" variant="outlined"
                     :href="api.docDownloadUrl(selectedId, o.format)" prepend-icon="mdi-download">
                {{ o.format.toUpperCase() }}
                <span class="text-caption ml-2">{{ fmtBytes(o.size) }}</span>
              </v-btn>
              <v-btn v-if="outputs.some((o) => o.format === 'epub')" size="small" color="success"
                     :loading="sendingLib" prepend-icon="mdi-book-arrow-right" @click="sendToLibrary">
                送到翻译书库
              </v-btn>
            </div>
            <v-progress-linear v-if="sendingLib" :model-value="libPct * 100" color="success" height="4" rounded class="mt-2" />
            <div v-if="hasCalibre === false && outputs.some((o) => o.format === 'azw3' || o.format === 'mobi')"
                 class="text-caption mt-2">产物里有 AZW3/MOBI，说明当时探测到了 Calibre。</div>
          </v-card-text>
        </v-card>
      </v-col>

      <!-- ============ 右：任务配置 / 运行控制台 ============ -->
      <v-col cols="12" lg="7">
        <!-- 运行控制台 -->
        <template v-if="showConsole">
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
              <v-icon :color="meta(st.state).color" :class="{ 'pulse-dot': meta(st.state).pulse }">mdi-circle</v-icon>
              <span class="ml-2">{{ meta(st.state).text }}</span>
              <span class="text-caption text-medium-emphasis ml-3 text-truncate" style="max-width:220px">
                {{ st.title || st.doc_id }}
              </span>
              <v-spacer />
              <v-btn v-if="running" color="error" size="small" prepend-icon="mdi-stop" @click="stopConfirm = true">停止</v-btn>
              <v-btn v-else-if="!active" color="primary" size="small" prepend-icon="mdi-play-speed"
                     @click="resume(selected)">恢复</v-btn>
            </v-card-title>
            <v-card-text class="text-center">
              <div class="big-pct" :style="{ color: st.state === 'failed' ? 'rgb(var(--v-theme-error))' : 'rgb(var(--v-theme-success))' }">
                {{ stPct.toFixed(1) }}<span class="unit">%</span>
              </div>
              <v-progress-linear
                :model-value="stPct" height="14" rounded class="my-4"
                :color="st.state === 'failed' ? 'error' : (st.state === 'completed_with_warnings' ? 'warning' : 'success')"
                :striped="running" :indeterminate="st.state === 'stopping'"
              />
              <div class="d-flex justify-space-between text-caption text-medium-emphasis">
                <span style="font-family:'Roboto Mono',monospace">
                  {{ st.done ?? 0 }} / {{ st.total ?? '—' }}
                  <span v-if="st.stage"> · {{ st.stage }}</span>
                </span>
                <span>{{ st.resume_used ? '断点续跑' : '全新任务' }}</span>
              </div>

              <v-divider class="my-4" />
              <v-row no-gutters class="mb-3">
                <v-col cols="3"><div class="text-h6 font-weight-bold">{{ st.rate != null ? Number(st.rate).toFixed(2) : '—' }}</div><div class="text-caption text-medium-emphasis">页 / 秒</div></v-col>
                <v-col cols="3"><div class="text-h6 font-weight-bold" style="font-family:'Roboto Mono',monospace">{{ st.eta || '—' }}</div><div class="text-caption text-medium-emphasis">预计剩余</div></v-col>
                <v-col cols="3"><div class="text-h6 font-weight-bold" style="font-family:'Roboto Mono',monospace">{{ elapsed }}</div><div class="text-caption text-medium-emphasis">已用时</div></v-col>
                <v-col cols="3"><div class="text-h6 font-weight-bold" style="font-family:'Roboto Mono',monospace">PID {{ st.pid ?? '—' }}</div><div class="text-caption text-medium-emphasis">子进程</div></v-col>
              </v-row>

              <svg v-if="spark" class="spark mb-2" width="100%" viewBox="0 0 220 44"
                   preserveAspectRatio="none" style="height:44px">
                <path class="area" :d="spark.area" />
                <path class="line" :d="spark.line" />
              </svg>

              <!-- 十阶段进度 -->
              <v-divider class="my-3" />
              <div class="text-caption text-medium-emphasis mb-2">
                阶段 {{ st.stage_index ?? '—' }} / {{ st.stage_total ?? STAGES.length }}
                <span v-if="st.msg"> · {{ st.msg }}</span>
              </div>
              <v-chip-group class="stage-group">
                <v-chip v-for="(s, i) in STAGES" :key="s.key" size="x-small" variant="tonal"
                        :color="stageColor(i)" :prepend-icon="i === curStageIdx && active ? 'mdi-progress-clock' : 'mdi-check-circle-outline'">
                  {{ s.label }}
                </v-chip>
              </v-chip-group>
            </v-card-text>
          </v-card>

          <!-- completed_with_warnings：CCR-F2，不是失败 -->
          <v-alert v-if="st.state === 'completed_with_warnings'" type="warning" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">未检测到 Calibre，仅产出 EPUB</div>
            <div class="text-caption mb-2">EPUB 已可下载，也可直接送去翻译书库；安装 Calibre 后点「恢复」即可补出 AZW3（不会重跑整本书）。</div>
            <div class="d-flex ga-2 flex-wrap">
              <v-btn :href="api.docDownloadUrl(st.doc_id, 'epub')" color="success" size="small" prepend-icon="mdi-download">下载 EPUB</v-btn>
              <v-btn color="primary" size="small" prepend-icon="mdi-play-speed" @click="resume(selected)">恢复（补出 AZW3）</v-btn>
            </div>
          </v-alert>
          <v-alert v-else-if="st.state === 'failed'" type="error" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">任务失败（exit {{ st.exit_code ?? '—' }}）</div>
            <div class="text-caption">{{ st.msg || '详见日志' }}</div>
          </v-alert>
          <v-alert v-else-if="st.state === 'awaiting_review'" type="info" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">分章已就绪，等待人工校正</div>
            <div class="text-caption mb-2">进入校正页逐页确认，全部处理完可在页内导出 EPUB / AZW3。</div>
            <v-btn color="primary" size="small" prepend-icon="mdi-spellcheck" @click="gotoReview(selected)">开始人工校正</v-btn>
          </v-alert>
          <v-alert v-else-if="st.state === 'completed'" type="success" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">处理完成</div>
            <div class="text-caption mb-2">{{ (st.outputs || []).map((o) => o.format).join(' / ').toUpperCase() || 'EPUB' }} · 用时 {{ elapsed }}</div>
            <v-btn :href="api.docDownloadUrl(st.doc_id, 'epub')" color="success" size="small" prepend-icon="mdi-download">下载 EPUB</v-btn>
          </v-alert>
          <v-alert v-else-if="st.state === 'stopped'" type="warning" variant="tonal" class="mb-4" closable>
            任务已中断，checkpoint 已保留 —— 点「恢复」继续。
          </v-alert>

          <v-card v-if="(st.warnings || []).length" class="mb-4">
            <v-card-title class="text-subtitle-2 font-weight-bold">
              <v-icon start color="warning">mdi-alert-outline</v-icon>警告 {{ st.warnings.length }}
            </v-card-title>
            <v-card-text class="text-caption pb-2" style="max-height:150px;overflow-y:auto">
              <div v-for="(w, i) in st.warnings" :key="i">· {{ w }}</div>
            </v-card-text>
          </v-card>

          <!-- QC 面板 -->
          <v-expansion-panels v-if="qc" variant="accordion" class="mb-4">
            <v-expansion-panel>
              <template #title>
                <div class="d-flex align-center ga-3">
                  <v-icon color="primary">mdi-shield-check-outline</v-icon>
                  <span>质量报告</span>
                  <v-chip size="x-small" variant="tonal"
                          :color="qc.verdict === 'fail' ? 'error' : qc.verdict === 'warn' ? 'warning' : 'success'">
                    {{ qc.verdict || '—' }}
                  </v-chip>
                  <v-chip size="x-small" variant="tonal" color="info">得分 {{ qc.score ?? '—' }}</v-chip>
                </div>
              </template>
              <v-expansion-panel-text>
                <v-progress-linear :model-value="Number(qc.score) || 0" height="8" rounded
                                   :color="(Number(qc.score) || 0) >= 80 ? 'success' : (Number(qc.score) || 0) >= 50 ? 'warning' : 'error'" class="mb-3" />
                <div v-if="qc.checks" class="mb-2">
                  <div class="text-caption text-medium-emphasis mb-1">检查项</div>
                  <v-table density="compact" class="bg-transparent">
                    <tbody>
                      <tr v-for="(v, k) in qc.checks" :key="k">
                        <td class="text-medium-emphasis" style="width:180px">{{ k }}</td>
                        <td style="font-family:'Roboto Mono',monospace;font-size:12px">{{ typeof v === 'object' ? JSON.stringify(v) : v }}</td>
                      </tr>
                    </tbody>
                  </v-table>
                </div>
                <div v-if="(qc.warnings || []).length" class="text-caption mb-1" style="color:rgb(var(--v-theme-warning))">
                  <div v-for="(w, i) in qc.warnings" :key="'w' + i">· {{ w }}</div>
                </div>
                <div v-if="(qc.errors || []).length" class="text-caption" style="color:rgb(var(--v-theme-error))">
                  <div v-for="(e, i) in qc.errors" :key="'e' + i">· {{ e }}</div>
                </div>
              </v-expansion-panel-text>
            </v-expansion-panel>
          </v-expansion-panels>
        </template>

        <!-- 配置表单 -->
        <v-card v-else class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-cog-refresh</v-icon>新建处理任务
            <span v-if="!form.doc_id" class="text-caption text-error font-weight-regular ml-2">（先上传 / 选择 PDF）</span>
          </v-card-title>
          <v-card-text>
            <v-alert v-if="startError" type="error" variant="tonal" density="compact" class="mb-3" closable
                    @click:close="startError = ''"><b>启动失败：</b>{{ startError }}</v-alert>

            <div class="d-flex ga-2 mb-3 flex-wrap align-center">
              <v-text-field v-model="form.doc_id" label="doc_id" readonly style="max-width:280px"
                            hide-details density="compact" />
              <v-btn size="small" variant="outlined" prepend-icon="mdi-magnify" :loading="analyzing"
                     :disabled="!form.doc_id" @click="analyze">仅分析</v-btn>
              <v-btn size="small" variant="outlined" prepend-icon="mdi-spellcheck"
                     :disabled="!form.doc_id" @click="gotoReview(selected || { doc_id: form.doc_id })">校正页</v-btn>
            </div>
            <div v-if="analyzeRes" class="text-caption text-medium-emphasis mb-3">
              {{ analyzeRes.page_count ?? '?' }} 页 · 类型 {{ analyzeRes.doc_kind || '—' }}
              · 语言 {{ analyzeRes.language || '—' }}
              · 加密 {{ analyzeRes.is_encrypted ? '是' : '否' }}
              · 书签 {{ analyzeRes.bookmarks ?? '—' }}
              <span v-if="analyzeRes.by_kind"> · 分类 {{ JSON.stringify(analyzeRes.by_kind) }}</span>
            </div>

            <v-row dense>
              <v-col cols="12" sm="6">
                <v-select v-model="form.ocr" :items="ocrItems" item-title="title" item-value="value"
                          label="OCR 引擎" prepend-inner-icon="mdi-text-recognition">
                  <template #item="{ item, props: p }">
                    <v-list-item v-bind="p" :disabled="item.raw.disabled">
                      <template #append>
                        <span v-if="item.raw.reason" class="text-caption text-medium-emphasis">{{ item.raw.reason }}</span>
                      </template>
                    </v-list-item>
                  </template>
                </v-select>
              </v-col>
              <v-col cols="12" sm="6">
                <v-combobox v-model="form.ocr_dpi" :items="[150, 200, 300, 400]" :menu-icon="''"
                            label="OCR dpi（72–600，常用 200；扫描页差就提到 300）"
                            prepend-inner-icon="mdi-image-size-select-large" />
              </v-col>
              <v-col cols="12" sm="6">
                <v-combobox v-model="form.ocr_lang" :items="ocrLangItems.map((x) => x.value)"
                            label="RapidOCR 语言" prepend-inner-icon="mdi-translate" />
              </v-col>
              <v-col cols="12" sm="6">
                <v-combobox v-model="form.tesseract_lang" :items="tessLangItems.map((x) => x.value)"
                            label="Tesseract 语言" prepend-inner-icon="mdi-spellcheck" />
              </v-col>
              <v-col cols="12" sm="6">
                <v-select v-model="form.chapters" :items="chapterItems" item-title="title" item-value="value"
                          label="分章方式" prepend-inner-icon="mdi-bookmark-multiple-outline" />
              </v-col>
              <v-col cols="12" sm="6">
                <v-text-field v-model.number="form.chapter_split_chars" type="number"
                              label="按字数强切（0 = 不切）" prepend-inner-icon="mdi-text-box-split" />
              </v-col>
              <v-col cols="12" sm="4">
                <v-text-field v-model="form.title" label="书名（留空 = 用 PDF 元数据）" />
              </v-col>
              <v-col cols="12" sm="4"><v-text-field v-model="form.author" label="作者（可选）" /></v-col>
              <v-col cols="12" sm="4"><v-text-field v-model="form.language" label="语言（可选，如 zh）" /></v-col>
            </v-row>

            <div class="mb-3">
              <div class="text-caption text-medium-emphasis mb-1">运行模式</div>
              <v-btn-toggle v-model="form.mode" mandatory divided color="primary" variant="outlined">
                <v-btn value="auto">自动一路建书</v-btn>
                <v-btn value="review">停下等人工校正</v-btn>
              </v-btn-toggle>
              <div class="text-caption text-medium-emphasis mt-1">
                选「人工校正」时，分章就绪后会停在 <code>awaiting_review</code>，右侧进入校正页逐页确认再导出。
              </div>
            </div>

            <div class="mb-3">
              <div class="text-caption text-medium-emphasis mb-1">输出格式</div>
              <div class="d-flex flex-wrap ga-2">
                <v-chip v-for="f in formatItems" :key="f.value" size="small" variant="outlined"
                        :color="form.formats.includes(f.value) ? 'primary' : undefined"
                        :style="f.disabled ? 'opacity:.45' : 'cursor:pointer'"
                        @click="!f.disabled && (form.formats = form.formats.includes(f.value) ? form.formats.filter((x) => x !== f.value) : [...form.formats, f.value])">
                  <v-icon start size="14">{{ form.formats.includes(f.value) ? 'mdi-check-circle' : 'mdi-circle-outline' }}</v-icon>
                  {{ f.value.toUpperCase() }}
                  <span v-if="f.reason" class="text-caption ml-2" style="opacity:.8">{{ f.reason }}</span>
                </v-chip>
              </div>
              <div v-if="!hasCalibre" class="text-caption mt-1" style="color:rgb(var(--v-theme-warning))">
                未检测到 Calibre：azw3 / mobi 已置灰。装了之后对这份文档点「恢复」即可补出 AZW3。
              </div>
            </div>

            <v-expansion-panels variant="accordion" flat class="mb-3">
              <v-expansion-panel title="文本清洗与断点">
                <v-expansion-panel-text>
                  <div class="d-flex flex-wrap ga-6 mb-2">
                    <v-switch v-model="form.stitch_paragraphs" label="跨块缝合段落" hide-details />
                    <v-switch v-model="form.remove_headers" label="删页眉页脚" hide-details />
                    <v-switch v-model="form.join_lines" label="行内合并" hide-details />
                    <v-switch v-model="form.resume" label="复用 checkpoint / OCR 缓存" hide-details />
                  </div>
                  <v-row dense>
                    <v-col cols="12" sm="4"><v-text-field v-model.number="form.sample_chars" type="number" label="页眉取样字数" /></v-col>
                    <v-col cols="12" sm="4"><v-text-field v-model.number="form.min_header_footer_ratio" type="number" step="0.05" label="页眉重复率阈值" /></v-col>
                    <v-col cols="12" sm="4">
                      <v-select v-model="form.stage" clearable label="只从某阶段重跑"
                                :items="[{ title: '完整流程', value: null }, ...STAGES.map((s) => ({ title: s.label + ' (' + s.key + ')', value: s.key }))]"
                                item-title="title" item-value="value" />
                    </v-col>
                    <v-col cols="12" sm="6"><v-text-field v-model="form.proxy" label="代理（可选）" placeholder="http://127.0.0.1:7890" /></v-col>
                  </v-row>
                </v-expansion-panel-text>
              </v-expansion-panel>

              <v-expansion-panel>
                <template #title>
                  <div class="d-flex align-center ga-2">
                    <span>LLM 校对</span>
                    <v-chip size="x-small" variant="tonal" :color="form.pf_enabled ? 'warning' : 'grey'">
                      {{ form.pf_enabled ? '已开启' : '默认关闭' }}
                    </v-chip>
                  </div>
                </template>
                <v-expansion-panel-text>
                  <v-alert v-if="form.pf_enabled" type="warning" variant="tonal" density="compact" class="mb-3">
                    ⚠ 会用 LLM <b>修改识别出来的文字</b>（只修明显错字，不改写、不润色）。
                    改动一律单独标记为 <code>corrected_by = llm</code>，<b>原文永不覆盖</b>，可随时「回退 LLM 校正」，人工校正不受影响。
                    指向本地 Ollama 时不出网。
                  </v-alert>
                  <div class="mb-2">
                    <v-switch v-model="form.pf_enabled" color="warning" hide-details>
                      <template #label>
                        <span>开启 LLM 校对 <span class="text-caption text-medium-emphasis">（会用 LLM 修改文字，结果单独标记、可一键回退）</span></span>
                      </template>
                    </v-switch>
                  </div>
                  <v-row v-if="form.pf_enabled" dense>
                    <v-col cols="12" sm="4">
                      <v-select v-model="form.pf_backend" :items="proofreadBackends" item-title="title" item-value="value"
                                label="校对后端" />
                    </v-col>
                    <v-col cols="12" sm="4">
                      <v-combobox v-model="form.pf_model" :label="'模型（默认 ' + (info?.proofread?.default_model || 'qwen2.5') + '）'" />
                    </v-col>
                    <v-col cols="12" sm="4">
                      <v-text-field v-model="form.pf_api_base" :label="'API Base（默认 ' + (info?.proofread?.api_base || '本地 Ollama') + '）'" />
                    </v-col>
                    <v-col cols="12" sm="6">
                      <v-text-field v-model="form.pf_api_key" type="password" label="API Key（本地可留空）"
                                    prepend-inner-icon="mdi-key-outline" />
                    </v-col>
                  </v-row>
                </v-expansion-panel-text>
              </v-expansion-panel>
            </v-expansion-panels>

            <v-btn color="primary" size="large" block prepend-icon="mdi-lightning-bolt"
                   :loading="busy" :disabled="!form.doc_id" @click="start">开始处理</v-btn>
            <div class="text-caption text-medium-emphasis mt-2">
              与翻译任务互不阻塞：可以一边跑文档转换，一边跑翻译。
            </div>
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>

    <!-- ============ 日志终端 ============ -->
    <v-card v-if="showConsole">
      <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
        <v-icon start color="primary">mdi-console</v-icon>实时日志
        <span v-if="docTask.recentPages.length" class="text-caption text-medium-emphasis font-weight-regular ml-3">
          最近完成：第 {{ (docTask.recentPages[docTask.recentPages.length - 1].page_number ?? 0) + 1 }} 页
        </span>
        <v-spacer />
        <v-switch v-model="autoScroll" label="自动滚动" hide-details density="compact" class="mr-3" />
        <v-btn variant="text" size="small" @click="clearDocLogs()">清空</v-btn>
      </v-card-title>
      <div ref="logBox" class="log-terminal" style="height:42vh">
        <div v-for="(l, i) in docTask.logs" :key="i" class="tl" :class="l.cls">{{ l.text }}</div>
        <span v-if="active" class="cursor"></span>
        <div v-if="!docTask.logs.length" style="color:#6e7681;padding:8px 0">等待输出…</div>
      </div>
    </v-card>
  </div>
</template>

<style scoped>
.dropzone-over { border-color: rgb(var(--v-theme-primary)) !important; background: rgba(var(--v-theme-primary), 0.06) !important; }
.pulse-dot { animation: pdot 1.4s ease-in-out infinite; }
@keyframes pdot { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
.stage-group { flex-wrap: wrap; }
</style>
