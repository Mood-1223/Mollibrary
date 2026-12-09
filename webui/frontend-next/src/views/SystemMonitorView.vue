<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Activity, Clipboard, Cpu, Download, HardDrive, MemoryStick, RefreshCw, Search, Server } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { api, ApiError, type DocTaskStatus, type LogLinesResult, type SystemMetrics, type TaskStatus } from '../api'
import { downloadTextFile } from '../lib/log-download'
import { formatSize } from '../utils/format'
import WorkspaceTabs from '../components/WorkspaceTabs.vue'

const { t } = useI18n()
const metrics = ref<SystemMetrics | null>(null)
const translation = ref<TaskStatus | null>(null)
const documentTask = ref<DocTaskStatus | null>(null)
const config = ref<Awaited<ReturnType<typeof api.config>> | null>(null)
const logs = ref<string[]>([])
const logsSource = ref<'server' | 'translation' | 'model'>('server')
const logsLoading = ref(false)
const logsLoadedFor = ref<'server' | 'translation' | 'model' | null>(null)
const search = ref('')
const severity = ref('all')
const loading = ref(false)
const logError = ref('')
const copyError = ref('')
const overviewError = ref('')
const copied = ref(false)
let pollId: ReturnType<typeof setInterval> | undefined
let copiedTimer: number | undefined
let logsRequestSeq = 0

async function refreshOverview(): Promise<void> {
  loading.value = true
  overviewError.value = ''
  const [metricResult, translationResult, documentResult, configResult] = await Promise.allSettled([
    api.systemMetrics(), api.taskStatus(), api.docStatus(), api.config(),
  ])
  const errors: string[] = []
  const describeFailure = (cause: unknown): string => cause instanceof ApiError && cause.status === 200
    ? t('monitor.apiHtmlFallback')
    : cause instanceof Error ? cause.message : String(cause)
  if (metricResult.status === 'fulfilled') metrics.value = metricResult.value
  else { metrics.value = null; errors.push(`${t('monitor.hostMetrics')}: ${describeFailure(metricResult.reason)}`) }
  if (translationResult.status === 'fulfilled') translation.value = translationResult.value
  else { translation.value = null; errors.push(`${t('monitor.translationTask')}: ${describeFailure(translationResult.reason)}`) }
  if (documentResult.status === 'fulfilled') documentTask.value = documentResult.value
  else { documentTask.value = null; errors.push(`${t('monitor.documentTask')}: ${describeFailure(documentResult.reason)}`) }
  if (configResult.status === 'fulfilled') config.value = configResult.value
  else { config.value = null; errors.push(`${t('monitor.localModel')}: ${describeFailure(configResult.reason)}`) }
  overviewError.value = errors.length ? t('monitor.overviewLoadFailed', { details: errors.join(' · ') }) : ''
  loading.value = false
}

async function loadLogs(): Promise<void> {
  const source = logsSource.value
  const requestId = ++logsRequestSeq
  logsLoading.value = true
  logError.value = ''
  logs.value = []
  logsLoadedFor.value = null
  try {
    let result: LogLinesResult
    if (source === 'translation') result = await api.taskLogs(500)
    else if (source === 'model') result = await api.localModelLogs(500)
    else result = await api.serverLogs(500)
    if (requestId !== logsRequestSeq) return
    logs.value = result.lines || []
    logsLoadedFor.value = source
    if (result.exists === false) logError.value = t('monitor.logsUnavailable')
  } catch (error) {
    if (requestId !== logsRequestSeq) return
    logError.value = error instanceof Error ? error.message : String(error)
  } finally {
    if (requestId === logsRequestSeq) logsLoading.value = false
  }
}

watch(logsSource, () => { void loadLogs() })
onMounted(() => {
  void refreshOverview()
  void loadLogs()
  pollId = setInterval(() => { void refreshOverview() }, 5000)
})
onUnmounted(() => {
  if (pollId) clearInterval(pollId)
  clearCopiedTimer()
})

const filteredLogs = computed(() => logs.value.filter((line) => {
  const text = line.toLowerCase()
  if (search.value.trim() && !text.includes(search.value.trim().toLowerCase())) return false
  if (severity.value === 'error' && !/error|failed|exception|fatal|失败|错误/i.test(line)) return false
  if (severity.value === 'warning' && !/warn|warning|警告/i.test(line)) return false
  if (severity.value === 'info' && /error|failed|exception|fatal|失败|错误|warn|warning|警告/i.test(line)) return false
  return true
}))

// 展示中的日志必须仍然属于当前选中的日志源，复制/下载才不会拿着旧内容套新文件名。
const logsReady = computed(() => !logsLoading.value
  && logsLoadedFor.value !== null
  && logsLoadedFor.value === logsSource.value
  && filteredLogs.value.length > 0)

const localState = computed(() => config.value?.local || null)
const localStateLabel = computed(() => {
  if (!localState.value?.available) return t('monitor.localNotConfigured')
  if (localState.value.healthy === true) return t('monitor.localHealthy')
  if (localState.value.healthy === false) return t('monitor.localNotReady')
  return localState.value.active ? t('monitor.localActive') : t('monitor.localIdle')
})
const translationSpeed = computed(() => translation.value?.speed ?? translation.value?.rate)
const documentSpeed = computed(() => documentTask.value?.rate)
const lastSample = computed(() => metrics.value?.sampled_at
  ? new Date(metrics.value.sampled_at * 1000).toLocaleTimeString()
  : t('common.unavailable'))

function duration(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return t('common.unavailable')
  const seconds = Math.floor(Math.max(0, value))
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return days ? `${days}d ${hours}h` : hours ? `${hours}h ${minutes}m` : `${minutes}m`
}

function percent(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? t('common.unavailable') : `${Math.round(value)}%`
}

function clearCopiedTimer(): void {
  if (copiedTimer !== undefined) {
    window.clearTimeout(copiedTimer)
    copiedTimer = undefined
  }
}

async function copyLogs(): Promise<void> {
  if (!logsReady.value) return
  copyError.value = ''
  try {
    await navigator.clipboard.writeText(filteredLogs.value.join('\n'))
    copied.value = true
    clearCopiedTimer()
    copiedTimer = window.setTimeout(() => { copied.value = false; copiedTimer = undefined }, 1800)
  } catch {
    clearCopiedTimer()
    copied.value = false
    copyError.value = t('monitor.copyFailed')
  }
}

function downloadLogs(): void {
  if (!logsReady.value) return
  downloadTextFile(filteredLogs.value.join('\n'), `mollibrary-${logsSource.value}-logs.txt`)
}
</script>

<template>
  <div class="mx-auto max-w-7xl space-y-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="font-display text-xl font-semibold text-ink">{{ t('monitor.title') }}</h2>
        <p class="text-sm text-ink-soft">{{ t('monitor.subtitle') }}</p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <WorkspaceTabs
          :tabs="[
            { to: '/settings', routeName: 'settings', label: t('settings.tabSettings') },
            { to: '/monitor', routeName: 'monitor', label: t('settings.tabMonitor') },
          ]"
        />
        <Button variant="outline" :disabled="loading" @click="refreshOverview(); loadLogs()">
          <RefreshCw class="size-4" :class="loading ? 'animate-spin' : ''" />{{ t('common.refresh') }}
        </Button>
      </div>
    </header>

    <p class="text-xs text-ink-soft">{{ t('monitor.sampledAt', { time: lastSample }) }}</p>
    <p v-if="overviewError" role="alert" class="rounded-md border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">{{ overviewError }}</p>
    <p v-if="metrics?.metrics_error" class="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">{{ metrics.metrics_error }}</p>

    <section class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4" :aria-label="t('monitor.hostMetrics')">
      <Card>
        <CardHeader class="pb-2"><CardDescription class="flex items-center gap-2"><Cpu class="size-4" />{{ t('monitor.cpu') }}</CardDescription><CardTitle class="text-2xl">{{ percent(metrics?.cpu_percent) }}</CardTitle></CardHeader>
        <CardContent><Progress v-if="metrics?.cpu_percent != null" :model-value="metrics.cpu_percent" /><p class="mt-2 text-xs text-ink-soft">{{ t('monitor.cpuHint') }}</p></CardContent>
      </Card>
      <Card>
        <CardHeader class="pb-2"><CardDescription class="flex items-center gap-2"><MemoryStick class="size-4" />{{ t('monitor.memory') }}</CardDescription><CardTitle class="text-2xl">{{ percent(metrics?.memory?.percent) }}</CardTitle></CardHeader>
        <CardContent><Progress v-if="metrics?.memory" :model-value="metrics.memory.percent" /><p class="mt-2 text-xs text-ink-soft">{{ metrics?.memory ? `${formatSize(metrics.memory.used_bytes)} / ${formatSize(metrics.memory.total_bytes)}` : t('common.unavailable') }}</p></CardContent>
      </Card>
      <Card>
        <CardHeader class="pb-2"><CardDescription class="flex items-center gap-2"><HardDrive class="size-4" />{{ t('monitor.disk') }}</CardDescription><CardTitle class="text-2xl">{{ percent(metrics?.disk?.percent) }}</CardTitle></CardHeader>
        <CardContent><Progress v-if="metrics?.disk" :model-value="metrics.disk.percent" /><p class="mt-2 truncate text-xs text-ink-soft" :title="metrics?.disk?.path">{{ metrics?.disk ? `${formatSize(metrics.disk.used_bytes)} / ${formatSize(metrics.disk.total_bytes)}` : t('common.unavailable') }}</p></CardContent>
      </Card>
      <Card>
        <CardHeader class="pb-2"><CardDescription class="flex items-center gap-2"><Server class="size-4" />{{ t('monitor.uptime') }}</CardDescription><CardTitle class="text-2xl">{{ duration(metrics?.server_uptime_seconds) }}</CardTitle></CardHeader>
        <CardContent><p class="text-xs text-ink-soft">{{ t('monitor.uptimeHint') }}</p></CardContent>
      </Card>
    </section>

    <section class="grid gap-4 xl:grid-cols-2">
      <Card>
        <CardHeader><CardTitle class="flex items-center gap-2"><Activity class="size-4" />{{ t('monitor.gpu') }}</CardTitle><CardDescription>{{ metrics?.gpu?.available ? t('monitor.gpuAvailable') : (metrics?.gpu?.reason || t('common.unavailable')) }}</CardDescription></CardHeader>
        <CardContent v-if="metrics?.gpu?.available" class="space-y-3">
          <div v-for="gpu in metrics.gpu.devices" :key="gpu.name" class="rounded-md border border-line p-3">
            <p class="font-medium">{{ gpu.name }}</p>
            <p class="mt-1 text-sm text-ink-soft">{{ t('monitor.gpuUtilization') }}: {{ percent(gpu.utilization_percent) }} · {{ t('monitor.gpuMemory') }}: {{ gpu.memory_used_bytes == null || gpu.memory_total_bytes == null ? t('common.unavailable') : `${formatSize(gpu.memory_used_bytes)} / ${formatSize(gpu.memory_total_bytes)}` }} · {{ t('monitor.temperature') }}: {{ gpu.temperature_c == null ? t('common.unavailable') : `${gpu.temperature_c} °C` }}</p>
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle class="flex items-center gap-2"><Cpu class="size-4" />{{ t('monitor.localModel') }}</CardTitle><CardDescription>{{ t('monitor.localModelHint') }}</CardDescription></CardHeader>
        <CardContent class="space-y-2 text-sm">
          <p>{{ t('monitor.state') }}: <strong>{{ localStateLabel }}</strong></p>
          <p>{{ t('monitor.model') }}: {{ localState?.model_label || localState?.model_key || localState?.model_name || t('common.unavailable') }}</p>
          <p>{{ t('monitor.device') }}: {{ localState?.device_label || t('common.unavailable') }}</p>
          <p v-if="localState?.probe">{{ t('monitor.probe') }}: {{ localState.probe }}</p>
        </CardContent>
      </Card>
    </section>

    <section class="grid gap-4 md:grid-cols-2">
      <Card>
        <CardHeader><CardTitle>{{ t('monitor.translationTask') }}</CardTitle></CardHeader>
        <CardContent class="space-y-1 text-sm">
          <p>{{ t('monitor.state') }}: {{ translation?.state || t('monitor.idle') }}</p>
          <p>{{ t('monitor.task') }}: {{ translation?.book || t('common.unavailable') }}</p>
          <p>{{ t('monitor.speed') }}: {{ translationSpeed == null ? t('common.unavailable') : `${translationSpeed} ${t('monitor.translationUnit')}` }}</p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle>{{ t('monitor.documentTask') }}</CardTitle></CardHeader>
        <CardContent class="space-y-1 text-sm">
          <p>{{ t('monitor.state') }}: {{ documentTask?.state || t('monitor.idle') }}</p>
          <p>{{ t('monitor.task') }}: {{ documentTask?.title || t('common.unavailable') }}</p>
          <p>{{ t('monitor.speed') }}: {{ documentSpeed == null ? t('common.unavailable') : `${documentSpeed} ${t('monitor.documentUnit')}` }}</p>
        </CardContent>
      </Card>
    </section>

    <Card>
      <CardHeader>
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div><CardTitle>{{ t('monitor.logs') }}</CardTitle><CardDescription>{{ t('monitor.logsHint') }}</CardDescription></div>
          <div class="flex flex-wrap gap-2">
            <select v-model="logsSource" class="rounded-md border border-line bg-panel px-3 py-2 text-sm">
              <option value="server">{{ t('monitor.serverLogs') }}</option>
              <option value="translation">{{ t('monitor.translationLogs') }}</option>
              <option value="model">{{ t('monitor.modelLogs') }}</option>
            </select>
            <Button variant="outline" size="sm" :disabled="!logsReady" @click="copyLogs"><Clipboard class="size-4" />{{ copied ? t('common.copied') : t('monitor.copyLogs') }}</Button>
            <Button variant="outline" size="sm" :disabled="!logsReady" @click="downloadLogs"><Download class="size-4" />{{ t('monitor.downloadLogs') }}</Button>
          </div>
        </div>
      </CardHeader>
      <CardContent class="space-y-3">
        <div class="grid gap-2 sm:grid-cols-[minmax(0,1fr)_12rem]">
          <label class="relative"><Search class="absolute left-3 top-2.5 size-4 text-ink-soft" /><input v-model="search" class="w-full rounded-md border border-line bg-panel py-2 pl-9 pr-3 text-sm" :placeholder="t('monitor.searchLogs')" /></label>
          <select v-model="severity" class="rounded-md border border-line bg-panel px-3 py-2 text-sm">
            <option value="all">{{ t('monitor.levelAll') }}</option><option value="error">{{ t('monitor.levelError') }}</option><option value="warning">{{ t('monitor.levelWarning') }}</option><option value="info">{{ t('monitor.levelInfo') }}</option>
          </select>
        </div>
        <p v-if="logError" class="text-sm text-red-700" role="alert">{{ logError }}</p>
        <p v-if="copyError" class="text-sm text-red-700" role="alert">{{ copyError }}</p>
        <div class="max-h-[28rem] overflow-auto rounded-md bg-[#17211b] p-3 font-mono text-xs text-[#e9efe9]" aria-live="polite">
          <p v-if="!filteredLogs.length" class="text-[#aeb9b0]">{{ t('monitor.noLogs') }}</p>
          <pre v-for="(line, index) in filteredLogs" :key="`${index}-${line}`" class="whitespace-pre-wrap break-all">{{ line }}</pre>
        </div>
      </CardContent>
    </Card>
  </div>
</template>
