import { defineStore } from 'pinia'
import { onUnmounted, ref } from 'vue'
import { createDocumentStream, documentApi, type DocumentTaskStatus, type TaskStreamHandle } from '../api'

export const useDocumentTaskStore = defineStore('document-task', () => {
  const status = ref<DocumentTaskStatus | null>(null)
  const connected = ref(false)
  const logEvent = ref<Record<string, unknown> | null>(null)
  let stream: TaskStreamHandle | undefined
  let fallback: ReturnType<typeof setInterval> | undefined
  let users = 0
  let refreshing = false

  async function refresh(): Promise<void> {
    if (refreshing) return
    refreshing = true
    try {
      const snapshot = await documentApi.status()
      if (!connected.value) status.value = snapshot
    } catch {
      // Keep the last known state until the connection can be restored.
    } finally {
      refreshing = false
    }
  }

  function useStreamLifetime(): void {
    if (++users === 1) {
      if (typeof EventSource !== 'undefined') {
        stream = createDocumentStream({
          onStatus: (snapshot) => { status.value = snapshot },
          onLog: (event) => {
            if (event.type === 'progress' && status.value) {
              const current = status.value
              status.value = {
                ...current,
                stage: typeof event.stage === 'string' ? event.stage : current.stage,
                done: typeof event.done === 'number' ? event.done : current.done,
                total: typeof event.total === 'number' || event.total === null ? event.total : current.total,
                pct: typeof event.pct === 'number' ? event.pct : current.pct,
                eta: typeof event.eta === 'string' ? event.eta : null,
                msg: typeof event.msg === 'string' ? event.msg : current.msg,
              }
            }
            logEvent.value = event
          },
          onOpen: () => { connected.value = true },
          onReconnectDelay: () => { connected.value = false },
        })
      }
      void refresh()
      fallback = setInterval(() => { if (!connected.value) void refresh() }, 6000)
    }
    onUnmounted(() => {
      if (--users > 0) return
      stream?.close()
      stream = undefined
      clearInterval(fallback)
      connected.value = false
    })
  }

  return { status, connected, logEvent, useStreamLifetime }
})
