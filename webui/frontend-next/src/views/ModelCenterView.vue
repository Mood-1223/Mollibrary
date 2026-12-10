<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  Check, ChevronDown, CircleAlert, Cloud, Cpu, KeyRound, LoaderCircle, Plus, RefreshCw,
  Save, ShieldCheck, Trash2, Wifi, WifiOff,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { formatSize } from '../utils/format'
import {
  api,
  type AppConfig,
  type CloudProfile,
  type CloudProfilesResponse,
  type LocalModelCatalog,
  type LocalModelHealth,
  type ModelVerificationResult,
} from '../api'
import {
  buildConfigUpdate,
  buildVerificationPayload,
  effectiveApiStyle,
  keyForModelRequest,
  type ApiStyle,
  type ModelSettingsForm,
} from '../lib/model-config'
import { errorMessage } from '../stores/library'
import { useLocalModelStore } from '../stores/local-model'

const { t } = useI18n()
const localModel = useLocalModelStore()
const config = ref<AppConfig | null>(null)
const cloudProfiles = ref<CloudProfile[]>([])
const activeCloudProfileId = ref('')
const selectedCloudProfileId = ref('')
const cloudProfileName = ref('')
const newCloudProfileName = ref('')
const localHealthError = ref<LocalModelHealth | null>(null)
const localHealth = computed(() => localModel.health ?? localHealthError.value)
const localCatalog = computed(() => localModel.catalog)
const localDevices = computed(() => localModel.devices)
const localSetup = computed(() => localModel.setupStatus)
const localMode = ref('auto')
const localModelKey = ref('hymt2-1.8b')
const enableVision = ref(false)
const localCatalogInitialized = ref(false)
const showCloudBackup = ref(false)
const models = ref<string[]>([])
const verification = ref<ModelVerificationResult | null>(null)
const loading = ref(true)
const busy = ref(false)
const checkingLocal = computed(() => localModel.loadingHealth)
const checkingLocalDevices = computed(() => localModel.loadingDevices)
const settingUpLocal = ref(false)
const stoppingLocal = ref(false)
const fetchingModels = ref(false)
const verifying = ref(false)
const pageError = ref('')
const modelError = ref('')
const notice = ref('')
const segmentChoice = ref<'160' | '320' | '640' | 'custom' | 'off' | 'sentence'>('320')

const form = reactive<ModelSettingsForm>({
  modelSource: 'cloud',
  apiBase: '',
  modelName: '',
  apiKeyInput: '',
  clearSavedKey: false,
  apiStyle: 'auto',
  temperature: 1,
  profile: 'standard',
  segmentChars: 320,
  singleSentence: false,
  glossary: false,
  useContext: false,
  prompt: '',
})

const selectedCloudProfile = computed(() =>
  cloudProfiles.value.find((profile) => profile.id === selectedCloudProfileId.value) ?? null)
const savedKeySet = computed(() => selectedCloudProfile.value?.api_key_set ?? config.value?.cloud.api_key_set ?? false)
const savedKeyMarker = computed(() => selectedCloudProfile.value?.api_key ?? config.value?.cloud.api_key ?? '')
const localReady = computed(() => localHealth.value?.available && localHealth.value?.healthy)
const localSetupRunning = computed(() =>
  localSetup.value.state === 'running' || localSetup.value.state === 'stopping'
  || settingUpLocal.value || stoppingLocal.value)
const localProgressText = computed(() => {
  const p = localSetup.value.progress
  if (!p) return t('models.localSetupProgressHint')
  if (p.stage === 'download') {
    const base = t('models.localProgressDownload', { label: p.label })
    const parts: string[] = [base]
    if (p.total > 0) parts.push(`${formatSize(p.done)} / ${formatSize(p.total)}${p.pct != null ? ` (${Math.round(p.pct)}%)` : ''}`)
    else if (p.done > 0) parts.push(formatSize(p.done))
    if (p.speed_bps > 0) parts.push(`${formatSize(p.speed_bps)}/s`)
    return parts.join(' · ')
  }
  if (p.stage === 'verifying_cache') return t('models.localProgressVerifyingCache', { label: p.label })
  if (p.stage === 'starting') return t('models.localProgressStarting', { label: p.label })
  if (p.stage === 'verifying') return t('models.localProgressVerifying', { label: p.label })
  return t('models.localSetupProgressHint')
})
const activeLocalModelLabel = computed(() => {
  const key = localHealth.value?.model_key || localCatalog.value?.current || ''
  const item = localCatalog.value?.models.find((m) => m.key === key)
  if (item) return item.label
  return localHealth.value?.model_label || key || localHealth.value?.model_name || ''
})
const localModeOptions = computed(() => [
  { value: 'auto', label: t('models.localAutoMode') },
  ...(localDevices.value?.gpu_supported
    ? (localDevices.value.devices || []).map((device) => ({
      value: `gpu:${device.index}`,
      label: t('models.localGpuMode', { index: device.index, name: device.name })
        + (device.vram_mib ? ` · ${(device.vram_mib / 1024).toFixed(1)} GiB` : ''),
    }))
    : []),
  { value: 'cpu', label: t('models.localCpuMode') },
])
const bestFreeVramMib = computed(() => {
  if (!localDevices.value?.gpu_supported || !localDevices.value.devices.length) return 0
  return Math.max(0, ...localDevices.value.devices.map((d) => d.free_vram_mib ?? d.vram_mib ?? 0))
})
const visionGpuHint = computed(() => {
  const budget = selectedLocalModel.value?.vision_full_gpu_mib
  if (!enableVision.value || !budget || localMode.value === 'cpu' || !localDevices.value?.gpu_supported) return ''
  if (localDevices.value.os === 'darwin') return ''
  const devices = localDevices.value.devices
  const device = localMode.value === 'auto' ? devices[0] : devices.find((gpu) => `gpu:${gpu.index}` === localMode.value)
  if (device?.free_vram_mib == null) return t('models.visionGpuTarget', { gib: budget / 1024 })
  return t(device.free_vram_mib >= budget ? 'models.visionGpuFits' : 'models.visionGpuTight', {
    gib: budget / 1024,
  })
})

function readConfig(value: AppConfig): void {
  config.value = value
  form.modelSource = value.model_source === 'local' ? 'local' : 'cloud'
  form.apiBase = value.cloud?.api_base || ''
  form.modelName = value.cloud?.model_name || ''
  form.apiStyle = (value.cloud?.api_style || 'auto') as ApiStyle
  form.temperature = value.temperature ?? 1
  form.profile = value.translation_profile === 'inst_trans'
    || value.translation_profile === 'hymt_fast'
    || value.translation_profile === 'hymt_literary'
    ? value.translation_profile
    : 'standard'
  form.segmentChars = Math.max(0, Math.min(5000, Math.trunc(value.max_segment_chars ?? 320)))
  form.singleSentence = !!value.single_sentence
  segmentChoice.value = form.singleSentence ? 'sentence'
    : [160, 320, 640].includes(form.segmentChars)
      ? String(form.segmentChars) as typeof segmentChoice.value
      : form.segmentChars > 0 ? 'custom' : 'off'
  form.glossary = !!value.glossary
  form.useContext = !!value.use_context
  form.prompt = value.prompt || ''
}

function readCloudProfiles(value: CloudProfilesResponse): void {
  cloudProfiles.value = value.profiles
  activeCloudProfileId.value = value.active_id
  selectedCloudProfileId.value = value.active_id
  const active = value.profiles.find((profile) => profile.id === value.active_id)
  cloudProfileName.value = active?.name ?? ''
}

async function load(): Promise<void> {
  loading.value = true
  pageError.value = ''
  localHealthError.value = null
  const [configResult, healthResult, catalogResult] = await Promise.allSettled([
    api.config(),
    localModel.refreshHealth(),
    localModel.refreshCatalog(),
  ])
  if (configResult.status === 'fulfilled') readConfig(configResult.value)
  else pageError.value = errorMessage(configResult.reason)
  if (configResult.status === 'fulfilled') {
    try {
      readCloudProfiles(await api.cloudProfiles())
    } catch (err) {
      if (!pageError.value) pageError.value = errorMessage(err)
    }
  }
  if (healthResult.status === 'rejected' && !pageError.value) {
    localHealthError.value = {
      available: false, healthy: false, probe: 'error', models: [], hint: errorMessage(healthResult.reason),
    }
  }
  if (catalogResult.status === 'fulfilled' && catalogResult.value) applyLocalCatalog(catalogResult.value)
  try {
    await refreshLocalSetupStatus()
  } catch (err) {
    if (!pageError.value) pageError.value = errorMessage(err)
  }
  loading.value = false
}

function setSegmentChoice(choice: typeof segmentChoice.value): void {
  segmentChoice.value = choice
  form.singleSentence = choice === 'sentence'
  if (choice === 'sentence') return
  if (choice === 'off') form.segmentChars = 0
  else if (choice !== 'custom') form.segmentChars = Number(choice)
  else if (form.segmentChars === 0 || [160, 320, 640].includes(form.segmentChars)) form.segmentChars = 480
}

watch(() => form.modelSource, (source) => {
  verification.value = null
  if (source === 'cloud' && form.profile !== 'standard' && form.profile !== 'inst_trans') form.profile = 'standard'
  if (source === 'local') {
    if (!localDevices.value) void refreshLocalDevices()
    if (!localCatalog.value) void refreshLocalCatalog()
  }
})

function requestKey(): string {
  return keyForModelRequest(form.modelSource, form.apiKeyInput, savedKeyMarker.value, savedKeySet.value)
}

async function save(): Promise<void> {
  busy.value = true
  pageError.value = ''
  notice.value = ''
  try {
    let profileId = activeCloudProfileId.value
    if (profileId && !cloudProfileName.value.trim()) {
      pageError.value = t('models.profileNameRequired')
      return
    }
    if (!profileId) {
      const name = cloudProfileName.value.trim() || t('models.defaultCloudProfile')
      const created = await api.createCloudProfile({
        name,
        api_base: form.apiBase.trim(),
        model_name: form.modelName.trim(),
        api_key: form.apiKeyInput.trim(),
        api_style: form.apiStyle,
      })
      const next = created.profiles.find((profile) =>
        !cloudProfiles.value.some((current) => current.id === profile.id))
      if (!next) throw new Error(t('models.profileCreateFailed'))
      const activated = await api.activateCloudProfile(next.id)
      readCloudProfiles(activated)
      profileId = next.id
    }
    const updated = await api.saveConfig(buildConfigUpdate(form))
    const profileResult = await api.updateCloudProfile(profileId, { name: cloudProfileName.value.trim() })
    readCloudProfiles(profileResult)
    form.apiKeyInput = ''
    form.clearSavedKey = false
    readConfig(updated)
    notice.value = t('models.saved')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function addCloudProfile(): Promise<void> {
  const name = newCloudProfileName.value.trim()
  if (!name) {
    pageError.value = t('models.profileNameRequired')
    return
  }
  busy.value = true
  pageError.value = ''
  notice.value = ''
  try {
    const result = await api.createCloudProfile({ name })
    readCloudProfiles(result)
    newCloudProfileName.value = ''
    notice.value = t('models.profileAdded')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function activateCloudProfile(): Promise<void> {
  const requestedId = selectedCloudProfileId.value
  if (!requestedId || requestedId === activeCloudProfileId.value) return
  busy.value = true
  pageError.value = ''
  modelError.value = ''
  notice.value = ''
  try {
    const result = await api.activateCloudProfile(requestedId)
    readCloudProfiles(result)
    const updated = await api.config()
    readConfig(updated)
    form.apiKeyInput = ''
    form.clearSavedKey = false
    models.value = []
    verification.value = null
    notice.value = t('models.profileActivated')
  } catch (err) {
    selectedCloudProfileId.value = activeCloudProfileId.value
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function deleteCloudProfile(): Promise<void> {
  const profile = selectedCloudProfile.value
  if (!profile || !window.confirm(t('models.deleteProfileConfirm', { name: profile.name }))) return
  busy.value = true
  pageError.value = ''
  notice.value = ''
  try {
    const result = await api.deleteCloudProfile(profile.id)
    readCloudProfiles(result)
    readConfig(await api.config())
    form.apiKeyInput = ''
    form.clearSavedKey = false
    models.value = []
    verification.value = null
    if (!result.active_id) {
      form.apiBase = ''
      form.modelName = ''
      form.apiStyle = 'auto'
      cloudProfileName.value = t('models.defaultCloudProfile')
    }
    notice.value = t('models.profileDeleted')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function fetchModels(): Promise<void> {
  modelError.value = ''
  notice.value = ''
  if (!form.apiBase.trim()) {
    modelError.value = t('models.apiBaseRequired')
    return
  }
  fetchingModels.value = true
  try {
    const result = await api.fetchModels(
      form.apiBase.trim(),
      keyForModelRequest('cloud', form.apiKeyInput, savedKeyMarker.value, savedKeySet.value),
      effectiveApiStyle(form.apiStyle, form.apiBase),
    )
    if (!result.ok) {
      modelError.value = result.error || t('models.fetchFailed')
      return
    }
    models.value = result.models || []
    if (!form.modelName && models.value.length) form.modelName = models.value[0]!
    notice.value = t('models.modelsLoaded', { count: models.value.length })
  } catch (err) {
    modelError.value = errorMessage(err)
  } finally {
    fetchingModels.value = false
  }
}

async function verifyModel(): Promise<void> {
  verifying.value = true
  verification.value = null
  pageError.value = ''
  try {
    verification.value = await api.verifyModel(buildVerificationPayload(form, requestKey()))
    if (!verification.value.ok) pageError.value = t('models.verifyFailed')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    verifying.value = false
  }
}

watch(localModelKey, (key) => {
  enableVision.value = Boolean(localCatalog.value?.models.find((item) => item.key === key)?.vision_enabled)
})
const selectedLocalModel = computed(() => localCatalog.value?.models.find((item) => item.key === localModelKey.value))

function applyLocalCatalog(value: LocalModelCatalog): void {
  if (!localCatalogInitialized.value) {
    enableVision.value = Boolean(value.models.find((item) => item.key === value.current)?.vision_enabled)
    localModelKey.value = value.current || value.default || 'hymt2-1.8b'
    if (value.current_mode === 'cpu' || value.current_mode === 'auto') {
      localMode.value = value.current_mode
    }
    localCatalogInitialized.value = true
  }
}

async function refreshLocalCatalog(): Promise<void> {
  try {
    const res = await localModel.refreshCatalog()
    if (res) applyLocalCatalog(res)
  } catch {
    // 非致命：保持已有选项
  }
}

async function refreshLocal(): Promise<void> {
  pageError.value = ''
  localHealthError.value = null
  try {
    await Promise.all([
      localModel.refreshHealth(),
      refreshLocalCatalog(),
    ])
  } catch (err) {
    localHealthError.value = {
      available: false, healthy: false, probe: 'error', models: [], hint: errorMessage(err),
    }
  }
}

async function refreshLocalSetupStatus(): Promise<void> {
  await localModel.refreshSetupStatus()
}

watch(() => localModel.setupBusy, (busyNow, busyPrev) => {
  if (busyPrev && !busyNow) {
    void refreshLocal()
    void api.config().then(readConfig).catch(() => {})
  }
})

async function refreshLocalDevices(): Promise<void> {
  try {
    await localModel.refreshDevices()
  } catch (err) {
    pageError.value = errorMessage(err)
  }
}

async function startLocalSetup(): Promise<void> {
  settingUpLocal.value = true
  pageError.value = ''
  notice.value = ''
  try {
    if (!localDevices.value) await refreshLocalDevices()
    await localModel.startSetup(localMode.value, localModelKey.value, enableVision.value && !!selectedLocalModel.value?.supports_vision)
    notice.value = t('models.localSetupStarted')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    settingUpLocal.value = false
  }
}

async function stopLocalService(): Promise<void> {
  stoppingLocal.value = true
  pageError.value = ''
  notice.value = ''
  try {
    const result = await localModel.stopService()
    const messageKeys: Record<string, string> = {
      stopped: 'models.localStopStopped',
      stale: 'models.localStopStale',
      foreign: 'models.localStopForeign',
      external: 'models.localStopExternal',
      unverified: 'models.localStopUnverified',
      none: 'models.localStopNone',
    }
    notice.value = t(messageKeys[result.status] || 'models.localStopNone')
    await refreshLocal()
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    stoppingLocal.value = false
  }
}

onUnmounted(() => { localModel.stopPolling() })

onMounted(load)
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <header>
      <h2 class="font-display text-xl font-semibold text-ink">{{ t('models.title') }}</h2>
      <p class="text-sm text-ink-soft">{{ t('models.subtitle') }}</p>
    </header>

    <div v-if="pageError" class="rounded-lg border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-danger" role="alert">
      {{ pageError }}
    </div>
    <div v-if="notice" class="rounded-lg border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-ink" role="status">
      {{ notice }}
    </div>

    <div class="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1.15fr)_minmax(280px,0.85fr)]">
      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><Cpu class="size-4 text-pine" />{{ t('models.source') }}</CardTitle>
            <CardDescription>{{ t('models.sourceHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <fieldset class="flex flex-wrap gap-2" :disabled="loading || busy">
              <legend class="sr-only">{{ t('models.source') }}</legend>
              <Button type="button" size="sm" :variant="form.modelSource === 'cloud' ? 'default' : 'outline'" @click="form.modelSource = 'cloud'">
                <Cloud class="size-4" />{{ t('models.cloud') }}
              </Button>
              <Button type="button" size="sm" :variant="form.modelSource === 'local' ? 'default' : 'outline'" @click="form.modelSource = 'local'">
                <Cpu class="size-4" />{{ t('models.local') }}
              </Button>
            </fieldset>
            <div v-if="form.modelSource === 'local'" class="rounded-md border border-line bg-panel-soft p-3 text-sm" role="status">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-2">
                  <Badge :tone="localReady ? 'green' : 'amber'">{{ localReady ? t('models.localReady') : t('models.localUnavailable') }}</Badge>
                  <span class="text-xs text-ink-soft">{{ localHealth?.probe || '—' }}</span>
                </div>
                <Button type="button" size="sm" variant="outline" :disabled="checkingLocal" @click="void refreshLocal()">
                  <LoaderCircle v-if="checkingLocal" class="size-4 animate-spin" />
                  <RefreshCw v-else class="size-4" />{{ t('models.refresh') }}
                </Button>
              </div>
              <p v-if="activeLocalModelLabel" class="mt-2">{{ t('models.model') }}: {{ activeLocalModelLabel }}</p>
              <p v-if="localHealth?.api_base" class="break-all text-xs text-ink-soft">{{ localHealth.api_base }}</p>
              <p v-if="localHealth?.hint" class="mt-2 text-xs text-ink-soft">{{ localHealth.hint }}</p>
              <div class="mt-4 space-y-3">
                <div class="space-y-2">
                  <p class="text-sm font-medium text-ink">{{ t('models.localModelSelectTitle') }}</p>
                  <div v-if="localCatalog?.models?.length" class="grid gap-2.5 sm:grid-cols-2">
                    <button
                      v-for="item in localCatalog.models"
                      :key="item.key"
                      type="button"
                      :aria-pressed="localModelKey === item.key"
                      :disabled="localSetupRunning"
                      class="flex flex-col justify-between gap-2 rounded-lg border p-3 text-left transition-all"
                      :class="localModelKey === item.key
                        ? 'border-pine bg-accent-soft/65 shadow-sm'
                        : 'border-line bg-panel hover:border-pine/50'"
                      @click="localModelKey = item.key"
                    >
                      <div class="flex items-start justify-between gap-2">
                        <span class="text-sm font-semibold text-ink">{{ item.label }}</span>
                        <Check v-if="localModelKey === item.key" class="size-4 shrink-0 text-pine" />
                      </div>
                      <div class="flex flex-wrap gap-1.5 text-[11px]">
                        <Badge v-if="item.cached" tone="green">{{ t('models.localModelCached') }}</Badge>
                        <Badge v-if="item.supports_vision" variant="secondary">{{ t('models.visionSupported') }}</Badge>
                        <Badge
                          v-if="item.vision_full_gpu_mib && bestFreeVramMib >= item.vision_full_gpu_mib"
                          tone="green"
                        >
                          {{ t('models.localVramRecommend') }}
                        </Badge>
                        <span v-if="item.bytes" class="text-ink-soft">{{ formatSize(item.bytes) }}</span>
                      </div>
                    </button>
                  </div>
                  <select
                    v-else
                    v-model="localModelKey"
                    class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm"
                    :aria-label="t('models.localModelChoice')"
                    :disabled="localSetupRunning"
                  >
                    <option value="hymt2-1.8b">Hy-MT2 1.8B</option>
                  </select>
                </div>
                <label v-if="selectedLocalModel?.supports_vision" class="flex flex-wrap items-center gap-2 text-sm text-ink">
                  <input v-model="enableVision" type="checkbox" :disabled="localSetupRunning" />
                  {{ t('models.visionEnable') }} · {{ formatSize(selectedLocalModel.mmproj_bytes ?? 0) }}
                  <span v-if="selectedLocalModel.mmproj_cached">{{ t('models.localModelCached') }}</span>
                </label>
                <p v-if="enableVision && selectedLocalModel?.supports_vision" class="text-xs text-ink-soft">
                  {{ t(selectedLocalModel.key === 'index-translate-9b' ? 'models.visionTextbook' : 'models.visionLightweight') }}
                </p>
                <div class="grid gap-3">
                  <label class="block min-w-0 space-y-1.5 text-sm font-medium text-ink">
                    <span>{{ t('models.localDeviceMode') }}</span>
                    <select v-model="localMode" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="localSetupRunning || checkingLocalDevices">
                      <option v-for="option in localModeOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                    </select>
                  </label>
                  <p v-if="visionGpuHint" class="text-xs text-ink-soft">{{ visionGpuHint }}</p>
                  <div class="flex flex-wrap gap-2">
                    <Button type="button" size="sm" :disabled="localSetupRunning || checkingLocalDevices" @click="void startLocalSetup()">
                      <LoaderCircle v-if="localSetupRunning" class="size-4 animate-spin" />
                      <Cpu v-else class="size-4" />{{ localSetupRunning ? t('models.localSetupRunningLabel') : t('models.localSetupStart') }}
                    </Button>
                    <Button v-if="localHealth?.available" type="button" size="sm" variant="outline" :disabled="localSetupRunning || stoppingLocal" @click="void stopLocalService()">
                      <LoaderCircle v-if="stoppingLocal" class="size-4 animate-spin" />
                      <WifiOff v-else class="size-4" />{{ t('models.localStop') }}
                    </Button>
                  </div>
                </div>
              </div>
              <div class="mt-2 flex flex-wrap items-center gap-2">
                <span v-if="localSetup.state !== 'idle'" class="text-xs text-ink-soft">
                  {{ t('models.localSetupStatus', { state: t(`models.localSetupState${localSetup.state}`) }) }}
                </span>
                <Button type="button" size="sm" variant="ghost" class="h-7 px-2 text-xs" :disabled="checkingLocalDevices || localSetupRunning" @click="void refreshLocalDevices()">
                  <LoaderCircle v-if="checkingLocalDevices" class="size-3.5 animate-spin" />
                  <RefreshCw v-else class="size-3.5" />{{ t('models.localRefreshDevices') }}
                </Button>
              </div>
              <div v-if="localSetup.state === 'running'" class="mt-2 space-y-1.5" role="status">
                <p class="text-xs text-ink-soft">{{ localModel.setupStatusUnavailable ? t('models.setupRetrying') : localProgressText }}</p>
                <Progress
                  v-if="localSetup.progress?.stage === 'download' && (localSetup.progress?.total ?? 0) > 0"
                  :model-value="localSetup.progress?.pct ?? 0"
                  aria-label="Local model download progress"
                />
              </div>
              <p v-if="localSetup.state === 'failed' && localSetup.error" class="mt-2 wrap-anywhere text-xs text-danger" role="alert">{{ localSetup.error }}</p>
              <p class="mt-3 text-xs text-ink-soft">{{ t('models.localAutoSavedNote') }} · {{ t('models.setupSaveBoundary') }}</p>
              <details class="mt-2 text-xs text-ink-soft">
                <summary class="cursor-pointer font-medium hover:text-ink">{{ t('models.localSetupHint') }}</summary>
                <p class="mt-1.5 text-[11px] font-medium text-ink-soft">Linux</p>
                <code class="mt-1 block select-all break-all rounded bg-panel px-2 py-1 font-mono text-xs">bash webui/start_webui.sh --setup-local</code>
                <p class="mt-2 text-[11px] font-medium text-ink-soft">Windows</p>
                <code class="mt-1 block select-all break-all rounded bg-panel px-2 py-1 font-mono text-xs">webui\start_webui.bat --setup-local</code>
              </details>
            </div>
          </CardContent>
        </Card>

        <div v-if="form.modelSource === 'local'" class="flex justify-start">
          <Button type="button" variant="ghost" size="sm" @click="showCloudBackup = !showCloudBackup">
            <ChevronDown class="size-4 transition-transform" :class="showCloudBackup ? 'rotate-180' : ''" />
            {{ t('models.cloudBackupToggle') }}
          </Button>
        </div>

        <Card v-show="form.modelSource === 'cloud' || showCloudBackup">
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><Cloud class="size-4 text-pine" />{{ t('models.cloudConfig') }}</CardTitle>
            <CardDescription>{{ t('models.cloudHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <div class="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
              <label class="block min-w-0 space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('models.savedCloudProfiles') }}</span>
                <select v-model="selectedCloudProfileId" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || busy || cloudProfiles.length === 0" @change="void activateCloudProfile()">
                  <option v-if="cloudProfiles.length === 0" value="">{{ t('models.noCloudProfiles') }}</option>
                  <option v-for="profile in cloudProfiles" :key="profile.id" :value="profile.id">
                    {{ profile.name }}{{ profile.api_key_set ? ` · ${t('models.keySavedShort')}` : '' }}
                  </option>
                </select>
              </label>
              <Button v-if="selectedCloudProfile" type="button" size="sm" variant="outline" class="text-danger" :disabled="loading || busy" @click="void deleteCloudProfile()">
                <Trash2 class="size-4" />{{ t('models.deleteProfile') }}
              </Button>
            </div>
            <label v-if="selectedCloudProfile" class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.profileName') }}</span>
              <input v-model="cloudProfileName" type="text" maxlength="80" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="t('models.defaultCloudProfile')" :disabled="loading || busy" />
            </label>
            <div class="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
              <label class="block min-w-0 space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('models.newProfileName') }}</span>
                <input v-model="newCloudProfileName" type="text" maxlength="80" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="t('models.newProfilePlaceholder')" :disabled="loading || busy" @keydown.enter.prevent="void addCloudProfile()" />
              </label>
              <Button type="button" size="sm" variant="outline" :disabled="loading || busy || !newCloudProfileName.trim()" @click="void addCloudProfile()">
                <Plus class="size-4" />{{ t('models.addProfile') }}
              </Button>
            </div>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.apiBase') }}</span>
              <input v-model="form.apiBase" type="url" autocomplete="url" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" placeholder="https://api.openai.com/v1" :disabled="loading || busy" />
            </label>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span class="flex items-center gap-1.5"><KeyRound class="size-3.5" />{{ t('models.apiKey') }}</span>
              <input v-model="form.apiKeyInput" type="password" autocomplete="off" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="savedKeySet ? t('models.keySavedPlaceholder') : t('models.keyEmptyPlaceholder')" :disabled="loading || busy" />
              <span class="block text-xs font-normal text-ink-soft">{{ t('models.keyHint') }}</span>
            </label>
            <label v-if="savedKeySet" class="inline-flex items-center gap-2 text-sm text-ink">
              <input v-model="form.clearSavedKey" type="checkbox" class="accent-pine" :disabled="loading || busy || !!form.apiKeyInput" />
              {{ t('models.removeKey') }}
            </label>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.apiStyle') }}</span>
              <select v-model="form.apiStyle" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || busy">
                <option value="auto">{{ t('models.styleAuto') }}</option>
                <option value="openai">{{ t('models.styleOpenAI') }}</option>
                <option value="anthropic">{{ t('models.styleAnthropic') }}</option>
              </select>
            </label>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.model') }}</span>
              <input v-model="form.modelName" list="available-models" type="text" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="t('models.modelPlaceholder')" :disabled="loading || busy" />
              <datalist id="available-models"><option v-for="model in models" :key="model" :value="model" /></datalist>
            </label>
            <div class="flex flex-wrap gap-2">
              <Button type="button" variant="outline" :disabled="loading || busy || fetchingModels" @click="void fetchModels()">
                <LoaderCircle v-if="fetchingModels" class="size-4 animate-spin" />
                <RefreshCw v-else class="size-4" />{{ t('models.fetchModels') }}
              </Button>
              <Button type="button" variant="outline" :disabled="loading || busy || verifying || (form.modelSource === 'local' && !localReady)" @click="void verifyModel()">
                <LoaderCircle v-if="verifying" class="size-4 animate-spin" />
                <ShieldCheck v-else class="size-4" />{{ t('models.verify') }}
              </Button>
            </div>
            <p v-if="form.modelSource === 'local' && !localReady" class="text-xs text-warn" role="status">{{ t('models.verifyNeedsLocal') }}</p>
            <p v-if="modelError" class="rounded-md border border-warn/30 bg-warn/10 p-3 text-sm text-ink" role="alert">
              <span class="font-medium">{{ t('models.fetchFailed') }}:</span> {{ modelError }}
            </p>
            <p v-if="savedKeySet" class="flex items-center gap-1.5 text-xs text-ink-soft"><Check class="size-3.5 text-pine" />{{ t('models.keyAlreadySaved') }}</p>
          </CardContent>
        </Card>
      </div>

      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="text-base">{{ t('models.defaults') }}</CardTitle>
            <CardDescription>{{ t('models.defaultsHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.profile') }}</span>
              <select v-model="form.profile" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || busy">
                <option value="standard">{{ t('models.profileStandard') }}</option>
                <option value="inst_trans">{{ t('models.profileInstTrans') }}</option>
                <option v-if="form.modelSource === 'local'" value="hymt_fast">{{ t('models.profileFast') }}</option>
                <option v-if="form.modelSource === 'local'" value="hymt_literary">{{ t('models.profileLiterary') }}</option>
              </select>
            </label>
            <div class="space-y-2">
              <label class="block text-sm font-medium text-ink">{{ t('models.segmentation') }}</label>
              <div class="flex flex-wrap gap-2">
                <Button v-for="choice in ['160','320','640','custom','off','sentence'] as const" :key="choice" type="button" size="sm" :variant="segmentChoice === choice ? 'default' : 'outline'" :disabled="loading || busy" @click="setSegmentChoice(choice)">
                  {{ choice === 'sentence' ? t('models.segmentSentence') : choice === 'off' ? t('models.segmentOff') : choice === 'custom' ? t('models.segmentCustom') : choice }}
                </Button>
              </div>
              <input v-if="segmentChoice === 'custom'" v-model.number="form.segmentChars" type="number" min="1" max="5000" class="w-full max-w-56 rounded-md border border-line bg-panel px-3 py-2 text-sm" :aria-label="t('models.segmentLength')" :disabled="loading || busy" />
              <p v-if="segmentChoice === 'sentence'" class="text-xs text-ink-soft">{{ t('models.segmentSentenceHint') }}</p>
            </div>
            <label class="block space-y-1.5 text-sm text-ink">
              <span>{{ t('models.temperature') }} · {{ form.temperature.toFixed(1) }}</span>
              <input v-model.number="form.temperature" type="range" min="0" max="2" step="0.1" class="w-full accent-pine" :disabled="loading || busy" />
            </label>
            <div class="flex flex-wrap gap-x-6 gap-y-3 text-sm text-ink">
              <label class="inline-flex items-center gap-2"><input v-model="form.glossary" type="checkbox" class="accent-pine" :disabled="loading || busy" />{{ t('models.glossary') }}</label>
              <label class="inline-flex items-center gap-2"><input v-model="form.useContext" type="checkbox" class="accent-pine" :disabled="loading || busy" />{{ t('models.context') }}</label>
            </div>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.prompt') }}</span>
              <textarea v-model="form.prompt" rows="4" class="w-full rounded-md border border-line bg-panel px-3 py-2 font-mono text-xs" :disabled="loading || busy" />
            </label>
            <Button class="w-full" :disabled="loading || busy || !config" @click="void save()">
              <LoaderCircle v-if="busy" class="size-4 animate-spin" />
              <Save v-else class="size-4" />{{ t('models.save') }}
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base">
              <span>{{ t('models.verification') }}</span>
              <Badge v-if="verification" :tone="verification.ok ? 'green' : 'amber'">{{ verification.ok ? t('models.verifyPassed') : t('models.verifyNeedsAttention') }}</Badge>
            </CardTitle>
            <CardDescription>{{ t('models.verificationHint') }}</CardDescription>
          </CardHeader>
          <CardContent>
            <div v-if="verification" class="space-y-3 text-sm">
              <p class="flex items-center gap-2">
                <Check v-if="verification.stages.models.ok" class="size-4 text-pine" />
                <CircleAlert v-else class="size-4 text-warn" />
                {{ t('models.modelListStage') }} · {{ verification.stages.models.ms }} ms
                <span v-if="verification.stages.models.count != null">({{ verification.stages.models.count }})</span>
              </p>
              <p v-if="verification.stages.models.error" class="wrap-anywhere text-xs text-ink-soft">{{ verification.stages.models.error }}</p>
              <p class="flex items-center gap-2">
                <Check v-if="verification.stages.translate.ok" class="size-4 text-pine" />
                <CircleAlert v-else class="size-4 text-warn" />
                {{ t('models.translationStage') }} · {{ verification.stages.translate.ms }} ms
              </p>
              <p v-if="verification.stages.translate.error" class="wrap-anywhere text-xs text-ink-soft">{{ verification.stages.translate.error }}</p>
              <p v-if="verification.result_text" class="rounded-md bg-panel-soft p-3 text-xs leading-relaxed">{{ verification.result_text }}</p>
              <p v-if="verification.warnings.length" class="text-xs text-warn">{{ verification.warnings.join(' · ') }}</p>
            </div>
            <p v-else class="text-sm text-ink-soft">{{ t('models.noVerification') }}</p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><KeyRound class="size-4 text-pine" />{{ t('models.privacyTitle') }}</CardTitle>
          </CardHeader>
          <CardContent class="text-sm leading-relaxed text-ink-soft">
            <p>{{ t('models.privacyHint') }}</p>
            <p class="mt-2 flex items-center gap-2">
              <Wifi v-if="localHealth?.healthy" class="size-4 text-pine" />
              <WifiOff v-else class="size-4" />
              {{ localHealth?.healthy ? t('models.localHealthy') : t('models.localNotHealthy') }}
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  </div>
</template>
