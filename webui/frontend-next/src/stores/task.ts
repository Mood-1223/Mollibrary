import { defineStore } from 'pinia'
import { onUnmounted, ref } from 'vue'
import { api, createTaskStream, type TaskStreamHandle } from '../api'

export const useTaskStore = defineStore('task', () => {
  const status = ref<import('../api').TaskStatus | null>(null)
  const statusUnavailable = ref(false)
  const connected = ref(false)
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

  /** SSE 订阅按引用计数共享；最后一个使用者离开时才断开。 */
  function useStream(): void {
    users += 1
    if (handle === null) {
      void refreshOnce()
      handle = createTaskStream({
        onStatus: (s) => {
          status.value = s
          statusUnavailable.value = false
        },
        onOpen: () => {
          connected.value = true
          void refreshOnce()
        },
      })
      connected.value = true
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

  return { status, statusUnavailable, connected, useStream, releaseStream, useStreamLifetime, refreshOnce }
})
