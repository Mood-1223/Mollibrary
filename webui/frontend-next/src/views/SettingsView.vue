<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { CircleOff, Download, ExternalLink, Flower2, FolderOpen, Languages, Moon, RefreshCw, Snowflake, Sparkles, Sun, Trash2, Upload } from 'lucide-vue-next'
import WorkspaceTabs from '../components/WorkspaceTabs.vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { api, documentApi, type AppConfig, type CacheInventory, type ConfigUpdatePayload, type ServerInfo, type TailscaleAccess } from '../api'
import { useUiStore } from '../stores/ui'
import { formatSize } from '../utils/format'
import { sanitizeApiBaseForBackup } from '../lib/settings-backup'
import { epubcheckState, locationRows } from '../lib/settings-diagnostics'

const { t } = useI18n()
const router = useRouter()
const ui = useUiStore()
const serverInfo = ref<ServerInfo | null>(null)
const documentInfo = ref<Record<string, unknown> | null>(null)
const config = ref<AppConfig | null>(null)
const cache = ref<CacheInventory>({ books: [], grand_total: 0 })
const localModel = ref<Awaited<ReturnType<typeof api.localModelHealth>> | null>(null)
const loading = ref(false)
const tailscale = ref<TailscaleAccess | null>(null)
const tailscaleError = ref('')
const savingTailscale = ref(false)
const clearing = ref(false)
const importBusy = ref(false)
const error = ref('')
const notice = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const clearTarget = ref<{ all: boolean; name?: string } | null>(null)

const calibre = computed(() => serverInfo.value?.calibre as { available?: boolean; version?: string | null } | undefined)
const openEnabled = computed(() => serverInfo.value?.local_open === true)
const proxyLabel = computed(() => config.value?.proxy ? t('settings.proxyConfigured') : t('settings.proxyTaskOnly'))
const epubcheck = computed(() => epubcheckState(serverInfo.value?.epubcheck))
const locations = computed(() => locationRows(serverInfo.value?.locations))

function failure(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause)
}

async function refresh(): Promise<void> {
  loading.value = true
  error.value = ''
  tailscaleError.value = ''
  const results = await Promise.allSettled([
    api.info(), documentApi.info(), api.config(), api.cache(), api.localModelHealth(), api.tailscaleAccess(),
  ])
  if (results[0].status === 'fulfilled') serverInfo.value = results[0].value
  if (results[1].status === 'fulfilled') documentInfo.value = results[1].value
  if (results[2].status === 'fulfilled') config.value = results[2].value
  if (results[3].status === 'fulfilled') cache.value = results[3].value
  if (results[4].status === 'fulfilled') localModel.value = results[4].value
  if (results[5].status === 'fulfilled') tailscale.value = results[5].value
  else tailscaleError.value = failure(results[5].reason)
  const failed = results.slice(0, 5).find((result) => result.status === 'rejected')
  if (failed?.status === 'rejected') error.value = failure(failed.reason)
  loading.value = false
}

async function toggleTailscale(): Promise<void> {
  if (!tailscale.value?.editable || savingTailscale.value) return
  savingTailscale.value = true
  tailscaleError.value = ''
  try {
    tailscale.value = await api.saveTailscaleAccess(!tailscale.value.enabled)
  } catch (cause) { tailscaleError.value = failure(cause) }
  finally { savingTailscale.value = false }
}

async function clearCache(): Promise<void> {
  if (!clearTarget.value) return
  clearing.value = true
  try {
    cache.value = await api.clearCache(clearTarget.value.all ? { all: true } : { name: clearTarget.value.name })
    notice.value = clearTarget.value.all ? t('settings.cacheClearedAll') : t('settings.cacheClearedOne')
    clearTarget.value = null
  } catch (cause) { error.value = failure(cause) }
  finally { clearing.value = false }
}

async function reveal(directory: 'books' | 'runs' | 'documents'): Promise<void> {
  error.value = ''
  if (!openEnabled.value) { error.value = t('settings.openFolderUnavailable'); return }
  try { await api.revealDirectory(directory); notice.value = t('settings.folderOpened') }
  catch (cause) { error.value = failure(cause) }
}

function safeExportPayload(value: AppConfig): ConfigUpdatePayload {
  return {
    model_source: value.model_source,
    language: value.language,
    source_language: value.source_language,
    cloud: {
      api_base: sanitizeApiBaseForBackup(value.cloud.api_base),
      model_name: value.cloud.model_name,
      api_style: value.cloud.api_style === 'openai' || value.cloud.api_style === 'anthropic' ? value.cloud.api_style : 'auto',
    },
    temperature: value.temperature,
    prompt: value.prompt,
    translation_profile: value.translation_profile === 'inst_trans'
      || value.translation_profile === 'hymt_fast'
      || value.translation_profile === 'hymt_literary'
      ? value.translation_profile : 'standard',
    max_segment_chars: value.max_segment_chars,
    single_sentence: value.single_sentence,
    glossary: value.glossary,
    use_context: value.use_context,
    single_translate: value.single_translate,
    translation_first: value.translation_first,
    translate_tags: value.translate_tags,
    translation_style: value.translation_style,
  }
}

function exportConfig(): void {
  if (!config.value) return
  const payload = {
    schema_version: 1,
    exported_at: new Date().toISOString(),
    settings: safeExportPayload(config.value),
  }
  const blob = new Blob([`${JSON.stringify(payload, null, 2)}\n`], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = 'mollibrary-settings.json'
  document.body.append(anchor)
  anchor.click()
  anchor.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  notice.value = t('settings.exportReady')
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function validateImport(value: unknown): ConfigUpdatePayload {
  const root = objectValue(value)
  const source = objectValue(root?.settings) || root
  if (!source) throw new Error(t('settings.invalidConfig'))
  const payload: ConfigUpdatePayload = {}
  if (source.model_source === 'cloud' || source.model_source === 'local') payload.model_source = source.model_source
  for (const key of ['language', 'source_language'] as const) {
    if (source[key] !== undefined) {
      if (typeof source[key] !== 'string' || source[key].length > 64
        || !/^(?:auto|[a-z]{2,3}(?:-[a-z0-9]{2,8})*)$/i.test(source[key])) {
        throw new Error(t('settings.invalidConfig'))
      }
      payload[key] = source[key]
    }
  }
  const cloud = objectValue(source.cloud)
  if (cloud) {
    const cloudPatch: NonNullable<ConfigUpdatePayload['cloud']> = {}
    for (const key of ['api_base', 'model_name'] as const) {
      const value = cloud[key]
      if (value === undefined) continue
      if (typeof value !== 'string' || value.length > 2048) throw new Error(t('settings.invalidConfig'))
      if (key === 'api_base') {
        const sanitized = sanitizeApiBaseForBackup(value)
        if (value.trim() && !sanitized) throw new Error(t('settings.invalidConfig'))
        cloudPatch[key] = sanitized
      } else cloudPatch[key] = value
    }
    if (cloud.api_style !== undefined) {
      if (!['auto', 'openai', 'anthropic'].includes(String(cloud.api_style))) throw new Error(t('settings.invalidConfig'))
      cloudPatch.api_style = cloud.api_style as 'auto' | 'openai' | 'anthropic'
    }
    payload.cloud = cloudPatch
  }
  if (source.temperature !== undefined) {
    const temperature = Number(source.temperature)
    if (!Number.isFinite(temperature) || temperature < 0 || temperature > 2) throw new Error(t('settings.invalidConfig'))
    payload.temperature = temperature
  }
  if (source.max_segment_chars !== undefined) {
    const length = Number(source.max_segment_chars)
    if (!Number.isInteger(length) || length < 0 || length > 5000) throw new Error(t('settings.invalidConfig'))
    payload.max_segment_chars = length
  }
  if (source.translation_profile !== undefined) {
    if (!['standard', 'inst_trans', 'hymt_fast', 'hymt_literary'].includes(String(source.translation_profile))) throw new Error(t('settings.invalidConfig'))
    payload.translation_profile = source.translation_profile as ConfigUpdatePayload['translation_profile']
  }
  for (const key of ['single_sentence', 'glossary', 'use_context', 'single_translate', 'translation_first'] as const) {
    if (source[key] !== undefined) {
      if (typeof source[key] !== 'boolean') throw new Error(t('settings.invalidConfig'))
      payload[key] = source[key]
    }
  }
  for (const key of ['prompt', 'translate_tags', 'translation_style'] as const) {
    if (source[key] !== undefined) {
      if (typeof source[key] !== 'string') throw new Error(t('settings.invalidConfig'))
      payload[key] = source[key]
    }
  }
  return payload
}

async function importConfig(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  importBusy.value = true
  error.value = ''
  try {
    if (file.size > 2_000_000) throw new Error(t('settings.invalidConfig'))
    const payload = validateImport(JSON.parse(await file.text()))
    await api.saveConfig(payload)
    notice.value = t('settings.importReady')
    await refresh()
  } catch (cause) { error.value = failure(cause) }
  finally { importBusy.value = false; input.value = '' }
}

onMounted(() => { void refresh() })
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <header class="flex flex-wrap items-end justify-between gap-3">
      <div><p class="text-xs font-semibold uppercase tracking-wide text-pine">{{ t('settings.eyebrow') }}</p><h2 class="mt-1 font-display text-2xl font-semibold text-ink">{{ t('settings.title') }}</h2><p class="mt-1 text-sm text-ink-soft">{{ t('settings.subtitle') }}</p></div>
      <div class="flex flex-wrap items-center gap-2">
        <WorkspaceTabs
          :tabs="[
            { to: '/settings', routeName: 'settings', label: t('settings.tabSettings') },
            { to: '/monitor', routeName: 'monitor', label: t('settings.tabMonitor') },
          ]"
        />
        <Button variant="outline" :disabled="loading" @click="refresh"><RefreshCw class="mr-2 h-4 w-4" />{{ t('common.refresh') }}</Button>
      </div>
    </header>

    <div v-if="error" role="alert" class="rounded-md border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">{{ error }}</div>
    <div v-if="notice" role="status" class="rounded-md border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-pine">{{ notice }}</div>

    <div class="grid gap-5 lg:grid-cols-2">
      <Card>
        <CardHeader><CardTitle>{{ t('settings.appearance') }}</CardTitle><CardDescription>{{ t('settings.appearanceHint') }}</CardDescription></CardHeader>
        <CardContent class="space-y-3">
          <div class="flex flex-wrap gap-2">
            <Button variant="outline" @click="ui.toggleTheme()"> <Sun v-if="ui.theme === 'dark'" class="mr-2 h-4 w-4" /><Moon v-else class="mr-2 h-4 w-4" />{{ ui.theme === 'dark' ? t('settings.lightTheme') : t('settings.darkTheme') }}</Button>
            <Button variant="outline" @click="ui.toggleLocale()"><Languages class="mr-2 h-4 w-4" />{{ ui.locale === 'zh-CN' ? 'English' : '简体中文' }}</Button>
            <Button variant="outline" @click="router.push('/models')">{{ t('settings.openModelSettings') }}<ExternalLink class="ml-2 h-4 w-4" /></Button>
            <Button variant="outline" @click="router.push('/layout')">{{ t('settings.openLayoutSettings') }}<ExternalLink class="ml-2 h-4 w-4" /></Button>
          </div>
          <div class="flex flex-wrap items-center gap-2 border-t border-line/60 pt-3">
            <span class="text-xs font-medium text-ink-soft">{{ t('settings.effectLabel') }}:</span>
            <Button size="sm" :variant="ui.effect === 'antigravity' ? 'default' : 'outline'" @click="ui.setEffect('antigravity')"><Sparkles class="mr-1.5 h-3.5 w-3.5" />{{ t('shell.effectAntigravity') }}</Button>
            <Button size="sm" :variant="ui.effect === 'snow' ? 'default' : 'outline'" @click="ui.setEffect('snow')"><Snowflake class="mr-1.5 h-3.5 w-3.5" />{{ t('shell.effectSnow') }}</Button>
            <Button size="sm" :variant="ui.effect === 'acg' ? 'default' : 'outline'" @click="ui.setEffect('acg')"><Flower2 class="mr-1.5 h-3.5 w-3.5" />{{ t('shell.effectAcg') }}</Button>
            <Button size="sm" :variant="ui.effect === 'off' ? 'default' : 'outline'" @click="ui.setEffect('off')"><CircleOff class="mr-1.5 h-3.5 w-3.5" />{{ t('shell.effectOff') }}</Button>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>{{ t('settings.environment') }}</CardTitle><CardDescription>{{ t('settings.environmentHint') }}</CardDescription></CardHeader>
        <CardContent class="space-y-2 text-sm">
          <div class="flex justify-between gap-3"><span class="text-ink-soft">{{ t('settings.webuiVersion') }}</span><span class="text-ink">{{ serverInfo?.version || '—' }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">Python</span><span class="text-ink">{{ serverInfo?.python || '—' }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">{{ t('settings.calibre') }}</span><span :class="calibre?.available ? 'text-pine' : 'text-ink-soft'">{{ calibre?.available ? `${t('settings.available')} ${calibre.version || ''}` : t('settings.missing') }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">{{ t('settings.epubcheck') }}</span><span :class="epubcheck.ok ? 'text-pine' : 'text-ink-soft'">{{ epubcheck.ok ? `${t(epubcheck.key)} ${epubcheck.version || ''}` : t(epubcheck.key) }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">PyMuPDF</span><span :class="documentInfo?.pymupdf ? 'text-pine' : 'text-ink-soft'">{{ documentInfo?.pymupdf ? t('settings.available') : t('settings.missing') }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">RapidOCR / ONNX</span><span :class="documentInfo?.rapidocr && documentInfo?.onnxruntime ? 'text-pine' : 'text-ink-soft'">{{ documentInfo?.rapidocr && documentInfo?.onnxruntime ? t('settings.available') : t('settings.missing') }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">{{ t('settings.tesseract') }}</span><span :class="documentInfo?.tesseract ? 'text-pine' : 'text-ink-soft'">{{ documentInfo?.tesseract ? t('settings.available') : t('settings.missing') }}</span></div>
          <div class="flex justify-between gap-3"><span class="text-ink-soft">{{ t('settings.localModel') }}</span><span :class="localModel?.healthy ? 'text-pine' : 'text-ink-soft'">{{ localModel?.healthy ? t('settings.modelHealthy') : localModel?.available ? t('settings.modelNotReady') : t('settings.modelNotConfigured') }}</span></div>
        </CardContent>
      </Card>
    </div>

    <Card>
      <CardHeader><CardTitle>{{ t('settings.locations') }}</CardTitle><CardDescription>{{ t('settings.locationsHint') }}</CardDescription></CardHeader>
      <CardContent class="space-y-3">
        <div v-if="!locations.length" class="rounded-md bg-panel-soft px-4 py-6 text-center text-sm text-ink-soft">{{ t('settings.locationsUnavailable') }}</div>
        <div v-for="row in locations" :key="row.key" class="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 rounded-md border border-line p-3">
          <div class="min-w-0 flex-1">
            <p class="text-xs text-ink-soft">{{ t(row.labelKey) }}</p>
            <p v-if="row.path" class="mt-1 break-all font-mono text-xs text-ink">{{ row.path }}</p>
            <p v-else class="mt-1 text-xs text-ink-soft">{{ t('settings.pathNotConfigured') }}</p>
            <p v-if="row.path && !row.exists" class="mt-1 text-xs text-danger/80">{{ t('settings.pathMissing') }}</p>
          </div>
          <Button v-if="row.openable" class="shrink-0" size="sm" variant="outline" :disabled="!openEnabled" @click="reveal(row.key as 'books' | 'runs' | 'documents')"><FolderOpen class="mr-2 h-3.5 w-3.5" />{{ t('settings.openFolder') }}</Button>
        </div>
        <p class="text-xs text-ink-soft">{{ openEnabled ? t('settings.folderOpenEnabled') : t('settings.folderOpenDisabled', { reason: serverInfo?.local_open_reason || t('settings.remoteOrHeadless') }) }}</p>
      </CardContent>
    </Card>

    <div class="grid gap-5 lg:grid-cols-2">
      <Card>
        <CardHeader><CardTitle>{{ t('settings.network') }}</CardTitle><CardDescription>{{ t('settings.networkHint') }}</CardDescription></CardHeader>
        <CardContent class="space-y-2 text-sm text-ink-soft">
          <p>{{ t('settings.proxyLabel') }}: <span class="font-medium text-ink">{{ proxyLabel }}</span></p>
          <p>{{ t('settings.localFolderStatus') }}: <span class="font-medium text-ink">{{ serverInfo?.local_open ? t('settings.localFolderEnabled') : t('settings.statusUnavailable') }}</span></p>
          <div class="space-y-2 border-t border-line pt-3">
            <p class="font-medium text-ink">{{ t('settings.tailscaleTitle') }}</p>
            <p>{{ t('settings.tailscaleHint') }}</p>
            <p v-if="loading" role="status">{{ t('common.loading') }}</p>
            <p v-if="tailscaleError" class="text-danger" role="alert">{{ tailscaleError }}</p>
            <template v-if="tailscale">
              <p v-if="!tailscale.supported">{{ t('settings.tailscaleBindConflict') }}</p>
              <p v-else-if="!tailscale.editable">{{ t('settings.tailscaleLocalOnly') }}</p>
              <p v-if="!tailscale.url">{{ t('settings.tailscaleMissing') }}</p>
              <p v-if="tailscale.enabled !== tailscale.active" role="status">{{ t('settings.tailscaleRestart') }}</p>
              <p v-if="tailscale.active && tailscale.url">
                <a :href="tailscale.url" class="text-pine underline">{{ tailscale.url }}</a>
              </p>
              <Button
                v-if="tailscale.editable"
                variant="outline" size="sm"
                :disabled="loading || savingTailscale || (!tailscale.url && !tailscale.enabled)"
                @click="toggleTailscale"
              >{{ savingTailscale ? t('common.loading') : t(tailscale.enabled ? 'settings.tailscaleDisable' : 'settings.tailscaleEnable') }}</Button>
            </template>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>{{ t('settings.configBackup') }}</CardTitle><CardDescription>{{ t('settings.configBackupHint') }}</CardDescription></CardHeader>
        <CardContent class="space-y-3">
          <div class="flex flex-wrap gap-2"><Button variant="outline" :disabled="!config" @click="exportConfig"><Download class="mr-2 h-4 w-4" />{{ t('settings.exportConfig') }}</Button><Button variant="outline" :disabled="importBusy" @click="fileInput?.click()"><Upload class="mr-2 h-4 w-4" />{{ importBusy ? t('settings.importing') : t('settings.importConfig') }}</Button><input ref="fileInput" class="hidden" type="file" accept="application/json,.json" @change="importConfig" /></div>
          <p class="text-xs text-ink-soft">{{ t('settings.secretOmitted') }}</p>
          <div class="flex flex-wrap gap-2 text-xs"><Button variant="ghost" size="sm" @click="router.push('/models')">{{ t('settings.manageModel') }}<ExternalLink class="ml-1 h-3 w-3" /></Button><Button variant="ghost" size="sm" @click="router.push('/schedule')">{{ t('settings.manageSchedule') }}<ExternalLink class="ml-1 h-3 w-3" /></Button></div>
        </CardContent>
      </Card>
    </div>

    <Card>
      <CardHeader class="flex-row items-center justify-between gap-3"><div><CardTitle>{{ t('settings.cache') }}</CardTitle><CardDescription>{{ t('settings.cacheHint') }}</CardDescription></div><div class="flex items-center gap-2"><span class="text-sm text-ink-soft">{{ formatSize(cache.grand_total) }}</span><Button variant="destructive" size="sm" :disabled="!cache.books.length || clearing" @click="clearTarget = { all: true }"><Trash2 class="mr-2 h-4 w-4" />{{ t('settings.clearAll') }}</Button></div></CardHeader>
      <CardContent class="space-y-2">
        <div v-for="row in cache.books" :key="row.name" class="flex flex-wrap items-center justify-between gap-3 rounded-md border border-line p-3"><div class="min-w-0"><p class="break-all text-sm font-medium text-ink">{{ row.name }}</p><p class="mt-1 text-xs text-ink-soft">{{ t('settings.cacheParts', { checkpoint: formatSize(row.bin?.size || 0), glossary: formatSize(row.terms?.size || 0), temp: formatSize(row.temp.reduce((sum, item) => sum + item.size, 0)) }) }}</p></div><div class="flex items-center gap-2"><span class="text-xs text-ink-soft">{{ formatSize(row.total) }}</span><Button size="icon-sm" variant="ghost" :aria-label="t('settings.clearBookCache', { name: row.name })" @click="clearTarget = { all: false, name: row.name }"><Trash2 class="h-4 w-4 text-danger" /></Button></div></div>
        <p v-if="!cache.books.length" class="rounded-md bg-panel-soft px-4 py-6 text-center text-sm text-ink-soft">{{ t('settings.noCache') }}</p>
        <p class="text-xs text-ink-soft">{{ t('settings.cacheSafety') }}</p>
      </CardContent>
    </Card>

    <div v-if="clearTarget" class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
      <Card class="w-full max-w-lg"><CardHeader><CardTitle>{{ clearTarget.all ? t('settings.confirmClearAll') : t('settings.confirmClearOne') }}</CardTitle><CardDescription>{{ t('settings.clearWarning') }}</CardDescription></CardHeader><CardContent class="space-y-4"><p v-if="clearTarget.name" class="break-all rounded bg-panel-soft p-3 text-sm text-ink">{{ clearTarget.name }}</p><div class="flex justify-end gap-2"><Button variant="outline" :disabled="clearing" @click="clearTarget = null">{{ t('common.cancel') }}</Button><Button variant="destructive" :disabled="clearing" @click="clearCache"><Trash2 class="mr-2 h-4 w-4" />{{ clearing ? t('settings.clearing') : t('settings.confirm') }}</Button></div></CardContent></Card>
    </div>
  </div>
</template>
