// 模块级共享状态：任务实时数据（SSE + 轮询兜底）、选中书籍、默认表单
import { reactive } from 'vue'
import { api } from './api'

export const task = reactive({
  status: { state: 'idle', done: 0, total: null, pct: null },
  logs: [],          // [{text, cls}]
  history: [],       // sparkline 采样点
  connected: false,
})

export const appState = reactive({
  selectedBook: null,   // 书库选中的书
  selectedToc: null,    // 解析出的目录
  onlyFilelist: '',     // 章节选择结果
  lastPayload: null,    // 最近一次任务参数（供计划页绑定）
})

// 全局轻提示：App.vue 里挂了一个绑定它的 snackbar，任何页面/组件都能 toast()
export const notify = reactive({ show: false, text: '', color: 'success' })
export function toast(text, color = 'success') {
  notify.text = text
  notify.color = color
  notify.show = true
}

function classify(line) {
  if (line.startsWith('[webui]')) return 't-webui'
  if (line.startsWith('[进度]')) return 't-progress'
  if (line.startsWith('[术语]')) return 't-terms'
  if (/error|traceback|exception|failed/i.test(line)) return 't-error'
  if (/skip/i.test(line)) return 't-skip'
  return ''
}

function pushLog(line) {
  task.logs.push({ text: line, cls: classify(line) })
  if (task.logs.length > 1200) task.logs.splice(0, task.logs.length - 1200)
}

let es = null
let pollTimer = null

export function startTaskStream() {
  if (es) return
  es = new EventSource('/api/task/stream')
  es.onopen = () => (task.connected = true)
  es.onerror = () => { task.connected = false }
  es.addEventListener('hello', (e) => { task.status = JSON.parse(e.data) })
  es.addEventListener('log', (e) => pushLog(JSON.parse(e.data).line))
  es.addEventListener('progress', () => { /* 进度以 status 轮询为准，避免抖动 */ })
  es.addEventListener('status', (e) => { task.status = JSON.parse(e.data) })

  // 兜底轮询：SSE 断线或 .bin 更新时仍能拿到精确进度
  pollTimer = setInterval(async () => {
    try {
      task.status = await api.taskStatus()
      task.connected = true
    } catch { task.connected = false }
  }, 2500)
}

export async function hydrateLogs() {
  try {
    const d = await api.taskLogs(500)
    task.logs = d.lines.map((l) => ({ text: l, cls: classify(l) }))
    const h = await api.taskHistory()
    task.history = h.points
  } catch { /* noop */ }
}

export function fmtBytes(n) {
  if (!n && n !== 0) return '—'
  if (n < 1024) return n + ' B'
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB'
  return (n / 1024 / 1024).toFixed(1) + ' MB'
}

export function fmtDuration(sec) {
  if (!sec || sec < 0) return '—'
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = Math.floor(sec % 60)
  return [h, m, s].map((x) => String(x).padStart(2, '0')).join(':')
}

/** 时间戳显示：兼容 epoch 秒（number）与 ISO 字符串两种后端口径 */
export function fmtTs(ts, withTime = true) {
  if (ts == null || ts === '') return '—'
  const d = typeof ts === 'number' ? new Date(ts * (ts > 1e12 ? 1 : 1000)) : new Date(ts)
  if (Number.isNaN(d.getTime())) return String(ts)
  const p = (x) => String(x).padStart(2, '0')
  const day = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
  return withTime ? `${day} ${p(d.getHours())}:${p(d.getMinutes())}` : day
}

/** 剪贴板（老浏览器降级 execCommand）；失败时抛错，由调用方 toast */
export async function copyToClipboard(text) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text)
    return
  }
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  document.execCommand('copy')
  ta.remove()
}

/** 统一错误文案：fetch 抛出的 Error / 任何对象 → 可读字符串 */
export function errorMessage(e) {
  if (!e) return '未知错误'
  return e.message || String(e)
}

/** 防御性掩码：错误文案里若混入形如 sk-xxxx… 的密钥片段一律打码（正常后端不会回显密钥） */
export function scrubSecret(text) {
  return String(text ?? '').replace(/\b(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}\b/g, (m) => m.slice(0, 3) + '-***')
}

export function toastError(prefix, e) {
  toast(`${prefix}：${errorMessage(e)}`, 'error')
}

// ---- 失败归因（与后端 cause 分类一一对应）----
export const CAUSE_META = {
  auth: {
    label: '鉴权失败', icon: 'mdi-key-remove-outline', color: 'error',
    hint: 'API Key 无效或无权限 —— 到「模型设置」核对密钥后重试',
  },
  quota: {
    label: '额度不足', icon: 'mdi-cash-remove', color: 'warning',
    hint: '账户余额 / 配额不足 —— 充值或更换接口后重试',
  },
  network: {
    label: '网络异常', icon: 'mdi-lan-disconnect', color: 'warning',
    hint: '连接超时 / 代理问题 —— 检查网络、代理与 API Base 后重试',
  },
  calibre_missing: {
    label: '缺少 Calibre', icon: 'mdi-book-alert-outline', color: 'warning',
    hint: '格式转换依赖 ebook-convert（Calibre）—— 安装后重启 WebUI',
  },
  dependency: {
    label: '依赖缺失', icon: 'mdi-package-variant-remove', color: 'warning',
    hint: '缺少 Python 依赖 —— 查看运行日志确认模块名并安装',
  },
  crash: {
    label: '进程异常', icon: 'mdi-bug-outline', color: 'error',
    hint: '未识别的异常退出 —— 查看运行日志定位最后的错误行',
  },
}

export const RUN_STATUS_META = {
  running: { label: '运行中', color: 'success', icon: 'mdi-progress-clock' },
  completed: { label: '已完成', color: 'success', icon: 'mdi-check-circle-outline' },
  failed: { label: '失败', color: 'error', icon: 'mdi-alert-circle-outline' },
  stopped: { label: '已停止', color: 'warning', icon: 'mdi-stop-circle-outline' },
}

// ---- 成品格式 ----
export const FORMAT_META = {
  epub: { label: 'EPUB', icon: 'mdi-book-open-variant', color: 'primary' },
  pdf: { label: 'PDF', icon: 'mdi-file-pdf-box', color: 'error' },
  mobi: { label: 'MOBI', icon: 'mdi-tablet-kiosk', color: 'info' },
  azw3: { label: 'AZW3', icon: 'mdi-tablet-kiosk', color: 'info' },
  txt: { label: 'TXT', icon: 'mdi-file-document-outline', color: 'success' },
  srt: { label: 'SRT', icon: 'mdi-subtitles-outline', color: 'info' },
}

export const EXPORT_FORMATS = ['pdf', 'mobi', 'azw3', 'epub', 'txt']

/** 从输出文件名推断格式；run.outputs / api.outputs 都可能缺 format 字段 */
export function formatOf(name, fallback = '') {
  const m = String(name || '').toLowerCase().match(/\.([a-z0-9]+)$/)
  return (m && m[1]) || fallback
}

/** 该书还能导出哪些格式：≠ 正本格式，且尚不存在的格式优先排前 */
export function exportCandidates(canonicalFormat, existingFormats = []) {
  const have = new Set(existingFormats)
  return EXPORT_FORMATS.filter((f) => f !== canonicalFormat && !have.has(f))
}

/** 由源书名得到双语正本文件名 */
export function bilingualNameOf(bookName) {
  return bookName ? bookName.replace(/\.[^.]+$/, '') + '_bilingual.' + (bookName.match(/\.([^.]+)$/)?.[1] || 'epub').toLowerCase() : ''
}

/** api_style 客户端兜底推导（后端未返回 cloud.api_style 时用） */
export function deriveApiStyle(apiBase) {
  return /\/anthropic/i.test(apiBase || '') ? 'anthropic' : 'openai'
}

/** 由已保存配置 + 每次任务的语言选择，组装启动参数（书架快速开始用；密钥不落前端状态） */
export function payloadFromConfig(cfg, opts) {
  const local = cfg.model_source === 'local'
  return {
    book: opts.book,
    model_source: local ? 'local' : 'cloud',
    model_name: local ? '' : (cfg.cloud?.model_name || ''),
    // 掩码哨兵：服务端按存储的云端密钥回落（绝不把明文密钥放在前端状态里）
    api_key: '****',
    api_base: '',
    language: opts.language || 'zh-hans',
    source_language: opts.source_language || 'auto',
    temperature: cfg.temperature ?? 1.0,
    translation_profile: cfg.translation_profile || 'standard',
    max_segment_chars: cfg.max_segment_chars ?? 320,
    single_translate: false,
    translation_first: false,
    glossary: opts.glossary ?? !!cfg.glossary,
    glossary_refresh: false,
    use_context: false,
    translate_tags: 'p',
    translation_style: '',
    prompt: '',
    test: false,
    test_num: 10,
    proxy: '',
    only_filelist: opts.only_filelist || '',
    resume: null,
  }
}
