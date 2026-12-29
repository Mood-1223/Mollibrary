<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { BookOpen, Cpu, Download, ExternalLink, FolderOpen, Languages, LoaderCircle, Play, Square, Wifi, WifiOff } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import GlossaryEditor from '../components/GlossaryEditor.vue'
import WorkspaceTabs from '../components/WorkspaceTabs.vue'
import {
  api, downloadUrl, type ResumeState,
  type AppConfig, type BookMeta, type BookRow, type CloudProfile, type LanguageRow,
  type LocalModelHealth, type OutputRow, type TaskStartPayload,
} from '../api'
import { isConvertibleOutput } from '../lib/bilingual-outputs'
import { buildOnlyFilelist, buildTranslatePayload } from '../lib/translate-payload'
import { errorMessage } from '../stores/library'
import { useLocalModelStore } from '../stores/local-model'
import { useTaskStore } from '../stores/task'
import { formatSize, formatTimestamp } from '../utils/format'

type ResumeChoice = 'auto' | 'force' | 'fresh'
type SegmentChoice = '100' | '160' | '320' | '640' | 'custom' | 'off' | 'sentence'
type OrderChoice = 'original_first' | 'translation_first' | 'single'
type ProfileChoice = 'standard' | 'inst_trans' | 'hymt_fast' | 'hymt_literary'

const route = useRoute()
const { t } = useI18n()
const task = useTaskStore()
const localModel = useLocalModelStore()

const books = ref<BookRow[]>([])
const languages = ref<LanguageRow[]>([])
const config = ref<AppConfig | null>(null)
const localOpen = ref(false)
const calibreAvailable = ref<boolean | null>(null)
const exportingOutput = ref('')
const exportNotice = ref<{ kind: 'ok' | 'fail'; text: string } | null>(null)
const cloudProfiles = ref<CloudProfile[]>([])
const selectedCloudProfileId = ref('')
const switchingCloudProfile = ref(false)
const localHealthError = ref<LocalModelHealth | null>(null)
const localHealth = computed(() => localModel.health ?? localHealthError.value)
const localHealthLoading = computed(() => localModel.loadingHealth)
const localCatalog = computed(() => localModel.catalog)
const selectedLocalModelKey = ref('')
const localSetup = computed(() => localModel.setupStatus)
const switchingLocalModel = ref(false)
const meta = ref<BookMeta | null>(null)
const metaError = ref<string | null>(null)
const loading = ref(true)
const busy = ref(false)
const pageError = ref<string | null>(null)
const selectedChapters = ref<string[]>([])
const outputs = ref<OutputRow[]>([])
const outputsError = ref<string | null>(null)
let metaRequest = 0
const progress = ref<ResumeState | null>(null)
const progressSupported = ref(false)
const progressLoading = ref(false)
const progressError = ref('')
const confirmRestart = ref(false)
let progressRequest = 0

const form = reactive({
  book: '',
  model_source: 'cloud' as 'cloud' | 'local',
  language: 'zh-hans',
  source_language: 'auto',
  temperature: 1,
  translation_profile: 'standard' as ProfileChoice,
  max_segment_chars: 320,
  segment_choice: '320' as SegmentChoice,
  order: 'original_first' as OrderChoice,
  use_context: false,
  translate_tags: 'p',
  translation_style: '',
  prompt: '',
  proxy: '',
  trial: false,
  test_num: 10,
  resume: 'auto' as ResumeChoice,
  ja_ruby: false,
  ja_kana: true,
  ja_loans: true,
  ja_short_pairs: true,
  auto_export_azw3: false,
})

const selectedBook = computed(() => books.value.find((book) => book.name === form.book) ?? null)
// Enabling reviewed terms for one book must not start a batch scan for the next.
const glossaryChoices = reactive(new Map<string, boolean>())
const glossaryEnabled = computed({
  get: () => glossaryChoices.get(form.book) ?? !!config.value?.glossary,
  set: (enabled: boolean) => { glossaryChoices.set(form.book, enabled) },
})
const bookOutputs = computed(() => outputs.value.filter((output) =>
  output.book === form.book && !output.temp))
const isEpub = computed(() => selectedBook.value?.type.toLowerCase() === 'epub')
const isJapaneseBook = computed(() => {
  const b = selectedBook.value
  if (!b) return false
  return !!b.is_japanese
    || /^(ja|jpn)(-|_|$)/i.test(b.language ?? '')
    || /[\u3040-\u309f\u30a0-\u30ff]/.test(`${b.title ?? ''} ${b.name}`)
    || /^(ja|jpn)(-|_|$)/i.test(form.source_language)
})
const jaRubyDisabled = computed(() =>
  !isEpub.value || (form.order === 'single' && !/^(ja|jpn)(-|_|$)/i.test(form.language)))
const jaRubyInvalid = computed(() =>
  !jaRubyDisabled.value && form.ja_ruby && !form.ja_kana && !form.ja_loans)
const running = computed(() => ['running', 'stopping'].includes(task.status?.state ?? ''))
const taskPct = computed(() => {
  if (task.status?.state === 'completed') return 100
  if (task.status?.pct !== null && task.status?.pct !== undefined) return task.status.pct
  const total = task.status?.total ?? 0
  return total > 0 ? Math.min(100, (task.status?.done ?? 0) / total * 100) : 0
})
const stateLabel = computed(() => {
  const keys: Record<string, string> = {
    idle: 'studio.taskIdle', running: 'studio.taskRunning', stopping: 'studio.taskStopping',
    completed: 'studio.taskCompleted', failed: 'studio.taskFailed',
  }
  const state = task.status?.state ?? 'idle'
  return t(keys[state] ?? 'common.unavailable')
})
const activeLocalModelKey = computed(() =>
  localHealth.value?.model_key || config.value?.local?.model_key || localCatalog.value?.current || '')
const localSetupRunning = computed(() =>
  localSetup.value.state === 'running' || localSetup.value.state === 'stopping'
  || switchingLocalModel.value)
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
const localModelMismatch = computed(() =>
  form.model_source === 'local'
  && !!selectedLocalModelKey.value
  && !!activeLocalModelKey.value
  && selectedLocalModelKey.value !== activeLocalModelKey.value)
const startDisabled = computed(() =>
  loading.value || busy.value || running.value || !form.book || progressLoading.value
  || jaRubyInvalid.value
  || (!form.trial && (!!progressError.value || !!resumeProblem.value))
  || (form.model_source === 'cloud' && switchingCloudProfile.value)
  || (form.model_source === 'local' && (localHealthLoading.value || localSetupRunning.value
    || !localHealth.value?.available || !localHealth.value?.healthy || localModelMismatch.value)),
)
const modelSummary = computed(() => {
  if (form.model_source === 'local') {
    const key = activeLocalModelKey.value
    const item = localCatalog.value?.models.find((m) => m.key === key)
    return localHealth.value?.model_label || config.value?.local?.model_label || item?.label
      || key || localHealth.value?.model_name || config.value?.local?.model_name || '—'
  }
  return config.value?.cloud?.model_name || t('studio.defaultModel')
})

function setSegmentChoice(choice: SegmentChoice): void {
  form.segment_choice = choice
  if (choice === 'sentence') return
  if (choice === 'off') form.max_segment_chars = 0
  else if (choice !== 'custom') form.max_segment_chars = Number(choice)
  else if (form.max_segment_chars === 0 || [100, 160, 320, 640].includes(form.max_segment_chars)) {
    form.max_segment_chars = 480
  }
}

function applyConfig(value: Partial<AppConfig>): void {
  form.language = value.language || 'zh-hans'
  form.source_language = value.source_language || 'auto'
  form.temperature = value.temperature ?? 1
  form.translation_profile = 'standard'
  if (value.translation_profile && ['standard', 'inst_trans', 'hymt_fast', 'hymt_literary'].includes(value.translation_profile)) {
    form.translation_profile = value.translation_profile as ProfileChoice
  }
  form.max_segment_chars = value.max_segment_chars ?? 320
  form.segment_choice = value.single_sentence ? 'sentence'
    : [100, 160, 320, 640].includes(form.max_segment_chars)
      ? String(form.max_segment_chars) as SegmentChoice
      : form.max_segment_chars > 0 ? 'custom' : 'off'
  form.order = value.single_translate ? 'single'
    : value.translation_first ? 'translation_first' : 'original_first'
  form.use_context = !!value.use_context
  form.translate_tags = value.translate_tags || 'p'
  form.prompt = value.prompt || ''
  form.translation_style = value.translation_style || ''
}

async function loadOutputs(): Promise<void> {
  try {
    outputs.value = await api.outputs()
    outputsError.value = null
  } catch (err) {
    outputsError.value = errorMessage(err)
  }
}

async function loadData(): Promise<void> {
  loading.value = true
  pageError.value = null
  void loadOutputs()
  const [bookResult, languageResult, configResult, infoResult] = await Promise.allSettled([
    api.listBooks(),
    api.languages(),
    api.config(),
    typeof api.info === 'function' ? api.info() : Promise.resolve(null),
  ])
  if (infoResult.status === 'fulfilled' && infoResult.value) {
    localOpen.value = Boolean(infoResult.value.local_open)
    const calibre = infoResult.value.calibre as { available?: unknown } | undefined
    calibreAvailable.value = typeof calibre?.available === 'boolean' ? calibre.available : null
  }
  if (bookResult.status === 'fulfilled') books.value = bookResult.value
  else pageError.value = errorMessage(bookResult.reason)
  if (languageResult.status === 'fulfilled') languages.value = languageResult.value
  else if (!pageError.value) pageError.value = errorMessage(languageResult.reason)
  if (configResult.status === 'fulfilled') {
    config.value = configResult.value
    form.model_source = configResult.value.model_source === 'local' ? 'local' : 'cloud'
    applyConfig(configResult.value)
  } else if (!pageError.value) pageError.value = errorMessage(configResult.reason)

  progressSupported.value = infoResult.status === 'fulfilled' && !!infoResult.value?.progress_versions
  const routeBook = typeof route.query.book === 'string' ? route.query.book : ''
  form.book = books.value.some((book) => book.name === routeBook)
    ? routeBook
    : books.value.some((book) => book.name === form.book) ? form.book : (books.value[0]?.name ?? '')
  loading.value = false
  void loadCloudProfiles()
  if (form.model_source === 'local') await Promise.all([checkLocalHealth(), loadLocalCatalog(), refreshLocalSetupStatus()])
}

async function loadCloudProfiles(): Promise<void> {
  if (typeof api.cloudProfiles !== 'function') return
  try {
    const res = await api.cloudProfiles()
    cloudProfiles.value = res.profiles || []
    selectedCloudProfileId.value = res.active_id || ''
  } catch {
    // 非致命：保持只读摘要
  }
}

async function onCloudProfileChange(): Promise<void> {
  const id = selectedCloudProfileId.value
  if (!id || typeof api.activateCloudProfile !== 'function') return
  switchingCloudProfile.value = true
  pageError.value = null
  try {
    const res = await api.activateCloudProfile(id)
    cloudProfiles.value = res.profiles || []
    selectedCloudProfileId.value = res.active_id || ''
    config.value = await api.config()
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    switchingCloudProfile.value = false
  }
}

async function loadLocalCatalog(syncSelection = false): Promise<void> {
  try {
    const res = await localModel.refreshCatalog()
    if (res && (syncSelection || !selectedLocalModelKey.value)) {
      selectedLocalModelKey.value = res.current || res.default || ''
    }
  } catch {
    // 非致命：回落到健康接口返回的名称
  }
}

async function refreshLocalSetupStatus(): Promise<void> {
  await localModel.refreshSetupStatus()
}

async function switchLocalModel(): Promise<void> {
  if (!selectedLocalModelKey.value || typeof api.setupLocalModel !== 'function') return
  switchingLocalModel.value = true
  pageError.value = null
  try {
    const mode = localCatalog.value?.current_mode || 'auto'
    await localModel.startSetup(mode, selectedLocalModelKey.value)
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    switchingLocalModel.value = false
  }
}

watch(() => localModel.setupBusy, (busyNow, busyPrev) => {
  if (busyPrev && !busyNow) {
    void loadLocalCatalog(true)
    void api.config().then((v) => { config.value = v }).catch(() => {})
  }
})

async function loadMeta(bookName: string): Promise<void> {
  const requestId = ++metaRequest
  meta.value = null
  metaError.value = null
  selectedChapters.value = []
  if (!bookName || !books.value.some((book) => book.name === bookName && book.type.toLowerCase() === 'epub')) return
  try {
    const result = await api.bookMeta(bookName)
    if (requestId === metaRequest) meta.value = result
  } catch (err) {
    if (requestId === metaRequest) metaError.value = errorMessage(err)
  }
}

function applyProgress() {
  const saved = progress.value?.settings
  if (!saved || !Object.keys(saved).length) return
  // Never change the selected provider or endpoint while switching books.
  applyConfig({ ...config.value, ...saved })
  if (saved.glossary !== undefined) glossaryEnabled.value = saved.glossary
  if (saved.ja_ruby !== undefined) form.ja_ruby = !!saved.ja_ruby
  if (saved.ja_kana !== undefined) form.ja_kana = !!saved.ja_kana
  if (saved.ja_loans !== undefined) form.ja_loans = !!saved.ja_loans
  if (saved.ja_short_pairs !== undefined) form.ja_short_pairs = !!saved.ja_short_pairs
  if (saved.auto_export_azw3 !== undefined) form.auto_export_azw3 = !!saved.auto_export_azw3
  selectedChapters.value = saved.only_filelist?.split(',').filter(Boolean) ?? []
}

async function loadProgress() {
  const id = ++progressRequest
  const book = selectedBook.value
  confirmRestart.value = false
  progress.value = null
  progressError.value = ''
  progressLoading.value = false
  form.resume = 'auto'
  if (!book) return
  if (!progressSupported.value) {
    if (book.bin_done || book.has_temp || book.has_bilingual || book.bin_corrupted) progressError.value = t('resumePlan.upgrade')
    return
  }
  progressLoading.value = true
  try {
    const data = await api.progress(book.name)
    if (id !== progressRequest) return
    progress.value = data
    if (data.active) applyProgress()
  } catch (err) {
    if (id === progressRequest) progressError.value = errorMessage(err)
  } finally {
    if (id === progressRequest) progressLoading.value = false
  }
}

const continuing = computed(() => !!progress.value?.active && form.resume !== 'fresh' && !form.trial)
const resumeProblem = computed(() => {
  const state = progress.value
  if (!state || form.trial) return ''
  if (state.changed) return t('resumePlan.changed')
  if (form.resume === 'fresh') return ''
  if (state.corrupted) return t('resumePlan.damaged')
  if (!state.active) return ''
  const s = state.settings
  const name = form.model_source === 'local' ? localHealth.value?.model_name : config.value?.cloud?.model_name
  if ((s.model_source && s.model_source !== form.model_source) || (s.model_name && name && s.model_name !== name)
      || (s.local_model_key && activeLocalModelKey.value && s.local_model_key !== activeLocalModelKey.value))
    return t('resumePlan.model', { model: s.local_model_key || s.model_name || s.model_source })
  const current = buildPayload()
  const changes = (['language', 'source_language', 'translation_profile', 'max_segment_chars',
    'single_sentence', 'single_translate', 'translate_tags', 'only_filelist'] as const)
    .filter(key => s[key] !== undefined && current[key] !== s[key])
  return changes.length ? t('resumePlan.conflict', { fields: [...new Set(changes.map(key => t('resumePlan.' + key)))].join(' / ') }) : ''
})
const restartNeeded = computed(() => !form.trial && !continuing.value && progress.value
  && !!(progress.value.has_output || progress.value.has_temp || progress.value.count || progress.value.corrupted))

async function checkLocalHealth(): Promise<void> {
  localHealthError.value = null
  try {
    await localModel.refreshHealth()
  } catch (err) {
    localHealthError.value = { available: false, healthy: false, probe: 'error', models: [], hint: errorMessage(err) }
  }
}

// 任务从非完成态进入 completed 时刷新成品列表，让新产物立即可下载/试读。
watch(() => task.status?.state, (state, prev) => {
  if (state === 'completed' && prev !== 'completed') void loadOutputs()
  const book = selectedBook.value
  if (book && ['running', 'stopping'].includes(prev ?? '') && !running.value && !form.trial) void loadProgress()
  if (book && glossaryEnabled.value && ['running', 'stopping'].includes(prev ?? '') && !running.value) {
    void api.glossary(book.name).then(data => {
      book.terms_count = data.count
      book.terms_language = data.language
    }).catch(() => undefined)
  }
})
watch(() => form.book, (name) => {
  applyConfig(config.value ?? {})
  const jaEpub = isEpub.value && isJapaneseBook.value
  if (jaEpub) {
    if (!config.value?.single_sentence && (config.value?.max_segment_chars ?? 320) >= 320) {
      setSegmentChoice('160')
    }
    form.ja_ruby = !jaRubyDisabled.value
    form.ja_short_pairs = true
    if (calibreAvailable.value === true) form.auto_export_azw3 = true
  } else {
    form.ja_ruby = false
    form.auto_export_azw3 = false
  }
  exportNotice.value = null
  void loadMeta(name)
  void loadProgress()
  if (!isEpub.value && form.segment_choice === 'sentence') {
    form.segment_choice = [100, 160, 320, 640].includes(form.max_segment_chars)
      ? String(form.max_segment_chars) as SegmentChoice
      : form.max_segment_chars > 0 ? 'custom' : 'off'
  }
})
watch(() => route.query.book, (name) => {
  if (typeof name === 'string' && books.value.some((book) => book.name === name)) form.book = name
})
watch(() => form.model_source, (source) => {
  if (source === 'local') {
    void checkLocalHealth()
    void loadLocalCatalog()
    void refreshLocalSetupStatus()
  }
  if (source === 'cloud' && form.translation_profile !== 'standard' && form.translation_profile !== 'inst_trans') {
    form.translation_profile = 'standard'
  }
})

onUnmounted(() => { localModel.stopPolling() })
onMounted(loadData)
task.useStreamLifetime()

const onlyFilelist = computed(() => {
  if (!isEpub.value) return ''
  const saved = progress.value?.settings.only_filelist
  if (continuing.value && saved && selectedChapters.value.join(',') === saved) return saved
  return buildOnlyFilelist(selectedChapters.value, meta.value?.chapters.length ?? 0)
})
const targetName = computed(() => languages.value.find(lang => lang.code === form.language)?.name ?? '')
const glossaryMismatch = computed(() => !!selectedBook.value?.terms_count && !!selectedBook.value.terms_language
  && !!targetName.value && selectedBook.value.terms_language !== targetName.value)

function glossarySaved(count: number, language: string) {
  if (!selectedBook.value) return
  selectedBook.value.terms_count = count
  selectedBook.value.terms_language = language
}

function buildPayload(): TaskStartPayload {
  const payload = buildTranslatePayload({
    book: form.book,
    modelSource: form.model_source,
    language: form.language,
    sourceLanguage: form.source_language,
    temperature: form.temperature,
    profile: form.translation_profile,
    segmentChars: form.max_segment_chars,
    singleSentence: isEpub.value && form.segment_choice === 'sentence',
    order: form.order,
    glossary: glossaryEnabled.value && !glossaryMismatch.value,
    useContext: form.use_context,
    translateTags: form.translate_tags,
    translationStyle: form.translation_style,
    prompt: form.prompt,
    proxy: form.proxy,
    trial: form.trial,
    trialNum: form.test_num,
    resume: form.resume === 'auto' ? null : form.resume === 'force',
    onlyFilelist: onlyFilelist.value,
    jaRuby: isEpub.value && !jaRubyDisabled.value && form.ja_ruby,
    jaKana: form.ja_kana,
    jaLoans: form.ja_loans,
    jaShortPairs: form.ja_short_pairs,
    autoExportAzw3: isEpub.value && form.auto_export_azw3,
  })
  if (!form.trial && progress.value) {
    payload.progress_revision = progress.value.revision
    if (restartNeeded.value) payload.restart = true
    if (continuing.value) {
      const s = progress.value.settings
      payload.exclude_filelist = s.exclude_filelist
      payload.context_paragraph_limit = s.context_paragraph_limit
      payload.accumulated_num = s.accumulated_num
    }
  }
  return payload
}

async function startTask(confirmed = false): Promise<void> {
  if (!form.book || startDisabled.value) return
  if (restartNeeded.value && !confirmed) {
    confirmRestart.value = true
    return
  }
  confirmRestart.value = false
  busy.value = true
  pageError.value = null
  task.clearLogs()
  try {
    const status = await api.startTask(buildPayload())
    task.status = status
    void task.hydrateLogs()
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function stopTask(): Promise<void> {
  if (!running.value || busy.value) return
  busy.value = true
  pageError.value = null
  try {
    task.status = await api.stopTask()
    await task.refreshOnce()
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

function statusTime(value: number | null | undefined): string {
  return value ? formatTimestamp(value) : '—'
}

async function openOutputFile(name: string): Promise<void> {
  try {
    await api.openOutput(name)
  } catch (err) {
    pageError.value = errorMessage(err)
  }
}

async function revealOutputFolder(name: string): Promise<void> {
  try {
    await api.revealOutput(name)
  } catch (err) {
    pageError.value = errorMessage(err)
  }
}

async function exportOutput(output: OutputRow, fmt: string): Promise<void> {
  if (exportingOutput.value) return
  exportingOutput.value = `${output.name}:${fmt}`
  exportNotice.value = null
  try {
    const res = await api.exportOutput(output.name, fmt)
    if (res.ok && res.name) {
      exportNotice.value = { kind: 'ok', text: t('detail.exportOk', { name: res.name }) }
      await loadOutputs()
    } else {
      exportNotice.value = {
        kind: 'fail',
        text: t('detail.exportFailed') + (res.error ? `: ${res.error}` : ''),
      }
    }
  } catch (err) {
    exportNotice.value = { kind: 'fail', text: `${t('detail.exportFailed')}: ${errorMessage(err)}` }
  } finally {
    exportingOutput.value = ''
  }
}
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="font-display text-xl font-semibold text-ink">{{ t('studio.title') }}</h2>
        <p class="text-sm text-ink-soft">{{ t('studio.subtitle') }}</p>
      </div>
      <WorkspaceTabs
        :tabs="[
          { to: '/translate', routeName: 'translation', label: t('studio.tabInstant') },
          { to: '/schedule', routeName: 'schedule', label: t('studio.tabSchedule') },
        ]"
      />
    </header>

    <div v-if="pageError" class="rounded-lg border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-danger" role="alert">
      {{ pageError }}
    </div>

    <div class="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(280px,0.9fr)]">
      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><BookOpen class="size-4 text-pine" />{{ t('studio.bookAndModel') }}</CardTitle>
            <CardDescription>{{ t('studio.bookAndModelHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('studio.book') }}</span>
              <select v-model="form.book" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || books.length === 0">
                <option value="" disabled>{{ books.length ? t('studio.chooseBook') : t('studio.noBooks') }}</option>
                <option v-for="book in books" :key="book.name" :value="book.name">{{ book.name }}</option>
              </select>
            </label>
            <p v-if="!books.length && !loading" class="text-sm text-ink-soft">
              {{ t('studio.noBooks') }} · <RouterLink to="/library" class="text-pine hover:underline">{{ t('studio.openLibrary') }}</RouterLink>
            </p>

            <p v-if="progressLoading" class="text-sm text-ink-soft" role="status">{{ t('resumePlan.loading') }}</p>
            <div v-else-if="progressError" role="alert" class="text-sm text-warn">
              {{ progressError }} <Button v-if="progressSupported" size="xs" variant="outline" @click="loadProgress">{{ t('common.retry') }}</Button>
            </div>
            <div v-else-if="progress?.active" class="space-y-2 rounded-xl border border-pine/20 bg-accent-soft/60 p-3 text-sm">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <strong class="text-pine">{{ t('resumePlan.count', { n: progress.count }) }}</strong>
                <div class="flex flex-wrap items-center gap-2">
                  <RouterLink :to="{ name: 'book-detail', params: { name: form.book }, hash: '#versions' }" class="text-xs text-pine hover:underline">{{ t('detail.versionsTitle') }}</RouterLink>
                  <Button v-if="Object.keys(progress.settings).length" variant="outline" size="xs" @click="applyProgress(); form.resume = 'auto'">{{ t('resumePlan.reset') }}</Button>
                </div>
              </div>
              <div class="flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-soft">
                <span v-if="progress.settings.max_segment_chars != null && isEpub">{{ progress.settings.single_sentence ? t('studio.segmentSentence') : progress.settings.max_segment_chars ? t('resumePlan.chars', { n: progress.settings.max_segment_chars }) : t('studio.segmentOff') }}</span>
                <span v-if="progress.settings.language">{{ progress.settings.source_language || 'auto' }} → {{ progress.settings.language }}</span>
                <span v-if="progress.settings.only_filelist">{{ t('resumePlan.chapters', { n: progress.settings.only_filelist.split(',').length }) }}</span>
                <span v-if="progress.settings.model_name" class="break-all">{{ progress.settings.local_model_key || progress.settings.model_name }}</span>
              </div>
              <p v-if="resumeProblem" class="text-xs leading-relaxed text-warn">{{ resumeProblem }}</p>
              <p v-else class="text-xs leading-relaxed">{{ t(form.trial ? 'resumePlan.trial' : form.resume === 'fresh' ? 'resumePlan.protect' : Object.keys(progress.settings).length ? 'resumePlan.applied' : 'resumePlan.legacy') }}</p>
            </div>

            <fieldset class="space-y-2">
              <legend class="text-sm font-medium text-ink">{{ t('studio.modelSource') }}</legend>
              <div class="flex flex-wrap gap-2">
                <Button type="button" size="sm" :variant="form.model_source === 'cloud' ? 'default' : 'outline'" @click="form.model_source = 'cloud'">{{ t('studio.cloud') }}</Button>
                <Button type="button" size="sm" :variant="form.model_source === 'local' ? 'default' : 'outline'" @click="form.model_source = 'local'">{{ t('studio.local') }}</Button>
              </div>
              <div v-if="form.model_source === 'cloud'" class="space-y-2 rounded-md border border-line bg-panel-soft px-3 py-2 text-xs text-ink-soft">
                <label v-if="cloudProfiles.length > 0" class="block space-y-1 text-xs font-medium text-ink">
                  <span>{{ t('studio.cloudProfile') }}</span>
                  <select
                    v-model="selectedCloudProfileId"
                    class="w-full rounded-md border border-line bg-panel px-2.5 py-1.5 text-sm font-normal text-ink"
                    :disabled="loading || running || switchingCloudProfile"
                    @change="void onCloudProfileChange()"
                  >
                    <option v-for="profile in cloudProfiles" :key="profile.id" :value="profile.id">
                      {{ profile.name }}{{ profile.model_name ? ` (${profile.model_name})` : '' }}
                    </option>
                  </select>
                </label>
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <p>{{ t('studio.model') }}: <span class="text-ink">{{ modelSummary }}</span></p>
                  <RouterLink to="/models" class="text-pine hover:underline">{{ t('studio.manageModels') }}</RouterLink>
                </div>
                <p>{{ t(config?.cloud?.api_key_set ? 'studio.cloudKeyReady' : 'studio.cloudKeyMissing') }}</p>
                <p v-if="config?.cloud?.api_base" class="break-all">{{ config.cloud.api_base }}</p>
              </div>
              <div v-else class="space-y-2 rounded-md border border-line bg-panel-soft px-3 py-2 text-xs text-ink-soft" role="status">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <p class="flex items-center gap-1.5">
                    <Badge :tone="localHealth?.healthy ? 'green' : 'amber'">{{ localHealth?.healthy ? t('studio.localReady') : t('studio.localUnavailable') }}</Badge>
                    <span class="text-ink">{{ modelSummary }}</span>
                  </p>
                  <RouterLink to="/models" class="text-pine hover:underline">{{ t('studio.manageModels') }}</RouterLink>
                </div>
                <div v-if="localCatalog?.models?.length" class="flex flex-wrap items-end gap-2 pt-1">
                  <label class="min-w-0 flex-1 space-y-1 text-xs font-medium text-ink">
                    <span>{{ t('studio.localModel') }}</span>
                    <select
                      v-model="selectedLocalModelKey"
                      class="w-full rounded-md border border-line bg-panel px-2.5 py-1.5 text-sm font-normal text-ink"
                      :disabled="localSetupRunning || running"
                    >
                      <option v-for="item in localCatalog.models" :key="item.key" :value="item.key">
                        {{ item.label }}{{ item.cached ? ` · ${t('studio.localModelCached')}` : '' }}
                      </option>
                    </select>
                  </label>
                  <Button
                    v-if="localModelMismatch || !localHealth?.healthy || localSetupRunning"
                    type="button"
                    size="sm"
                    :disabled="localSetupRunning || running || !selectedLocalModelKey"
                    @click="void switchLocalModel()"
                  >
                    <LoaderCircle v-if="localSetupRunning" class="size-3.5 animate-spin" />
                    <Cpu v-else class="size-3.5" />
                    {{ localSetupRunning ? t('studio.switchingLocalModel') : t('studio.switchLocalModel') }}
                  </Button>
                </div>
                <div v-if="localSetup.state === 'running'" class="space-y-1.5">
                  <p class="text-xs text-ink-soft">{{ localModel.setupStatusUnavailable ? t('models.setupRetrying') : localProgressText }}</p>
                  <Progress
                    v-if="localSetup.progress?.stage === 'download' && (localSetup.progress?.total ?? 0) > 0"
                    :model-value="localSetup.progress?.pct ?? 0"
                    aria-label="Local model download progress"
                  />
                </div>
                <p v-else-if="localSetup.state === 'failed' && localSetup.error" class="wrap-anywhere text-xs text-danger" role="alert">{{ localSetup.error }}</p>
                <p v-else-if="localModelMismatch" class="text-xs text-warn">{{ t('studio.localModelNotLoaded') }}</p>
                <p v-else-if="localHealthLoading" class="mt-1">{{ t('studio.checkingLocal') }}</p>
                <p v-else-if="localHealth?.hint" class="mt-1">{{ localHealth.hint }}</p>
              </div>
            </fieldset>

            <div class="grid gap-3 sm:grid-cols-2">
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('studio.sourceLanguage') }}</span>
                <select v-model="form.source_language" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                  <option value="auto">{{ t('studio.autoLanguage') }}</option>
                  <option v-for="lang in languages" :key="`source-${lang.code}`" :value="lang.code">{{ lang.code }} · {{ lang.name }}</option>
                </select>
              </label>
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('studio.targetLanguage') }}</span>
                <select v-model="form.language" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                  <option v-for="lang in languages" :key="`target-${lang.code}`" :value="lang.code">{{ lang.code }} · {{ lang.name }}</option>
                </select>
              </label>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><Languages class="size-4 text-pine" />{{ t('studio.translationOptions') }}</CardTitle>
          </CardHeader>
          <CardContent class="space-y-4">
            <div class="grid gap-3 sm:grid-cols-2">
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('studio.profile') }}</span>
                <select v-model="form.translation_profile" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                  <option value="standard">{{ t('studio.profileStandard') }}</option>
                  <option value="inst_trans">{{ t('studio.profileInstTrans') }}</option>
                  <option v-if="form.model_source === 'local'" value="hymt_fast">{{ t('studio.profileFast') }}</option>
                  <option v-if="form.model_source === 'local'" value="hymt_literary">{{ t('studio.profileLiterary') }}</option>
                </select>
                <span v-if="form.translation_profile === 'inst_trans'" class="block text-xs font-normal text-ink-soft">{{ t('studio.instTransHint') }}</span>
                <span v-else-if="form.model_source === 'local'" class="block text-xs font-normal text-ink-soft">{{ t('studio.localProfilesHint') }}</span>
              </label>
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('studio.order') }}</span>
                <select v-model="form.order" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                  <option value="original_first">{{ t('studio.originalFirst') }}</option>
                  <option value="translation_first">{{ t('studio.translationFirst') }}</option>
                  <option value="single">{{ t('studio.onlyTranslation') }}</option>
                </select>
              </label>
            </div>

            <div class="space-y-2">
              <label class="block text-sm font-medium text-ink">{{ t('studio.segmentation') }}</label>
              <div class="flex flex-wrap gap-2">
                <Button v-for="choice in ['100','160','320','640','custom','off','sentence'] as SegmentChoice[]" :key="choice" type="button" size="sm" :variant="form.segment_choice === choice ? 'default' : 'outline'" :disabled="choice === 'sentence' && !isEpub" @click="setSegmentChoice(choice)">
                  {{ choice === 'sentence' ? t('studio.segmentSentence') : choice === 'off' ? t('studio.segmentOff') : choice === 'custom' ? t('studio.segmentCustom') : `${choice}` }}
                </Button>
              </div>
              <label v-if="form.segment_choice === 'custom'" class="block max-w-56 space-y-1.5 text-sm text-ink">
                <span>{{ t('studio.segmentLength') }}</span>
                <input v-model.number="form.max_segment_chars" type="number" min="1" max="5000" class="w-full rounded-md border border-line bg-panel px-3 py-2" />
              </label>
              <p class="text-xs text-ink-soft">{{ t('studio.segmentHint') }}</p>
              <p v-if="form.segment_choice === 'sentence'" class="text-xs text-ink-soft">{{ t('studio.segmentSentenceHint') }}</p>
            </div>

            <div class="grid gap-3 sm:grid-cols-2">
              <label class="block space-y-1.5 text-sm text-ink">
                <span>{{ t('studio.temperature') }} · {{ form.temperature.toFixed(1) }}</span>
                <input v-model.number="form.temperature" type="range" min="0" max="2" step="0.1" class="w-full accent-pine" />
              </label>
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('studio.translateTags') }}</span>
                <input v-model="form.translate_tags" type="text" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" placeholder="p,blockquote" />
              </label>
            </div>

            <GlossaryEditor
              v-if="selectedBook" :key="JSON.stringify([form.book, form.language])"
              v-model="glossaryEnabled" :book="selectedBook" :language="form.language" :target-name="targetName"
              :only-filelist="onlyFilelist" :translate-tags="form.translate_tags"
              :local="form.model_source === 'local'" :ready="!startDisabled"
              :mismatch="glossaryMismatch" :locked="running || busy || loading"
              @saved="glossarySaved"
            />
            <label class="inline-flex items-center gap-2 text-sm text-ink"><input v-model="form.use_context" type="checkbox" class="accent-pine" />{{ t('studio.context') }}</label>

            <details v-if="isEpub" :open="isJapaneseBook || form.ja_ruby || form.auto_export_azw3"
              class="rounded-lg border px-3 py-2.5"
              :class="isJapaneseBook ? 'border-pine/35 bg-accent-soft/45' : 'border-line'">
              <summary class="cursor-pointer text-sm font-medium text-ink">
                {{ t('studio.jaPostTitle') }}
              </summary>
              <div class="mt-2.5 space-y-2.5 text-sm">
                <p class="text-xs leading-relaxed text-ink-soft">{{ t('studio.jaPostHint') }}</p>
                <p class="rounded-md bg-panel/70 px-2.5 py-1.5 text-xs leading-relaxed text-ink-soft">{{ t('studio.jaSegmentRelation') }}</p>
                <label class="flex items-start gap-2 font-medium text-ink">
                  <input v-model="form.ja_ruby" type="checkbox" class="mt-0.5 size-4 accent-pine" :disabled="jaRubyDisabled" />
                  <span>{{ t('studio.jaRubyEnable') }}</span>
                </label>
                <p v-if="jaRubyDisabled" class="pl-6 text-xs text-warn">{{ t('studio.jaRubySingleDisabled') }}</p>
                <div v-else-if="form.ja_ruby" class="space-y-2 pl-6">
                  <div class="flex flex-wrap gap-4 text-xs sm:text-sm">
                    <label class="inline-flex items-center gap-1.5 font-medium text-pine">
                      <input v-model="form.ja_kana" type="checkbox" class="size-4 accent-current" />{{ t('study.kana') }}
                    </label>
                    <label class="inline-flex items-center gap-1.5 font-medium text-indigo-700 dark:text-indigo-300">
                      <input v-model="form.ja_loans" type="checkbox" class="size-4 accent-current" />{{ t('study.loans') }}
                    </label>
                  </div>
                  <label class="flex items-center gap-2 text-xs text-ink sm:text-sm">
                    <input v-model="form.ja_short_pairs" type="checkbox" class="size-4 accent-pine" />{{ t('study.shortPairs') }}
                  </label>
                  <p v-if="jaRubyInvalid" class="text-xs text-danger" role="alert">{{ t('studio.jaRubyNeedOne') }}</p>
                </div>
                <div class="border-t border-line/60 pt-2">
                  <label class="flex items-start gap-2 font-medium text-ink">
                    <input v-model="form.auto_export_azw3" type="checkbox" class="mt-0.5 size-4 accent-pine" />
                    <span>
                      {{ t('studio.autoExportAzw3') }}
                      <span class="mt-0.5 block text-xs font-normal text-ink-soft">{{ t('studio.autoExportAzw3Hint') }}</span>
                    </span>
                  </label>
                  <p v-if="form.auto_export_azw3 && form.trial && !form.ja_ruby" class="mt-1 pl-6 text-xs text-warn">
                    {{ t('studio.autoExportAzw3PreviewHint') }}
                  </p>
                  <p v-else-if="calibreAvailable === false" class="mt-1 pl-6 text-xs text-warn">
                    {{ t('studio.autoExportAzw3MissingCalibre') }}
                  </p>
                </div>
              </div>
            </details>

            <details class="rounded-md border border-line px-3 py-2">
              <summary class="cursor-pointer text-sm font-medium text-ink">{{ t('studio.advanced') }}</summary>
              <div class="mt-3 space-y-3">
                <label class="block space-y-1.5 text-sm font-medium text-ink">
                  <span>{{ t('studio.translationStyle') }}</span>
                  <input v-model="form.translation_style" type="text" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" placeholder="color:#808080;font-style:italic" />
                </label>
                <label class="block space-y-1.5 text-sm font-medium text-ink">
                  <span>{{ t('studio.proxy') }}</span>
                  <input v-model="form.proxy" type="url" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" placeholder="http://127.0.0.1:7890" />
                </label>
                <label class="block space-y-1.5 text-sm font-medium text-ink">
                  <span>{{ t('studio.prompt') }}</span>
                  <textarea v-model="form.prompt" rows="4" class="w-full rounded-md border border-line bg-panel px-3 py-2 font-mono text-xs" placeholder="{text} · {language}" />
                </label>
                <p class="text-xs text-ink-soft">{{ t('studio.promptHint') }}</p>
              </div>
            </details>
          </CardContent>
        </Card>
      </div>

      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="text-base">{{ t('studio.startControl') }}</CardTitle>
            <CardDescription>{{ t('studio.startHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('studio.resume') }}</span>
              <select v-model="form.resume" :disabled="form.trial || progressLoading" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm">
                <option value="auto">{{ t('studio.resumeAuto') }}</option>
                <option value="force" :disabled="!progress?.active">{{ t('studio.resumeForce') }}</option>
                <option value="fresh">{{ t('studio.resumeFresh') }}</option>
              </select>
            </label>

            <label v-if="isEpub && meta?.chapters.length" class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('studio.chapters') }}</span>
              <select v-model="selectedChapters" multiple size="5" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :aria-label="t('studio.chapters')">
                <option v-for="chapter in meta.chapters" :key="chapter.file_name" :value="chapter.file_name">{{ chapter.title || chapter.file_name }}</option>
              </select>
              <span class="block text-xs font-normal text-ink-soft">{{ t('studio.chapterSelectionHint') }}</span>
            </label>
            <p v-if="isEpub && metaError" class="text-xs text-warn">{{ t('studio.metaError') }}: {{ metaError }}</p>

            <label class="flex items-start gap-2 rounded-md border border-line p-3 text-sm text-ink">
              <input v-model="form.trial" type="checkbox" class="mt-0.5 accent-pine" />
              <span><b>{{ t('studio.trial') }}</b><span class="mt-0.5 block text-xs font-normal text-ink-soft">{{ t('studio.trialHint') }}</span></span>
            </label>
            <template v-if="form.trial">
              <label class="block max-w-56 space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('studio.trialParagraphs') }}</span>
                <input v-model.number="form.test_num" type="number" min="1" class="w-full rounded-md border border-line bg-panel px-3 py-2" />
              </label>
              <p class="text-xs text-ink-soft">{{ t('studio.trialOutputHint') }}</p>
            </template>

            <div class="rounded-md bg-panel-soft p-3 text-xs text-ink-soft">
              <p>{{ t('studio.model') }}: <span class="text-ink">{{ modelSummary }}</span></p>
              <p>{{ t('studio.languagePair') }}: {{ form.source_language === 'auto' ? t('studio.autoLanguage') : form.source_language }} → {{ form.language }}</p>
              <p>{{ t('studio.output') }}: {{ form.trial ? t('studio.previewOutput') : t('studio.fullOutput') }}</p>
            </div>

            <p v-if="resumeProblem" role="alert" class="rounded-lg border border-warn/40 p-3 text-sm text-warn">{{ resumeProblem }}</p>
            <p v-else-if="restartNeeded" class="text-xs text-ink-soft">{{ t('resumePlan.protect') }}</p>
            <div class="flex flex-wrap gap-2">
              <Button class="flex-1" :disabled="startDisabled" @click="void startTask()">
                <Play class="size-4" />{{ t(busy ? 'studio.starting' : continuing ? 'resumePlan.resume' : restartNeeded ? 'resumePlan.restart' : 'studio.start') }}
              </Button>
              <Button variant="outline" :disabled="!running || busy" @click="void stopTask()">
                <Square class="size-4" />{{ t('studio.stop') }}
              </Button>
            </div>
            <Dialog v-model:open="confirmRestart">
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>{{ t('resumePlan.confirm', { book: form.book }) }}</DialogTitle>
                  <DialogDescription>{{ t('resumePlan.protect') }} {{ t('resumePlan.safe') }}</DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <Button variant="outline" @click="confirmRestart = false">{{ t('common.cancel') }}</Button>
                  <Button :disabled="startDisabled" @click="void startTask(true)">{{ t('resumePlan.accept') }}</Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
            <p v-if="running" role="status" class="text-xs text-ink-soft">{{ t('studio.startRunning') }}</p>
            <p v-else-if="form.model_source === 'cloud' && switchingCloudProfile" role="status" class="text-xs text-ink-soft">{{ t('studio.startSwitchingProfile') }}</p>
            <p v-else-if="form.model_source === 'local' && (localHealthLoading || localSetupRunning)" role="status" class="text-xs text-ink-soft">{{ t('studio.startWaitingModel') }}</p>
            <p v-else-if="form.model_source === 'local' && localModelMismatch" class="text-xs text-warn">
              {{ t('studio.localModelNotLoaded') }}
            </p>
            <p v-else-if="form.model_source === 'local' && !localHealth?.healthy" class="text-xs text-warn">
              {{ localHealth?.hint || t('studio.localUnavailable') }}
            </p>
            <p v-if="!form.book" class="text-center text-xs text-ink-soft">
              {{ t('studio.chooseBook') }} · <RouterLink to="/library" class="text-pine hover:underline">{{ t('studio.openLibrary') }}</RouterLink>
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center justify-between gap-2 text-base">
              <span>{{ t('studio.taskStatus') }}</span>
              <Badge :variant="running ? 'default' : task.status?.state === 'failed' ? 'destructive' : 'secondary'">{{ stateLabel }}</Badge>
            </CardTitle>
            <CardDescription class="flex items-center gap-1.5">
              <Wifi v-if="task.connected" class="size-3.5" aria-hidden="true" />
              <WifiOff v-else class="size-3.5" aria-hidden="true" />
              {{ task.connected ? t('studio.streamConnected') : t('studio.streamDisconnected') }}
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-3 text-sm">
            <div class="flex items-center justify-between text-xs text-ink-soft"><span>{{ t('studio.progress') }}</span><span>{{ Math.round(taskPct) }}%</span></div>
            <Progress :model-value="taskPct" aria-label="Task progress" />
            <div class="grid grid-cols-2 gap-2 text-xs">
              <p>{{ t('studio.done') }}: {{ task.status?.done ?? 0 }} / {{ task.status?.total ?? '—' }}</p>
              <p>{{ t('studio.speed') }}: {{ task.status?.speed != null ? `${task.status.speed} ${t('studio.speedUnit')}` : '—' }}</p>
              <p>{{ t('studio.eta') }}: {{ task.status?.eta || '—' }}</p>
              <p>{{ t('studio.startedAt') }}: {{ statusTime(task.status?.started_at) }}</p>
            </div>
            <p v-if="task.status?.error_summary" class="rounded-md border border-danger/30 bg-danger/10 p-2 text-xs text-danger" role="alert">
              {{ task.status.error_summary }}
            </p>
          </CardContent>
        </Card>
      </div>
    </div>

    <Card>
      <CardHeader class="flex-row items-center justify-between">
        <CardTitle class="text-base">{{ t('studio.outputsTitle') }}</CardTitle>
        <RouterLink
          v-if="form.book"
          :to="`/books/${encodeURIComponent(form.book)}`"
          class="inline-flex items-center gap-1 text-sm font-medium text-pine hover:underline"
        >{{ t('studio.bookDetail') }}</RouterLink>
      </CardHeader>
      <CardContent class="space-y-3">
        <div
          v-if="exportNotice"
          class="rounded-md border px-3 py-2 text-xs"
          :class="exportNotice.kind === 'ok' ? 'border-pine/40 bg-accent-soft text-pine' : 'border-danger/40 bg-danger/10 text-danger'"
          role="status"
        >
          {{ exportNotice.text }}
        </div>
        <p v-if="outputsError" class="text-sm text-danger" role="alert">{{ outputsError }}</p>
        <p v-else-if="!bookOutputs.length" class="text-sm text-ink-soft">{{ t('studio.outputsEmpty') }}</p>
        <div v-for="output in bookOutputs" :key="output.name" class="flex flex-wrap items-center gap-2 rounded-md border border-line bg-panel-soft/50 px-3 py-2">
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-ink" :title="output.name">{{ output.name }}</p>
            <p class="text-xs text-ink-soft">{{ formatSize(output.size) }} · {{ formatTimestamp(output.mtime) }}</p>
          </div>
          <div class="flex flex-wrap items-center gap-1.5">
            <Badge v-if="output.canonical">{{ t('studio.badgeCanonical') }}</Badge>
            <Badge v-if="output.preview" variant="outline">{{ t('studio.badgePreview') }}</Badge>
            <Badge v-if="output.study" variant="secondary">{{ t(output.study === 'ja-short' ? 'studio.badgeStudyShort' : 'studio.badgeStudyReading') }}</Badge>
            <Badge v-if="output.layout" variant="secondary">{{ t('studio.badgeLayout') }}</Badge>
            <Badge v-if="output.locale" variant="outline">{{ t('studio.badgeLocale', { locale: output.locale }) }}</Badge>
            <a
              :href="downloadUrl('/api/download', { name: output.name })"
              class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-pine hover:bg-accent-soft"
            >
              <Download class="size-3.5" />{{ t('studio.downloadOutput') }}
            </a>
            <Button
              v-if="localOpen"
              type="button"
              variant="ghost"
              size="xs"
              :title="t('common.openFile')"
              @click="void openOutputFile(output.name)"
            >
              <ExternalLink class="size-3.5" />{{ t('common.openFile') }}
            </Button>
            <Button
              v-if="localOpen"
              type="button"
              variant="ghost"
              size="xs"
              :title="t('common.revealFolder')"
              @click="void revealOutputFolder(output.name)"
            >
              <FolderOpen class="size-3.5" />{{ t('common.revealFolder') }}
            </Button>
            <Button
              v-for="fmt in isConvertibleOutput(output) && output.format.toLowerCase() === 'epub' ? ['azw3', 'mobi', 'pdf', 'txt'] : []"
              :key="fmt"
              type="button"
              :variant="fmt === 'azw3' ? 'outline' : 'ghost'"
              size="xs"
              :disabled="!!exportingOutput"
              :title="t('detail.exportAs', { fmt: fmt.toUpperCase() })"
              @click="void exportOutput(output, fmt)"
            >
              <LoaderCircle v-if="exportingOutput === `${output.name}:${fmt}`" class="size-3 animate-spin" />
              <ExternalLink v-else class="size-3" />{{ fmt.toUpperCase() }}
            </Button>
            <RouterLink
              v-if="output.format.toLowerCase() === 'epub'"
              :to="{ path: '/layout', query: { source: output.name } }"
              class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-pine hover:bg-accent-soft"
            >
              <BookOpen class="size-3.5" />{{ t('studio.openLayout') }}
            </RouterLink>
          </div>
        </div>
      </CardContent>
    </Card>

    <Card>
      <CardHeader>
        <CardTitle class="text-base">{{ t('studio.logs') }}</CardTitle>
      </CardHeader>
      <CardContent>
        <div v-if="task.logs.length" class="max-h-72 overflow-auto rounded-md bg-ink p-3 font-mono text-xs leading-relaxed text-paper" role="log" aria-live="polite">
          <p v-for="(line, index) in task.logs.slice(-100)" :key="`${index}-${line}`" class="whitespace-pre-wrap wrap-anywhere">{{ line }}</p>
        </div>
        <p v-else class="text-sm text-ink-soft">{{ t('studio.logsEmpty') }}</p>
      </CardContent>
    </Card>
  </div>
</template>
