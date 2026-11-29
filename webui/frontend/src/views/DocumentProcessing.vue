<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import {
  docTask, startDocStream, stopDocStream, setDocTarget, getDocTarget,
  hydrateDocLogs, clearDocLogs, fmtBytes, fmtDuration,
} from '../docstore'
import { appState } from '../store'
import OutputLocationActions from '../components/OutputLocationActions.vue'

const router = useRouter()

const snack = reactive({ show: false, text: '', color: 'success' })
function notify(text, color = 'success') { snack.text = text; snack.color = color; snack.show = true }

// ---- 能力探测 ----
const info = ref(null)
const infoError = ref('')
const infoLoading = ref(false)
async function loadInfo() {
  infoLoading.value = true
  try { info.value = await api.docInfo() } catch (e) { infoError.value = e.message } finally { infoLoading.value = false }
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
  awaiting_review: { color: 'info', text: '暂停 · 待校正' },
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

// ---- 解析路由 / 覆盖率 / 异常：新契约字段，旧后端不返回时整段隐藏 ----
const routeProfile = computed(() => {
  const p = st.value.processing_profile ?? st.value.profile
  return p ? String(p) : ''
})
const parserRoute = computed(() => {
  const p = st.value.parser_route || st.value.parser_backend || st.value.parser
  return p ? String(p) : ''
})
const coveragePct = computed(() => {
  const raw = st.value.text_coverage ?? st.value.coverage
  if (raw == null || raw === '') return null
  const v = Number(raw)
  if (!Number.isFinite(v) || v < 0) return null
  return Math.min(100, Math.round(v <= 1 ? v * 100 : v))
})
const coverageColor = computed(() => (coveragePct.value >= 90 ? 'success' : coveragePct.value >= 60 ? 'warning' : 'error'))
const exceptions = computed(() => {
  const raw = st.value.exceptions ?? st.value.anomalies
  if (raw == null) return null
  if (Array.isArray(raw)) {
    return {
      count: raw.length,
      items: raw.map((x) => (x && typeof x === 'object'
        ? (x.message || x.msg || x.text || x.reason || '')
        : String(x))).filter(Boolean),
    }
  }
  const n = Number(raw)
  if (Number.isFinite(n)) return { count: n, items: [] }
  return { count: 1, items: [String(raw)] }
})
const hasRouteStrip = computed(() =>
  !!(routeProfile.value || parserRoute.value || coveragePct.value != null || exceptions.value || st.value.pages_flagged))

// ---- 失败归因（run_id 体系的 cause 字段，缺省不显示）----
const CAUSE_TEXT = {
  auth: '认证失败 —— 检查模型 API 密钥或登录态',
  quota: '配额 / 余额不足',
  network: '网络连接失败 —— 检查网络或代理设置',
  calibre_missing: '未检测到 Calibre（AZW3 / MOBI 转换需要）',
  dependency: '缺少依赖包，需在服务器环境补装',
  crash: '子进程异常退出',
}
const failCause = computed(() => {
  const c = st.value.cause
  return c ? (CAUSE_TEXT[c] || c) : ''
})
const logPath = computed(() => st.value.log_path || st.value.log_hint || '')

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

// ---- 通用：meta 描述 + info 可用性合并（info 缺字段时全部按可用回退）----
function metaItems(metaList, rawList) {
  const rawMap = new Map()
  const rawOrder = []
  if (Array.isArray(rawList)) {
    for (const x of rawList) {
      const v = x && typeof x === 'object' ? String(x.value ?? x.name ?? x.id ?? x.code ?? '') : String(x)
      if (!v || rawMap.has(v)) continue
      rawMap.set(v, x && typeof x === 'object' ? x : { value: v })
      rawOrder.push(v)
    }
  }
  const out = []
  const seen = new Set()
  for (const m of metaList) {
    const r = rawMap.get(m.value)
    seen.add(m.value)
    const unavailable = !!r && (r.available === false || r.disabled === true)
    out.push({
      ...m,
      title: (r && (r.title || r.label)) || m.title,
      desc: (r && (r.desc || r.description)) || m.desc || '',
      disabled: unavailable,
      reason: unavailable ? (r.reason || r.note || '当前环境不可用') : '',
    })
  }
  for (const v of rawOrder) {
    if (seen.has(v)) continue
    const r = rawMap.get(v)
    out.push({
      value: v, title: r.title || r.label || v, desc: r.desc || r.description || '', icon: '',
      disabled: r.available === false || r.disabled === true, reason: r.reason || r.note || '',
    })
  }
  return out
}

// ---- 处理预设（processing_profile）----
const PROFILES_META = [
  { value: 'auto', title: '自动识别', icon: 'mdi-auto-fix', desc: '按文档类型智能选择解析与识别路径 —— 一键流程的默认选择' },
  { value: 'text', title: '文字层直取', icon: 'mdi-text-box-check-outline', desc: 'PDF 自带文字层时直接抽取并重排，速度最快' },
  { value: 'layout', title: '版面保真', icon: 'mdi-view-dashboard-outline', desc: '多栏 / 脚注 / 图注等复杂排版，优先保证阅读顺序' },
  { value: 'scan', title: '扫描件 OCR', icon: 'mdi-image-outline', desc: '整页图像识别，适合扫描版与图片型 PDF' },
]
const profileItems = computed(() => metaItems(PROFILES_META, info.value?.profiles))

// ---- 解析器 / 视觉策略（高级设置）----
const PARSERS_META = [
  { value: 'auto', title: '自动路由', desc: '由后端按预设与文档类型选择' },
  { value: 'pymupdf4llm', title: 'PyMuPDF4LLM', desc: '轻量快速，文字层 PDF 首选' },
  { value: 'docling', title: 'Docling', desc: 'AI 版面分析，复杂版面更准（需安装）' },
  { value: 'legacy', title: 'Legacy 逐页管线', desc: '旧版管线，兜底可用' },
]
const VISUALS_META = [
  { value: 'ignore', title: '忽略图像', desc: '纯文本抽取重排，速度最快' },
  { value: 'images', title: '保留插图页', desc: '登记含插图的页；仅当该页渲染图已生成时，EPUB 才在页界嵌入整页渲染图，未生成的页只记录并安全跳过（警告、不失败）。不抽取 PDF 内原图' },
  { value: 'structured', title: '结构化视觉', desc: '同「保留插图页」的嵌入 / 跳过规则，另把整页扫描页纳入（无正文的扫描页落入图像附录）；图像区域计数进解析报告，较慢。同样不抽取 PDF 内原图' },
]
// ★ 解析器可选值白名单：ocr 是 OCR 引擎能力，不是 parser_backend —— 即使旧后端
//   /info 的 parsers 里混入也不显示（后端已过滤，这里是前端侧双保险）
const PARSER_ALLOWED = ['auto', 'pymupdf4llm', 'docling', 'legacy']
const parserItems = computed(() =>
  metaItems(PARSERS_META, info.value?.parsers).filter((x) => PARSER_ALLOWED.includes(x.value)))
const visualItems = computed(() => metaItems(VISUALS_META, info.value?.visual_modes))
const parserDesc = computed(() => parserItems.value.find((x) => x.value === form.parser)?.desc || '')
const visualDesc = computed(() => visualItems.value.find((x) => x.value === form.visual)?.desc || '')

// 所选项不可用 / 不存在时回退到默认值（旧后端 info 缺字段不会触发）
function ensureValid(items, current, fallback) {
  const hit = items.find((x) => x.value === current)
  if (hit && !hit.disabled) return current
  const fb = items.find((x) => x.value === fallback && !x.disabled)
  return (fb || items.find((x) => !x.disabled) || {}).value || fallback
}
watch(profileItems, (v) => { form.profile = ensureValid(v, form.profile, 'auto') })
watch(parserItems, (v) => { form.parser = ensureValid(v, form.parser, 'auto') })
watch(visualItems, (v) => { form.visual = ensureValid(v, form.visual, 'ignore') })

// ---- 输出格式 ----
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

// ---- 表单 ----
const form = reactive({
  doc_id: '',
  title: '', author: '', language: '',
  profile: 'auto', parser: 'auto', visual: 'ignore',
  ocr: 'auto', ocr_lang: 'chinese+english', tesseract_lang: 'chi_sim+eng', ocr_dpi: 200,
  chapters: 'auto', chapter_split_chars: 0,
  stage: null, resume: true,
  formats: ['epub', 'azw3'],
  stitch_paragraphs: true, remove_headers: true, join_lines: true,
  sample_chars: 60, min_header_footer_ratio: 0.6,
  proxy: '',
})

// info 到达：Calibre 缺失 → 只保留 EPUB/TXT
watch(info, (i) => {
  if (i && i.calibre === false) {
    form.formats = form.formats.filter((f) => f !== 'azw3' && f !== 'mobi')
    if (!form.formats.length) form.formats = ['epub']
  }
}, { immediate: true })

const activeProfile = computed(() => profileItems.value.find((x) => x.value === form.profile) || { title: form.profile })
const formatsHint = computed(() => (form.formats.length ? `并产出 ${form.formats.map((f) => f.toUpperCase()).join(' + ')}` : ''))

// 一键流程示意：PDF → 智能分析 → EPUB → AZW3 → 翻译书库
const PIPELINE = [
  { key: 'pdf', icon: 'mdi-file-pdf-box', label: 'PDF' },
  { key: 'analyze', icon: 'mdi-auto-fix', label: '智能分析' },
  { key: 'epub', icon: 'mdi-book-open-variant', label: '可重排 EPUB' },
  { key: 'azw3', icon: 'mdi-book', label: 'AZW3' },
  { key: 'lib', icon: 'mdi-translate', label: '送入翻译书库' },
]

function startBody() {
  const nullIfEmpty = (v) => (v === '' || v == null ? null : v)
  return {
    doc_id: form.doc_id,
    formats: form.formats.length ? form.formats : ['epub'],
    processing_profile: form.profile,
    parser_backend: form.parser,
    visual_mode: form.visual,
    title: nullIfEmpty(form.title),
    author: nullIfEmpty(form.author),
    language: nullIfEmpty(form.language),
    ocr: form.ocr,
    ocr_lang: form.ocr_lang,
    tesseract_lang: form.tesseract_lang,
    ocr_dpi: Number(form.ocr_dpi) || 200,
    chapters: form.chapters,
    chapter_split_chars: Number(form.chapter_split_chars) || 0,
    mode: 'auto',
    resume: !!form.resume,
    stage: form.stage || null,
    stitch_paragraphs: !!form.stitch_paragraphs,
    remove_headers: !!form.remove_headers,
    join_lines: !!form.join_lines,
    sample_chars: Number(form.sample_chars) || 60,
    min_header_footer_ratio: Number(form.min_header_footer_ratio) || 0.6,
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
    startError.value = e.cause ? `${e.message}（${CAUSE_TEXT[e.cause] || e.cause}）` : e.message
  } finally { busy.value = false }
}
function retry() {
  if (!form.doc_id && st.value.doc_id) form.doc_id = st.value.doc_id
  start()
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
const hasEpub = computed(() => outputs.value.some((o) => o.format === 'epub'))
const FORMAT_ICON = { epub: 'mdi-book-open-variant', azw3: 'mdi-book', mobi: 'mdi-book', txt: 'mdi-file-document-outline' }
function outTime(o) {
  const ts = o?.created_at || o?.mtime
    || (st.value.doc_id === selectedId.value ? st.value.finished_at : null)
    || selected.value?.updated_at
  return fmtDate(ts)
}

const sendingLib = ref(false)
const libPct = ref(0)
async function sendToLibrary() {
  const id = selectedId.value
  if (!id || !hasEpub.value) return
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

    <!-- 页眉 -->
    <header class="page-head">
      <div style="min-width:0">
        <div class="eyebrow">工作台 · 文档</div>
        <h1 class="page-title">文档处理</h1>
        <p class="page-lede">上传 PDF → 智能分析 → 可重排 EPUB → AZW3 → 一键送入翻译书库；与翻译任务互不阻塞。</p>
      </div>
    </header>

    <!-- ============ 能力条 ============ -->
    <v-card class="mb-4">
      <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
        <v-icon start color="primary">mdi-puzzle-outline</v-icon>环境能力
        <v-spacer />
        <v-btn variant="text" size="small" prepend-icon="mdi-refresh" :loading="infoLoading" @click="loadInfo">重新探测</v-btn>
      </v-card-title>
      <v-card-text class="pt-0">
        <v-alert v-if="infoError" type="warning" variant="tonal" density="compact" class="mb-2">
          能力探测失败（后端 /api/doc/info 未就绪？）：{{ infoError }}
        </v-alert>
        <div v-else-if="!info" class="text-caption text-medium-emphasis">正在探测…</div>
        <div v-else class="d-flex flex-wrap ga-2 align-center">
          <v-chip v-if="info.pymupdf !== undefined" size="small" variant="tonal" :color="info.pymupdf ? 'success' : 'error'"
                  prepend-icon="mdi-file-pdf-box">
            PyMuPDF {{ info.pymupdf_version || (info.pymupdf ? 'ok' : '缺失') }}
          </v-chip>
          <v-chip v-if="info.rapidocr !== undefined" size="small" variant="tonal"
                  :color="info.rapidocr && info.onnxruntime ? 'success' : 'warning'">RapidOCR</v-chip>
          <v-chip v-if="info.tesseract !== undefined" size="small" variant="tonal" :color="info.tesseract ? 'success' : 'grey'">Tesseract</v-chip>
          <v-chip v-if="info.calibre !== undefined" size="small" variant="tonal" :color="info.calibre ? 'success' : 'warning'"
                  prepend-icon="mdi-book-open-variant">
            Calibre {{ info.calibre ? (info.calibre_version || 'ok') : '未检测到（仅产出 EPUB）' }}
          </v-chip>
          <v-chip v-if="info.ebooklib !== undefined" size="small" variant="tonal" :color="info.ebooklib ? 'success' : 'error'">ebooklib</v-chip>
          <v-chip v-if="info.pillow !== undefined" size="small" variant="tonal" :color="info.pillow ? 'success' : 'grey'">Pillow</v-chip>
          <v-chip v-if="info.openai_sdk !== undefined" size="small" variant="tonal" :color="info.openai_sdk ? 'success' : 'grey'">OpenAI SDK</v-chip>
          <v-chip v-if="info.ollama_reachable !== undefined" size="small" variant="tonal" :color="info.ollama_reachable ? 'success' : 'grey'"
                  prepend-icon="mdi-creation-outline">Ollama {{ info.ollama_reachable ? '可达' : '不可达' }}</v-chip>
          <v-chip size="small" variant="outlined">上传上限 {{ maxMb }} MB</v-chip>
          <v-chip v-if="info.doc_root" size="small" variant="outlined" class="doc-root-chip" :title="info.doc_root">
            <span class="mono doc-root-path">{{ info.doc_root }}</span>
          </v-chip>
        </div>
      </v-card-text>
    </v-card>

    <v-row>
      <!-- ============ 左：上传 + 文档列表 + 产物下载 ============ -->
      <v-col cols="12" lg="5">
        <v-sheet
          :class="{ 'dropzone-over': dragOver }" rounded="lg"
          class="d-flex align-center justify-center pa-6 mb-3"
          style="border:1.5px dashed rgba(var(--v-border-color), .6); background:transparent; cursor:pointer"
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

        <v-card class="mb-3">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-clipboard-list-outline</v-icon>文档列表
            <span class="text-caption text-medium-emphasis font-weight-regular ml-2">{{ docs.length }} 份</span>
          </v-card-title>
          <v-card-text class="pa-0 pb-2" style="max-height:44vh;overflow-y:auto">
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
                <v-list-item-subtitle class="text-caption text-truncate">
                  {{ d.page_count ?? '?' }} 页 · {{ KIND_LABEL[d.doc_kind] || d.doc_kind || '未分析' }}
                  · {{ fmtDate(d.updated_at || d.created_at) }}
                  <span v-if="d.job_count"> · {{ d.job_count }} 次任务</span>
                </v-list-item-subtitle>
                <template #append>
                  <div class="d-flex align-center ga-1 flex-column">
                    <v-chip size="x-small" :color="meta(d.state).color" variant="tonal">{{ meta(d.state).text }}</v-chip>
                    <div class="d-flex ga-1">
                      <v-tooltip v-if="d.state === 'awaiting_review'" text="打开校正页（该任务以校正模式运行）" location="top">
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
        </v-card>

        <!-- ============ 产物与下载 ============ -->
        <v-card>
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-package-variant-closed</v-icon>产物与下载
          </v-card-title>
          <v-card-text v-if="!selectedId" class="text-caption text-medium-emphasis">
            在上方选择一份文档后，EPUB / AZW3 产物会显示在这里。
          </v-card-text>
          <v-card-text v-else-if="!outputs.length" class="text-caption text-medium-emphasis">
            还没有产物 —— 处理完成后，EPUB / AZW3 会出现在这里（源 PDF 始终保留）。
          </v-card-text>
          <v-card-text v-else class="pt-2">
            <div v-for="o in outputs" :key="o.format" class="out-row d-flex align-center mb-2">
              <v-icon size="22" color="primary" class="mr-3">{{ FORMAT_ICON[o.format] || 'mdi-file-outline' }}</v-icon>
              <div style="min-width:0">
                <div class="text-body-2 font-weight-bold">{{ o.format.toUpperCase() }}</div>
                <div class="text-caption text-medium-emphasis">
                  {{ fmtBytes(o.size) }}<span v-if="outTime(o) !== '—'"> · 生成于 {{ outTime(o) }}</span>
                </div>
              </div>
              <v-spacer />
              <v-btn size="small" variant="outlined" color="primary" :href="api.docDownloadUrl(selectedId, o.format)"
                     prepend-icon="mdi-download">下载</v-btn>
            </div>

            <v-btn block color="success" class="mt-1" :disabled="!hasEpub" :loading="sendingLib"
                   prepend-icon="mdi-book-arrow-right" @click="sendToLibrary">
              送到翻译书库{{ hasEpub ? '' : '（需 EPUB）' }}
            </v-btn>
            <v-progress-linear v-if="sendingLib" :model-value="libPct * 100" color="success" height="4" rounded class="mt-2" />
            <OutputLocationActions kind="doc" :doc-id="selectedId" :fmt="outputs[0]?.format || 'epub'" class="mt-2" />
            <div class="text-caption text-medium-emphasis mt-2">
              原始 EPUB 与源 PDF 永久保留在输出目录；AZW3 由 EPUB 转换而来，装好 Calibre 后可随时补出。
            </div>
          </v-card-text>
        </v-card>
      </v-col>

      <!-- ============ 右：运行控制台 / 任务配置 ============ -->
      <v-col cols="12" lg="7">
        <template v-if="showConsole">
          <!-- 运行控制台 -->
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
                <span class="mono">
                  {{ st.done ?? 0 }} / {{ st.total ?? '—' }}
                  <span v-if="st.stage"> · {{ st.stage }}</span>
                </span>
                <span>{{ st.resume_used ? '断点续跑' : '全新任务' }}</span>
              </div>

              <v-divider class="my-4" />
              <v-row no-gutters class="mb-3">
                <v-col cols="6" sm="3"><div class="text-h6 font-weight-bold">{{ st.rate != null ? Number(st.rate).toFixed(2) : '—' }}</div><div class="text-caption text-medium-emphasis">页 / 秒</div></v-col>
                <v-col cols="6" sm="3"><div class="text-h6 font-weight-bold mono">{{ st.eta || '—' }}</div><div class="text-caption text-medium-emphasis">预计剩余</div></v-col>
                <v-col cols="6" sm="3"><div class="text-h6 font-weight-bold mono">{{ elapsed }}</div><div class="text-caption text-medium-emphasis">已用时</div></v-col>
                <v-col cols="6" sm="3"><div class="text-h6 font-weight-bold mono">PID {{ st.pid ?? '—' }}</div><div class="text-caption text-medium-emphasis">子进程</div></v-col>
              </v-row>

              <!-- 解析路由 / 文本覆盖率 / 异常：新契约字段，旧后端下整段不渲染 -->
              <div v-if="hasRouteStrip" class="d-flex flex-wrap ga-2 align-center justify-center mb-3">
                <v-chip v-if="routeProfile" size="small" variant="tonal" color="primary" prepend-icon="mdi-shape-outline">
                  预设 {{ routeProfile }}
                </v-chip>
                <v-chip v-if="parserRoute" size="small" variant="tonal" color="info" prepend-icon="mdi-route">
                  解析 {{ parserRoute }}
                </v-chip>
                <v-chip v-if="coveragePct != null" size="small" variant="tonal" :color="coverageColor"
                        prepend-icon="mdi-text-box-check-outline">文本覆盖 {{ coveragePct }}%</v-chip>
                <v-chip v-if="exceptions" size="small" variant="tonal" :color="exceptions.count ? 'warning' : 'success'"
                        prepend-icon="mdi-alert-circle-outline">异常 {{ exceptions.count }} 条</v-chip>
                <v-chip v-if="st.pages_flagged" size="small" variant="tonal" color="warning" prepend-icon="mdi-flag-outline">
                  需复查 {{ st.pages_flagged }} 页
                </v-chip>
              </div>
              <div v-if="exceptions && exceptions.items.length"
                   class="text-caption mb-2 pa-2 warn-list" style="max-height:110px;overflow-y:auto">
                <div v-for="(x, i) in exceptions.items" :key="i" class="mb-1">· {{ x }}</div>
              </div>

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

          <!-- 失败：易懂原因 + 日志位置 + 可执行重试 -->
          <v-alert v-else-if="st.state === 'failed'" type="error" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">任务失败（exit {{ st.exit_code ?? '—' }}）</div>
            <div class="text-caption mb-1">{{ st.msg || st.error_summary || '未知错误，详见运行日志。' }}</div>
            <div v-if="failCause" class="text-caption mb-1"><b>可能原因：</b>{{ failCause }}</div>
            <div v-if="logPath" class="text-caption mb-2 mono" style="word-break:break-all">日志文件：{{ logPath }}</div>
            <div v-if="!logPath" class="text-caption mb-2">完整输出见下方「实时日志」终端。</div>
            <div class="d-flex ga-2 flex-wrap">
              <v-btn color="primary" size="small" prepend-icon="mdi-refresh" @click="retry">重新处理</v-btn>
              <v-btn variant="outlined" size="small" prepend-icon="mdi-play-speed" @click="resume(selected)">从断点恢复</v-btn>
            </div>
          </v-alert>

          <!-- awaiting_review：仅该校正模式的旧任务会出现，提供上下文入口 -->
          <v-alert v-else-if="st.state === 'awaiting_review'" type="info" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">分章已就绪，任务停在校正模式</div>
            <div class="text-caption mb-2">这是以「人工校正」模式运行的任务：可进入校正页逐页确认后导出；也可以直接「恢复」跳过校正继续建书。</div>
            <div class="d-flex ga-2 flex-wrap">
              <v-btn color="primary" size="small" variant="text" prepend-icon="mdi-spellcheck" @click="gotoReview(selected)">打开校正页</v-btn>
              <v-btn variant="outlined" size="small" prepend-icon="mdi-play-speed" @click="resume(selected)">跳过校正继续建书</v-btn>
            </div>
          </v-alert>

          <v-alert v-else-if="st.state === 'completed'" type="success" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">处理完成</div>
            <div class="text-caption mb-2">
              {{ (st.outputs || []).map((o) => o.format).join(' / ').toUpperCase() || 'EPUB' }} · 用时 {{ elapsed }}
              —— 产物已列入左侧「产物与下载」。
            </div>
            <div class="d-flex ga-2 flex-wrap">
              <v-btn :href="api.docDownloadUrl(st.doc_id, 'epub')" color="success" size="small" prepend-icon="mdi-download">下载 EPUB</v-btn>
              <v-btn color="success" size="small" variant="outlined" prepend-icon="mdi-book-arrow-right"
                     :disabled="!hasEpub" @click="sendToLibrary">送到翻译书库</v-btn>
            </div>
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

          <!-- 质量报告 -->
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
                        <td class="mono" style="font-size:12px">{{ typeof v === 'object' ? JSON.stringify(v) : v }}</td>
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

        <!-- ============ 配置：一键自动处理 + 预设 + 高级设置 ============ -->
        <v-card v-else class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-lightning-bolt-circle</v-icon>新建处理任务
            <span v-if="!form.doc_id" class="text-caption text-error font-weight-regular ml-2">（先上传 / 选择 PDF）</span>
          </v-card-title>
          <v-card-text>
            <v-alert v-if="startError" type="error" variant="tonal" density="compact" class="mb-3" closable
                    @click:close="startError = ''">
              <b>启动失败：</b>{{ startError }}
            </v-alert>

            <div class="d-flex ga-2 mb-3 flex-wrap align-center">
              <v-text-field v-model="form.doc_id" label="doc_id" readonly style="max-width:280px"
                            hide-details density="compact" />
              <v-btn size="small" variant="outlined" prepend-icon="mdi-magnify" :loading="analyzing"
                     :disabled="!form.doc_id" @click="analyze">仅分析</v-btn>
            </div>
            <div v-if="analyzeRes" class="text-caption text-medium-emphasis mb-3">
              {{ analyzeRes.page_count ?? '?' }} 页 · 类型 {{ analyzeRes.doc_kind || '—' }}
              · 语言 {{ analyzeRes.language || '—' }}
              · 加密 {{ analyzeRes.is_encrypted ? '是' : '否' }}
              · 书签 {{ analyzeRes.bookmarks ?? '—' }}
              <span v-if="analyzeRes.by_kind"> · 分类 {{ JSON.stringify(analyzeRes.by_kind) }}</span>
            </div>

            <!-- 一键流程示意 -->
            <div class="pipe d-flex align-center flex-wrap ga-1 pa-3 mb-4">
              <template v-for="(s, i) in PIPELINE" :key="s.key">
                <v-icon v-if="i" size="16" class="pipe-arrow">mdi-chevron-right</v-icon>
                <div class="pipe-step" :class="{ 'pipe-dim': s.key === 'azw3' && !hasCalibre }">
                  <v-icon size="17" :color="s.key === 'lib' ? 'success' : 'primary'">{{ s.icon }}</v-icon>
                  <span>{{ s.label }}</span>
                  <v-tooltip v-if="s.key === 'azw3' && !hasCalibre" activator="parent"
                             text="未检测到 Calibre —— 本次将仅产出 EPUB" location="bottom" />
                </div>
              </template>
            </div>

            <!-- 处理预设 -->
            <div class="section-label mb-2">处理预设</div>
            <v-row dense class="mb-1">
              <v-col v-for="p in profileItems" :key="p.value" cols="12" sm="6">
                <v-sheet
                  rounded="lg" class="preset-card pa-3"
                  :class="{ 'preset-active': form.profile === p.value, 'preset-disabled': p.disabled }"
                  @click="!p.disabled && (form.profile = p.value)"
                >
                  <div class="d-flex align-center ga-2">
                    <v-icon size="20" :color="form.profile === p.value ? 'primary' : undefined">{{ p.icon || 'mdi-circle-outline' }}</v-icon>
                    <span class="text-body-2 font-weight-bold">{{ p.title }}</span>
                    <v-chip v-if="p.value === 'auto'" size="x-small" variant="tonal" color="primary">默认</v-chip>
                    <v-spacer />
                    <v-icon v-if="form.profile === p.value" size="18" color="primary">mdi-check-circle</v-icon>
                  </div>
                  <div class="text-caption text-medium-emphasis mt-1">{{ p.desc }}</div>
                  <div v-if="p.reason" class="text-caption mt-1" style="color:rgb(var(--v-theme-warning))">{{ p.reason }}</div>
                </v-sheet>
              </v-col>
            </v-row>

            <!-- 输出格式 -->
            <div class="section-label mt-4 mb-2">输出格式</div>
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
            <div v-if="!hasCalibre" class="text-caption mt-2" style="color:rgb(var(--v-theme-warning))">
              未检测到 Calibre：AZW3 / MOBI 已置灰，本次只产出 EPUB。安装后对这份文档点「恢复」即可补出 AZW3。
            </div>

            <v-btn color="primary" size="large" block prepend-icon="mdi-lightning-bolt"
                   class="mt-4" :loading="busy" :disabled="!form.doc_id" @click="start">
              {{ form.doc_id ? '一键开始处理' : '先在左侧选择一份 PDF' }}
            </v-btn>
            <div v-if="form.doc_id" class="text-caption text-medium-emphasis mt-2 text-center">
              将按「{{ activeProfile.title }}」预设处理{{ formatsHint ? '，' + formatsHint : '' }}；完成后可在下方实时日志与左侧下载区跟进。
            </div>

            <!-- 高级设置 -->
            <v-expansion-panels variant="accordion" flat multiple class="mt-4">
              <v-expansion-panel>
                <template #title>
                  <div class="d-flex align-center ga-2">
                    <v-icon size="18">mdi-cog-outline</v-icon>
                    <span class="font-weight-bold">解析器与视觉策略</span>
                    <v-chip size="x-small" variant="tonal" color="grey">{{ form.parser }} · {{ form.visual }}</v-chip>
                  </div>
                </template>
                <v-expansion-panel-text>
                  <v-row dense>
                    <v-col cols="12" sm="6">
                      <v-select v-model="form.parser" :items="parserItems" item-title="title" item-value="value"
                                label="解析器" prepend-inner-icon="mdi-file-pdf-box">
                        <template #item="{ item, props: p }">
                          <v-list-item v-bind="p" :disabled="item.raw.disabled">
                            <template #append>
                              <span v-if="item.raw.reason" class="text-caption text-medium-emphasis">{{ item.raw.reason }}</span>
                            </template>
                          </v-list-item>
                        </template>
                      </v-select>
                      <div class="text-caption text-medium-emphasis mt-1">{{ parserDesc }}</div>
                    </v-col>
                    <v-col cols="12" sm="6">
                      <v-select v-model="form.visual" :items="visualItems" item-title="title" item-value="value"
                                label="视觉策略" prepend-inner-icon="mdi-image-multiple-outline">
                        <template #item="{ item, props: p }">
                          <v-list-item v-bind="p" :disabled="item.raw.disabled">
                            <template #append>
                              <span v-if="item.raw.reason" class="text-caption text-medium-emphasis">{{ item.raw.reason }}</span>
                            </template>
                          </v-list-item>
                        </template>
                      </v-select>
                      <div class="text-caption text-medium-emphasis mt-1">{{ visualDesc }}</div>
                    </v-col>
                  </v-row>
                </v-expansion-panel-text>
              </v-expansion-panel>

              <v-expansion-panel>
                <template #title>
                  <div class="d-flex align-center ga-2">
                    <v-icon size="18">mdi-text-recognition</v-icon>
                    <span class="font-weight-bold">OCR 与识别</span>
                    <v-chip size="x-small" variant="tonal" color="grey">{{ form.ocr }} · {{ form.ocr_dpi }} dpi</v-chip>
                  </div>
                </template>
                <v-expansion-panel-text>
                  <div class="text-caption text-medium-emphasis mb-2">
                    扫描件预设会整页 OCR；文字层良好的 PDF 一般无需改动。「off」可强制跳过 OCR。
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
                  </v-row>
                </v-expansion-panel-text>
              </v-expansion-panel>

              <v-expansion-panel title="章节与元数据">
                <v-expansion-panel-text>
                  <v-row dense>
                    <v-col cols="12" sm="6">
                      <v-select v-model="form.chapters" :items="chapterItems" item-title="title" item-value="value"
                                label="分章方式" prepend-inner-icon="mdi-bookmark-multiple-outline" />
                    </v-col>
                    <v-col cols="12" sm="6">
                      <v-text-field v-model.number="form.chapter_split_chars" type="number"
                                    label="按字数强切（0 = 不切）" prepend-inner-icon="mdi-text-box-split" />
                    </v-col>
                    <v-col cols="12" sm="4"><v-text-field v-model="form.title" label="书名（留空 = 用 PDF 元数据）" /></v-col>
                    <v-col cols="12" sm="4"><v-text-field v-model="form.author" label="作者（可选）" /></v-col>
                    <v-col cols="12" sm="4"><v-text-field v-model="form.language" label="语言（可选，如 zh）" /></v-col>
                  </v-row>
                </v-expansion-panel-text>
              </v-expansion-panel>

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

            </v-expansion-panels>

            <div class="text-caption text-medium-emphasis mt-3">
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
.stage-group { flex-wrap: wrap; }

/* 一键流程示意条 */
.pipe {
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--paper-sunken);
  row-gap: 8px;
}
.pipe-step {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--paper-card);
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
}
.pipe-arrow { opacity: 0.55; flex: none; }
.pipe-dim { opacity: 0.5; }

/* 处理预设卡片 */
.preset-card {
  border: 1px solid var(--line);
  background: var(--paper-card);
  cursor: pointer;
  height: 100%;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
}
.preset-card:hover { border-color: var(--line-strong); box-shadow: var(--shadow-soft); }
.preset-card.preset-active {
  border-color: var(--accent);
  background: linear-gradient(0deg, var(--accent-soft), var(--accent-soft)), var(--paper-card);
  box-shadow: 0 0 0 1.5px var(--accent), var(--shadow-soft);
}
.preset-card.preset-disabled { opacity: 0.55; cursor: not-allowed; }

.section-label {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.22em;
  color: var(--ink-soft);
}

/* 产物行：格式徽标 + 元信息 + 下载 */
.out-row {
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--paper-sunken);
  min-width: 0;
}

/* 异常列表底色 */
.warn-list {
  border: 1px solid rgba(var(--v-theme-warning), 0.35);
  border-radius: 8px;
  background: rgba(var(--v-theme-warning), 0.07);
  text-align: left;
}

/* doc_root 长路径 chip：任何视口都收在卡片内，省略号截断，title 保留全量内容 */
.doc-root-chip { max-width: min(420px, 100%); }
.doc-root-chip :deep(.v-chip__content) { min-width: 0; max-width: 100%; }
.doc-root-path {
  display: block;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
