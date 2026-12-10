import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import {
  api,
  type LocalModelCatalog,
  type LocalModelDevices,
  type LocalModelHealth,
  type LocalModelSetupStatus,
  type LocalModelStopResult,
} from '../api'

export const useLocalModelStore = defineStore('local-model', () => {
  const health = ref<LocalModelHealth | null>(null)
  const catalog = ref<LocalModelCatalog | null>(null)
  const devices = ref<LocalModelDevices | null>(null)
  const setupStatus = ref<LocalModelSetupStatus>({
    state: 'idle', mode: '', error: '', started_at: null, finished_at: null,
  })
  const loadingHealth = ref(false)
  const loadingDevices = ref(false)
  const setupStatusUnavailable = ref(false)
  let pollTimer: ReturnType<typeof setTimeout> | null = null

  const setupBusy = computed(() =>
    setupStatus.value.state === 'running' || setupStatus.value.state === 'stopping')

  const activeLabel = computed(() => {
    const key = health.value?.model_key || catalog.value?.current || ''
    const item = catalog.value?.models.find((m) => m.key === key)
    return item?.label || health.value?.model_label || key || health.value?.model_name || ''
  })

  function stopPolling(): void {
    if (pollTimer !== null) {
      clearTimeout(pollTimer)
      pollTimer = null
    }
  }

  function schedulePolling(delay = 1000): void {
    stopPolling()
    if (!setupBusy.value) return
    pollTimer = setTimeout(() => void refreshSetupStatus(), delay)
  }

  async function refreshHealth(): Promise<LocalModelHealth | null> {
    if (typeof api.localModelHealth !== 'function') return null
    loadingHealth.value = true
    try {
      health.value = await api.localModelHealth()
      return health.value
    } finally {
      loadingHealth.value = false
    }
  }

  async function refreshCatalog(): Promise<LocalModelCatalog | null> {
    if (typeof api.localModelCatalog !== 'function') return null
    catalog.value = await api.localModelCatalog()
    return catalog.value
  }

  async function refreshDevices(): Promise<LocalModelDevices | null> {
    if (typeof api.localModelDevices !== 'function') return null
    loadingDevices.value = true
    try {
      devices.value = await api.localModelDevices()
      return devices.value
    } finally {
      loadingDevices.value = false
    }
  }

  async function refreshSetupStatus(): Promise<LocalModelSetupStatus> {
    if (typeof api.localModelSetupStatus !== 'function') return setupStatus.value
    const wasBusy = setupBusy.value
    try {
      setupStatus.value = await api.localModelSetupStatus()
      setupStatusUnavailable.value = false
      if (setupBusy.value) {
        schedulePolling()
      } else {
        stopPolling()
        if (wasBusy) {
          await Promise.allSettled([refreshHealth(), refreshCatalog()])
        }
      }
      return setupStatus.value
    } catch {
      setupStatusUnavailable.value = true
      schedulePolling(3000)
      return setupStatus.value
    }
  }

  async function startSetup(mode: string, modelKey?: string, enableVision?: boolean): Promise<LocalModelSetupStatus> {
    setupStatus.value = enableVision !== undefined
      ? await api.setupLocalModel(mode, modelKey, enableVision)
      : modelKey !== undefined
        ? await api.setupLocalModel(mode, modelKey)
        : await api.setupLocalModel(mode)
    setupStatusUnavailable.value = false
    schedulePolling()
    return setupStatus.value
  }

  async function stopService(): Promise<LocalModelStopResult> {
    const result = await api.stopLocalModel()
    await Promise.allSettled([refreshHealth(), refreshCatalog()])
    return result
  }

  return {
    health,
    catalog,
    devices,
    setupStatus,
    loadingHealth,
    loadingDevices,
    setupBusy,
    setupStatusUnavailable,
    activeLabel,
    refreshHealth,
    refreshCatalog,
    refreshDevices,
    refreshSetupStatus,
    startSetup,
    stopService,
    stopPolling,
  }
})
