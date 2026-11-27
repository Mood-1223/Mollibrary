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
