import { defineStore } from 'pinia'
import { onUnmounted, ref } from 'vue'
import { api, createTaskStream, type TaskStreamHandle } from '../api'

/** 客户端日志环形缓冲上限，与服务端 deque(maxlen=3000) 同口径。 */
const LOG_CAP = 3000

export const useTaskStore = defineStore('task', () => {
  const status = ref<import('../api').TaskStatus | null>(null)
  const statusUnavailable = ref(false)
  const connected = ref(false)
  const logs = ref<string[]>([])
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

  function clearLogs(): void {
    logs.value = []
  }

  /** SSE 订阅按引用计数共享；最后一个使用者离开时才断开。 */
  function useStream(): void {
    users += 1
    if (handle === null) {
      void refreshOnce()
      void hydrateLogs()
      if (typeof EventSource === 'undefined') return
      handle = createTaskStream({
        onStatus: (s) => {
          status.value = s
          statusUnavailable.value = false
        },
        onOpen: () => {
          connected.value = true
          void refreshOnce()
          void hydrateLogs()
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
    useStream,
    releaseStream,
    useStreamLifetime,
    refreshOnce,
    hydrateLogs,
    clearLogs,
  }
})
