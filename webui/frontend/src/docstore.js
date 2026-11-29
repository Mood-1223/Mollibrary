// ============================================================================
// 文档处理任务 store —— 与翻译任务的 store.js#task 完全独立（禁止交叉污染）。
// 数据源：SSE `/api/doc/stream`（由 DocumentProcessing.vue 挂载时 startDocStream、
// 卸载时 stopDocStream，避免不看文档页的人也白开一条 SSE）+ 2500ms 状态轮询兜底。
// ============================================================================
import { reactive } from 'vue'
import { api } from './api'

export const docTask = reactive({
  // 状态对象（契约：GET /api/doc/status 同形）；给缺省字段，模板可放心读
  status: {
    state: 'idle', doc_id: null, title: null, pid: null,
    stage: null, stage_index: null, stage_total: null,
    done: 0, total: null, pct: null, rate: null, eta: null, msg: null,
    started_at: null, finished_at: null, exit_code: null,
    stop_requested: false, resume_used: false,
    outputs: [], pages_flagged: null, warnings: [], speed: null,
    // 新契约可选字段：旧后端不返回时保持 null，UI 据此隐藏对应区块
    run_id: null, processing_profile: null, profile: null,
    parser_route: null, parser_backend: null, parser: null,
    text_coverage: null, coverage: null, exceptions: null, anomalies: null,
    error_summary: null, cause: null, log_path: null, log_hint: null,
  },
  logs: [],        // [{text, cls}] —— cls 复用 globals.css 的 t-* 类
  history: [],     // sparkline 采样点 [{t, pct}]，上限 240
  recentPages: [], // SSE `page` 事件缓存的「刚完成的页」（最近 8 条）
  qc: null,        // SSE `qc` 事件的 report
  connected: false,
})

// 当前追踪的文档任务目标（由视图 setDocTarget 设置；没有目标就不轮询）
let currentDocId = null
export function setDocTarget(docId) { currentDocId = docId || null }
export function getDocTarget() { return currentDocId }

// 「需要持续刷新」的状态；终态（completed/failed/stopped/idle）停止轮询省电
const ACTIVE_STATES = ['running', 'stopping', 'building', 'awaiting_review']

export function applyDocStatus(obj) {
  if (obj && typeof obj === 'object') docTask.status = obj
}

// App.vue 侧边 chip 用：从状态对象安全取 pct（null/字符串一律归 0）
export function docPct(status) {
  const v = Number(status?.pct)
  return Number.isFinite(v) ? v : 0
}

// ---- 日志着色：复用 globals.css 既有类名（t-webui / t-progress / t-error / t-skip）----
export function classifyDocLine(text, level) {
  const t = String(text ?? '')
  if (level === 'warn') return 't-skip'
  if (level === 'error') return 't-error'
  if (t.startsWith('[webui]')) return 't-webui'
  if (t.startsWith('[进度]')) return 't-progress'
  if (/[Ee]rror|traceback|exception|[Ff]ailed|失败/.test(t)) return 't-error'
  if (/[Ss]kip|跳过/.test(t)) return 't-skip'
  return ''
}

function pushLog(text, level) {
  docTask.logs.push({ text: String(text ?? ''), cls: classifyDocLine(text, level) })
  if (docTask.logs.length > 1200) docTask.logs.splice(0, docTask.logs.length - 1200)
}

// ---- sparkline 采样：progress 事件比 status 轮询密，但要节流防刷爆 ----
let lastSampleAt = 0
function sampleProgress(pct) {
  const now = Date.now()
  if (now - lastSampleAt < 700) return
  lastSampleAt = now
  const v = Number(pct)
  docTask.history.push({ t: now, pct: Number.isFinite(v) ? v : Number(docTask.status?.pct) || 0 })
  if (docTask.history.length > 240) docTask.history.splice(0, docTask.history.length - 240)
}

function parseEventData(e) {
  try { return JSON.parse(e.data) } catch { return null }
}

let es = null
let pollTimer = null

export function startDocStream() {
  if (es) return
  es = new EventSource('/api/doc/stream')
  es.onopen = () => { docTask.connected = true }
  es.onerror = () => { docTask.connected = false }

  es.addEventListener('hello', (e) => { const d = parseEventData(e); if (d) applyDocStatus(d) })
  es.addEventListener('status', (e) => {
    const d = parseEventData(e)
    if (d) { applyDocStatus(d); if (ACTIVE_STATES.includes(d.state)) sampleProgress(d.pct) }
  })
  // ★ log 事件文本键是 text（契约），带 level
  es.addEventListener('log', (e) => { const d = parseEventData(e); if (d) pushLog(d.text, d.level) })

  // ★ 取舍说明（与 store.js 同思路）：progress 事件**不覆盖 status**——
  //   文档任务的 pct 以 status 事件 / 轮询为准，避免高频 progress 抖动进度条；
  //   但把 progress.pct 喂给 sparkline 采样点，让曲线比 2.5s 轮询更细腻。
  es.addEventListener('progress', (e) => { const d = parseEventData(e); if (d) sampleProgress(d.pct) })

  // page 事件：用于「刚完成的页」提示（日志行 + recentPages 缓存），不改 status
  es.addEventListener('page', (e) => {
    const d = parseEventData(e)
    if (!d) return
    const pn = Number.isFinite(d.page_number) ? d.page_number + 1 : '?' // 数据 0-based，显示 1-based
    const conf = Number.isFinite(d.confidence) ? ` · 置信 ${(d.confidence * 100).toFixed(0)}%` : ''
    pushLog(`[页] 第 ${pn} 页 ${d.state || ''} · ${d.blocks ?? '?'} 块 · ${d.chars ?? 0} 字${conf}${d.needs_review ? ' · 需检查' : ''}`)
    docTask.recentPages.push({ page_number: d.page_number, state: d.state, needs_review: !!d.needs_review })
    if (docTask.recentPages.length > 8) docTask.recentPages.shift()
  })

  es.addEventListener('qc', (e) => { const d = parseEventData(e); if (d) docTask.qc = d.report || null })
  es.addEventListener('result', (e) => {
    const d = parseEventData(e)
    if (d && Array.isArray(d.outputs)) docTask.status = { ...docTask.status, outputs: d.outputs }
  })

  startPoll()
}

// 兜底轮询：SSE 断线 / 事件丢失时仍能拿到精确状态（无目标或终态则跳过请求）
function startPoll() {
  if (pollTimer) return
  pollTimer = setInterval(async () => {
    if (!currentDocId) return
    if (!ACTIVE_STATES.includes(docTask.status?.state)) return
    try {
      const s = await api.docStatus(currentDocId)
      if (s && s.state) { docTask.status = s; docTask.connected = true; sampleProgress(s.pct) }
    } catch { docTask.connected = false }
  }, 2500)
}

export function stopDocStream() {
  if (es) { try { es.close() } catch { /* noop */ } es = null }
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
  docTask.connected = false
}

// 挂载时回填历史日志（run.jsonl 回放，纯字符串行，只能按文本模式着色）
export async function hydrateDocLogs(docId) {
  const id = docId || currentDocId
  if (!id) return
  try {
    const d = await api.docLogs(id, 500)
    if (d && Array.isArray(d.lines)) {
      docTask.logs = d.lines.map((l) => ({ text: String(l), cls: classifyDocLine(l) }))
      if (d.truncated) docTask.logs.unshift({ text: `[webui] 仅回放最近 ${d.lines.length} 行（共 ${d.total} 行）`, cls: 't-webui' })
    }
  } catch { /* 后端未就绪 / 无日志：静默 */ }
}

export function clearDocLogs() { docTask.logs = []; docTask.recentPages = [] }

// ---- 通用格式化（自带一份，不 import store.js，避免耦合翻译子系统）----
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
