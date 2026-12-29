import { defineStore } from 'pinia'
import { onUnmounted, ref } from 'vue'
import {
  api,
  createTaskStream,
  type TaskHistoryPoint,
  type TaskStreamHandle,
} from '../api'

/** 客户端日志环形缓冲上限，与服务端 deque(maxlen=3000) 同口径。 */
const LOG_CAP = 3000
/** 进度历史采样上限，与服务端 deque(maxlen=240) 同口径。 */
const HISTORY_CAP = 240

export const useTaskStore = defineStore('task', () => {
  const status = ref<import('../api').TaskStatus | null>(null)
  const statusUnavailable = ref(false)
  const connected = ref(false)
  const logs = ref<string[]>([])
  const history = ref<TaskHistoryPoint[]>([])
  let handle: TaskStreamHandle | null = null
  let users = 0

  async function refreshOnce(): Promise<void> {
    try {
      status.value = await api.taskStatus()
      statusUnavailable.value = false
    } catch {
      statusUnavailable.value = true
    }
  }

  /** 重连/进入页面时按服务端日志回填，弥补断线期间的缺口。 */
  async function hydrateLogs(): Promise<void> {
    try {
      const res = await api.taskLogs()
      logs.value = res.lines
    } catch {
      /* 日志接口不可用不影响状态流 */
    }
  }

  /** 拉取服务端已采集的进度曲线点，刷新页面后仍能完整绘制趋势图。 */
  async function hydrateHistory(): Promise<void> {
    if (typeof api.taskHistory !== 'function') return
    try {
      const res = await api.taskHistory()
      if (Array.isArray(res?.points)) {
        history.value = res.points.slice(-HISTORY_CAP)
      }
    } catch {
      /* 历史点接口不可用时静默回落 */
    }
  }

  function clearLogs(): void {
    logs.value = []
    history.value = []
  }

  /** SSE 订阅按引用计数共享；最后一个使用者离开时才断开。 */
  function useStream(): void {
    users += 1
    if (handle === null) {
      void refreshOnce()
      void hydrateLogs()
      void hydrateHistory()
      if (typeof EventSource === 'undefined') return
      handle = createTaskStream({
        onStatus: (s) => {
          const prevRunId = status.value?.run_id
          status.value = s
          statusUnavailable.value = false
          if (s.run_id && s.run_id !== prevRunId) {
            void hydrateHistory()
          }
        },
        onProgress: (ev) => {
          if (status.value) {
            status.value = {
              ...status.value,
              done: ev.done,
              total: ev.total || status.value.total,
              pct: ev.pct ?? status.value.pct,
              rate: ev.rate !== undefined ? ev.rate : status.value.rate,
              speed: ev.speed !== undefined ? ev.speed : status.value.speed,
              eta: ev.eta !== undefined ? ev.eta : status.value.eta,
            }
          }
          const now = Date.now() / 1000
          const pct = ev.pct ?? (ev.total > 0 ? Math.round((ev.done / ev.total) * 1000) / 10 : 0)
          const last = history.value[history.value.length - 1]
          if (!last || last.done !== ev.done || now - last.t >= 1.5) {
            history.value.push({ t: now, done: ev.done, pct, speed: ev.speed ?? null })
            if (history.value.length > HISTORY_CAP) {
              history.value.splice(0, history.value.length - HISTORY_CAP)
            }
          }
        },
        onOpen: () => {
          connected.value = true
          void refreshOnce()
          void hydrateLogs()
          void hydrateHistory()
        },
        onReconnectDelay: () => { connected.value = false },
        onLog: (line) => {
          logs.value.push(line)
          if (logs.value.length > LOG_CAP) logs.value.splice(0, logs.value.length - LOG_CAP)
        },
      })
    }
  }

  function releaseStream(): void {
    users -= 1
    if (users <= 0 && handle !== null) {
      handle.close()
      handle = null
      connected.value = false
      users = 0
    }
  }

  function useStreamLifetime(): void {
    useStream()
    onUnmounted(releaseStream)
  }

  return {
    status,
    statusUnavailable,
    connected,
    logs,
    history,
    useStream,
    releaseStream,
    useStreamLifetime,
    refreshOnce,
    hydrateLogs,
    hydrateHistory,
    clearLogs,
  }
})
