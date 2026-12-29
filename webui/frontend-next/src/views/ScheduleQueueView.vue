<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  ArrowDown, ArrowUp, CalendarClock, Clock3, ListOrdered, LoaderCircle,
  Plus, Save, Trash2,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import {
  api,
  type AppConfig,
  type BookRow,
  type LanguageRow,
  type ScheduleQueueItem,
  type ScheduleQueueTask,
  type ScheduleStatus,
} from '../api'
import { buildTranslatePayload, type TranslationProfile } from '../lib/translate-payload'
import {
  WEEKDAY_VALUES,
  formatDuration,
  isValidTime,
  validateScheduleDraft,
  windowDurationMinutes,
  type ScheduleWindow,
} from '../lib/schedule-windows'
import { errorMessage } from '../stores/library'
import { useTaskStore } from '../stores/task'
import WorkspaceTabs from '../components/WorkspaceTabs.vue'
import { formatCountdown, formatServerTime } from '../utils/format'

const { t } = useI18n()
const taskStore = useTaskStore()
taskStore.useStreamLifetime()
const schedule = ref<ScheduleStatus | null>(null)
const config = ref<AppConfig | null>(null)
const books = ref<BookRow[]>([])
const languages = ref<LanguageRow[]>([])
const queue = ref<ScheduleQueueItem[]>([])
const queueDirty = ref(false)
const loading = ref(true)
const savingWindow = ref(false)
const savingQueue = ref(false)
const loadingDefaults = ref(false)
const adding = ref(false)
const error = ref('')
const notice = ref('')
const remaining = ref(0)
let countdownTimer: ReturnType<typeof setInterval> | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null

const windowForm = reactive({
  enabled: false,
  autoResume: true,
  weekdays: [...WEEKDAY_VALUES],
  windows: [{ start: '23:00', end: '07:00' }] as ScheduleWindow[],
})
const newTask = reactive({
  book: '',
  modelSource: 'cloud' as 'cloud' | 'local',
  sourceLanguage: 'auto',
  language: 'zh-hans',
  jaRuby: false,
  jaShortPairs: true,
  autoExportAzw3: true,
})
const selectedScheduleBook = computed(() => books.value.find((item) => item.name === newTask.book) ?? null)
const selectedScheduleIsEpub = computed(() => selectedScheduleBook.value?.type.toLowerCase() === 'epub')
const selectedScheduleSourceIsJa = computed(() => /^(ja|jpn)(-|_|$)/i.test(newTask.sourceLanguage))
watch(() => newTask.book, () => {
  newTask.autoExportAzw3 = selectedScheduleIsEpub.value
  newTask.jaRuby = selectedScheduleIsEpub.value && selectedScheduleSourceIsJa.value
})
watch(() => newTask.sourceLanguage, (lang) => {
  if (selectedScheduleIsEpub.value && /^(ja|jpn)(-|_|$)/i.test(lang)) {
    newTask.jaRuby = true
    newTask.jaShortPairs = true
  } else {
    newTask.jaRuby = false
  }
})

const running = computed(() => ['running', 'stopping'].includes(taskStore.status?.state ?? ''))
const scheduledTaskRunning = computed(() => running.value && !!taskStore.status?.started_by_scheduler)
const queueLocked = computed(() => loading.value || savingQueue.value || scheduledTaskRunning.value)
const formError = computed(() => validateScheduleDraft(windowForm.weekdays, windowForm.windows))
const formValid = computed(() => formError.value === null)

function toggleWeekday(day: number): void {
  windowForm.weekdays = windowForm.weekdays.includes(day)
    ? windowForm.weekdays.filter((value) => value !== day)
    : [...windowForm.weekdays, day].sort((a, b) => a - b)
}

function addWindow(): void {
  windowForm.windows.push({ start: '22:00', end: '02:00' })
}

function removeWindow(index: number): void {
  if (windowForm.windows.length <= 1) return
  windowForm.windows.splice(index, 1)
}

function isOvernight(win: ScheduleWindow): boolean {
  return isValidTime(win.start) && isValidTime(win.end) && win.start > win.end
}

function windowSummary(win: ScheduleWindow): string {
  if (!isValidTime(win.start) || !isValidTime(win.end) || win.start === win.end) return '—'
  return formatDuration(windowDurationMinutes(win.start, win.end))
}
const taskPct = computed(() => {
  const current = taskStore.status
  if (current?.state === 'completed') return 100
  if (current?.pct != null) return current.pct
  const total = current?.total ?? 0
  return total > 0 ? Math.min(100, (current?.done ?? 0) / total * 100) : 0
})
const currentTaskLabel = computed(() => taskStore.status?.book || schedule.value?.task_book || '—')

function updateCountdown(value: ScheduleStatus): void {
  remaining.value = Math.max(0, value.countdown)
  if (countdownTimer !== null) clearInterval(countdownTimer)
  countdownTimer = setInterval(() => {
    remaining.value = Math.max(0, remaining.value - 1)
  }, 1000)
}

async function loadInitial(): Promise<void> {
  loading.value = true
  error.value = ''
  const [scheduleResult, booksResult, languagesResult, configResult] = await Promise.allSettled([
    api.schedule(), api.listBooks(), api.languages(), api.config(),
  ])
  if (scheduleResult.status === 'fulfilled') {
    schedule.value = scheduleResult.value
    queue.value = [...scheduleResult.value.queue]
    queueDirty.value = false
    const saved = scheduleResult.value.windows?.length
      ? scheduleResult.value.windows
      : [{ start: scheduleResult.value.start, end: scheduleResult.value.end }]
    windowForm.windows = saved.map((win) => ({ start: win.start, end: win.end }))
    windowForm.weekdays = scheduleResult.value.weekdays?.length
      ? [...scheduleResult.value.weekdays].sort((a, b) => a - b)
      : [...WEEKDAY_VALUES]
    windowForm.enabled = scheduleResult.value.enabled
    windowForm.autoResume = scheduleResult.value.auto_resume
    updateCountdown(scheduleResult.value)
  } else error.value = errorMessage(scheduleResult.reason)
  if (booksResult.status === 'fulfilled') books.value = booksResult.value
  else if (!error.value) error.value = errorMessage(booksResult.reason)
  if (languagesResult.status === 'fulfilled') languages.value = languagesResult.value
  if (configResult.status === 'fulfilled') {
    config.value = configResult.value
    newTask.modelSource = configResult.value.model_source
    newTask.sourceLanguage = configResult.value.source_language || 'auto'
    newTask.language = configResult.value.language || 'zh-hans'
  }
  if (!newTask.book) newTask.book = books.value.find((book) => !book.has_bilingual)?.name || ''
  loading.value = false
}

async function retryQueueDefaults(): Promise<void> {
  loadingDefaults.value = true
  error.value = ''
  try { config.value = await api.config() }
  catch (err) { error.value = errorMessage(err) }
  finally { loadingDefaults.value = false }
}

async function pollSchedule(): Promise<void> {
  try {
    const value = await api.schedule()
    schedule.value = value
    if (!queueDirty.value) queue.value = [...value.queue]
    updateCountdown(value)
  } catch {
    // The next poll retries; cached schedule state remains visible.
  }
}

function cleanQueueForSave(): ScheduleQueueTask[] {
  return queue.value.map((item) => {
    const { state: _state, ...payload } = item
    return payload
  })
}

async function saveWindow(): Promise<void> {
  if (!formValid.value) return
  savingWindow.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.saveSchedule({
      enabled: windowForm.enabled,
      weekdays: [...windowForm.weekdays].sort((a, b) => a - b),
      windows: windowForm.windows.map((win) => ({ start: win.start, end: win.end })),
      auto_resume: windowForm.autoResume,
    })
    schedule.value = result
    if (!queueDirty.value) queue.value = [...result.queue]
    updateCountdown(result)
    notice.value = t('schedule.saved')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    savingWindow.value = false
  }
}

function taskPayloadForBook(book: string) {
  const defaults = config.value
  if (!defaults) throw new Error(t('schedule.settingsUnavailable'))
  const profile: TranslationProfile = ['standard', 'inst_trans', 'hymt_fast', 'hymt_literary'].includes(defaults.translation_profile || '')
    ? defaults.translation_profile as TranslationProfile
    : 'standard'
  const defaultSeg = defaults.max_segment_chars ?? 160
  const isJaEpub = selectedScheduleIsEpub.value && selectedScheduleSourceIsJa.value
  const payload = buildTranslatePayload({
    book,
    modelSource: newTask.modelSource,
    sourceLanguage: newTask.sourceLanguage,
    language: newTask.language,
    temperature: defaults.temperature ?? 1,
    profile: newTask.modelSource === 'local' || profile === 'inst_trans' ? profile : 'standard',
    segmentChars: isJaEpub && !defaults.single_sentence && defaultSeg >= 320 ? 160 : defaultSeg,
    singleSentence: !!defaults.single_sentence,
    order: defaults.single_translate ? 'single' : defaults.translation_first ? 'translation_first' : 'original_first',
    glossary: !!defaults.glossary,
    useContext: !!defaults.use_context,
    translateTags: defaults.translate_tags || 'p',
    translationStyle: defaults.translation_style || '',
    proxy: '',
    prompt: defaults.prompt || '',
    trial: false,
    trialNum: 10,
    resume: null,
    onlyFilelist: '',
    jaRuby: selectedScheduleIsEpub.value && newTask.jaRuby,
    jaKana: true,
    jaLoans: true,
    jaShortPairs: newTask.jaShortPairs,
    autoExportAzw3: selectedScheduleIsEpub.value && newTask.autoExportAzw3,
  })
  const { api_key: _apiKey, resume: _resume, ...scheduled } = payload
  return { ...scheduled, state: 'pending' as const }
}

function addBook(): void {
  error.value = ''
  notice.value = ''
  const book = books.value.find((item) => item.name === newTask.book)
  if (!book) {
    error.value = t('schedule.chooseBook')
    return
  }
  if (book.has_bilingual) {
    error.value = t('schedule.alreadyTranslated')
    return
  }
  if (queue.value.some((item) => item.book.toLocaleLowerCase() === book.name.toLocaleLowerCase())) {
    error.value = t('schedule.duplicateBook')
    return
  }
  if (queue.value.length >= 50) {
    error.value = t('schedule.queueLimit')
    return
  }
  adding.value = true
  try {
    queue.value.push(taskPayloadForBook(book.name))
    queueDirty.value = true
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    adding.value = false
  }
}

function moveBook(index: number, delta: -1 | 1): void {
  const next = index + delta
  if (next < 0 || next >= queue.value.length || queueLocked.value) return
  const copy = [...queue.value]
  ;[copy[index], copy[next]] = [copy[next]!, copy[index]!]
  queue.value = copy
  queueDirty.value = true
}

function removeBook(index: number): void {
  if (queueLocked.value) return
  queue.value.splice(index, 1)
  queueDirty.value = true
}

async function saveQueue(): Promise<void> {
  if (scheduledTaskRunning.value || !queueDirty.value) return
  savingQueue.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.saveSchedule({ queue: cleanQueueForSave() })
    schedule.value = result
    queue.value = [...result.queue]
    queueDirty.value = false
    updateCountdown(result)
    notice.value = t('schedule.queueSaved')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    savingQueue.value = false
  }
}

function itemState(state: ScheduleQueueItem['state']): string {
  return t(`schedule.${state}`)
}

onMounted(async () => {
  await loadInitial()
  pollTimer = setInterval(() => void pollSchedule(), 15000)
})
onBeforeUnmount(() => {
  if (countdownTimer !== null) clearInterval(countdownTimer)
  if (pollTimer !== null) clearInterval(pollTimer)
})
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="font-display text-xl font-semibold text-ink">{{ t('schedule.title') }}</h2>
        <p class="text-sm text-ink-soft">{{ t('schedule.subtitle') }}</p>
      </div>
      <WorkspaceTabs
        :tabs="[
          { to: '/translate', routeName: 'translation', label: t('studio.tabInstant') },
          { to: '/schedule', routeName: 'schedule', label: t('studio.tabSchedule') },
        ]"
      />
    </header>

    <div v-if="error" class="rounded-lg border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-danger" role="alert">{{ error }}</div>
    <div v-if="notice" class="rounded-lg border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-ink" role="status">{{ notice }}</div>
    <div v-if="schedule?.manual_stop" class="rounded-lg border border-warn/30 bg-warn/10 px-4 py-3 text-sm text-ink" role="status">{{ t('schedule.manualStopNotice') }}</div>

    <div class="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1.15fr)_minmax(280px,0.85fr)]">
      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><CalendarClock class="size-4 text-pine" />{{ t('schedule.window') }}</CardTitle>
            <CardDescription>{{ t('schedule.serverTime') }} · {{ schedule?.timezone.label || '—' }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <fieldset class="space-y-2">
              <legend class="text-sm font-medium text-ink">{{ t('schedule.weekdays') }}</legend>
              <div class="flex flex-wrap gap-2">
                <label
                  v-for="day in WEEKDAY_VALUES"
                  :key="day"
                  class="flex min-w-11 cursor-pointer items-center justify-center gap-1.5 rounded-md border px-2.5 py-1.5 text-sm"
                  :class="windowForm.weekdays.includes(day) ? 'border-pine bg-accent-soft font-medium text-ink' : 'border-line text-ink-soft'"
                >
                  <input
                    type="checkbox"
                    class="accent-pine"
                    :checked="windowForm.weekdays.includes(day)"
                    :aria-label="t(`schedule.day${day}`)"
                    :disabled="loading || savingWindow"
                    @change="toggleWeekday(day)"
                  />
                  <span>{{ t(`schedule.day${day}`) }}</span>
                </label>
              </div>
              <p class="text-xs text-ink-soft">{{ t('schedule.weekdaysHint') }}</p>
            </fieldset>

            <div class="space-y-3">
              <div
                v-for="(win, index) in windowForm.windows"
                :key="index"
                role="group"
                :aria-label="t('schedule.windowGroup', { n: index + 1 })"
                class="space-y-2 rounded-md border border-line p-3"
              >
                <div class="flex min-w-0 items-center justify-between gap-2">
                  <span class="text-sm font-medium text-ink">{{ t('schedule.windowGroup', { n: index + 1 }) }}</span>
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    :aria-label="t('schedule.removeWindow')"
                    :disabled="loading || savingWindow || windowForm.windows.length <= 1"
                    @click="removeWindow(index)"
                  ><Trash2 class="size-4" /></Button>
                </div>
                <div class="grid gap-3 sm:grid-cols-2">
                  <label class="block space-y-1.5 text-sm font-medium text-ink">
                    <span>{{ t('schedule.start') }}</span>
                    <input v-model="win.start" type="time" class="w-full rounded-md border border-line bg-panel px-3 py-2" :disabled="loading || savingWindow" />
                  </label>
                  <label class="block space-y-1.5 text-sm font-medium text-ink">
                    <span>{{ t('schedule.end') }}</span>
                    <input v-model="win.end" type="time" class="w-full rounded-md border border-line bg-panel px-3 py-2" :disabled="loading || savingWindow" />
                  </label>
                </div>
                <div class="rounded-md bg-panel-soft px-3 py-2 text-sm text-ink-soft">
                  <span>{{ t('schedule.duration') }}: {{ windowSummary(win) }}</span>
                  <span v-if="isOvernight(win)" class="ml-2 text-pine">{{ t('schedule.overnight') }}</span>
                </div>
              </div>
              <Button type="button" variant="outline" :disabled="loading || savingWindow" @click="addWindow">
                <Plus class="size-4" />{{ t('schedule.addWindow') }}
              </Button>
            </div>

            <label class="flex items-start gap-2 rounded-md border border-line p-3 text-sm text-ink">
              <input v-model="windowForm.enabled" type="checkbox" class="mt-0.5 accent-pine" :disabled="loading || savingWindow" />
              <span><b>{{ t('schedule.enable') }}</b><span class="mt-0.5 block text-xs font-normal text-ink-soft">{{ t('schedule.enableHint') }}</span></span>
            </label>
            <label class="flex items-start gap-2 rounded-md border border-line p-3 text-sm text-ink">
              <input v-model="windowForm.autoResume" type="checkbox" class="mt-0.5 accent-pine" :disabled="loading || savingWindow" />
              <span><b>{{ t('schedule.autoResume') }}</b><span class="mt-0.5 block text-xs font-normal text-ink-soft">{{ t('schedule.autoResumeHint') }}</span></span>
            </label>
            <Button :disabled="loading || savingWindow || !formValid" @click="void saveWindow()">
              <LoaderCircle v-if="savingWindow" class="size-4 animate-spin" />
              <Save v-else class="size-4" />{{ t('schedule.saveWindow') }}
            </Button>
            <p v-if="formError" class="text-xs text-warn" role="alert">{{ t(formError) }}</p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><ListOrdered class="size-4 text-pine" />{{ t('schedule.queueTitle') }}</CardTitle>
            <CardDescription>{{ t('schedule.queueHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <div class="grid gap-3 sm:grid-cols-2">
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('schedule.book') }}</span>
                <select v-model="newTask.book" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || queueLocked || !books.length">
                  <option value="" disabled>{{ loading ? t('common.loading') : books.length ? t('schedule.chooseBook') : t('schedule.noBooks') }}</option>
                  <option v-for="book in books" :key="book.name" :value="book.name" :disabled="book.has_bilingual">
                    {{ book.name }}{{ book.has_bilingual ? ` · ${t('schedule.alreadyTranslated')}` : '' }}
                  </option>
                </select>
              </label>
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('schedule.modelSource') }}</span>
                <select v-model="newTask.modelSource" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || queueLocked">
                  <option value="cloud">{{ t('schedule.cloud') }}</option>
                  <option value="local">{{ t('schedule.local') }}</option>
                </select>
              </label>
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('schedule.sourceLanguage') }}</span>
                <select v-model="newTask.sourceLanguage" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || queueLocked">
                  <option value="auto">{{ t('schedule.autoLanguage') }}</option>
                  <option v-for="language in languages" :key="`source-${language.code}`" :value="language.code">{{ language.code }} · {{ language.name }}</option>
                </select>
              </label>
              <label class="block space-y-1.5 text-sm font-medium text-ink">
                <span>{{ t('schedule.targetLanguage') }}</span>
                <select v-model="newTask.language" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || queueLocked">
                  <option v-for="language in languages" :key="`target-${language.code}`" :value="language.code">{{ language.code }} · {{ language.name }}</option>
                </select>
              </label>
            </div>
            <div v-if="selectedScheduleIsEpub" class="flex flex-wrap gap-4 rounded-md border border-line/80 bg-panel-soft/60 px-3 py-2 text-xs text-ink">
              <label v-if="selectedScheduleSourceIsJa" class="inline-flex items-center gap-1.5 font-medium">
                <input v-model="newTask.jaRuby" type="checkbox" class="size-3.5 accent-pine" :disabled="loading || queueLocked" />
                {{ t('studio.jaRubyEnable') }}
              </label>
              <label v-if="selectedScheduleSourceIsJa && newTask.jaRuby" class="inline-flex items-center gap-1.5">
                <input v-model="newTask.jaShortPairs" type="checkbox" class="size-3.5 accent-pine" :disabled="loading || queueLocked" />
                {{ t('study.shortPairs') }}
              </label>
              <label class="inline-flex items-center gap-1.5 font-medium">
                <input v-model="newTask.autoExportAzw3" type="checkbox" class="size-3.5 accent-pine" :disabled="loading || queueLocked" />
                {{ t('studio.autoExportAzw3') }}
              </label>
            </div>
            <div class="rounded-md bg-panel-soft p-3 text-xs text-ink-soft">{{ t('schedule.defaultsHint') }}</div>
            <div class="flex flex-wrap gap-2">
              <Button type="button" variant="outline" :disabled="queueLocked || !newTask.book || !config" @click="addBook">
                <Plus class="size-4" />{{ t('schedule.addBook') }}
              </Button>
              <Button type="button" :disabled="queueLocked || !queueDirty" @click="void saveQueue()">
                <LoaderCircle v-if="savingQueue" class="size-4 animate-spin" />
                <Save v-else class="size-4" />{{ t('schedule.saveQueue') }}
              </Button>
            </div>
            <p v-if="scheduledTaskRunning" class="text-xs text-warn">{{ t('schedule.queueLocked') }}</p>
            <div v-else-if="!loading && !config" class="flex flex-wrap items-center gap-2 text-xs text-warn" role="status">
              {{ t('schedule.queueConfigMissing') }}
              <Button size="sm" variant="outline" :disabled="loadingDefaults" @click="retryQueueDefaults">{{ loadingDefaults ? t('common.loading') : t('common.retry') }}</Button>
            </div>
            <p v-else-if="!loading && !savingQueue && !queueDirty" class="text-xs text-ink-soft">{{ t('schedule.queueNoChanges') }}</p>

            <ol v-if="queue.length" class="space-y-2" aria-label="Scheduled translation queue">
              <li v-for="(item, index) in queue" :key="`${item.book}-${index}`" class="flex min-w-0 items-center gap-2 rounded-md border border-line p-2.5">
                <span class="flex size-7 shrink-0 items-center justify-center rounded-full bg-panel-soft text-xs font-semibold text-ink">{{ index + 1 }}</span>
                <div class="min-w-0 flex-1">
                  <p class="truncate text-sm font-medium text-ink">{{ item.book }}</p>
                  <p class="truncate text-xs text-ink-soft">{{ item.model_source === 'local' ? t('schedule.local') : t('schedule.cloud') }} · {{ item.source_language }} → {{ item.language }}</p>
                </div>
                <Badge :tone="item.state === 'current' ? 'green' : 'amber'">{{ itemState(item.state) }}</Badge>
                <div class="flex shrink-0 items-center">
                  <Button type="button" size="icon-sm" variant="ghost" :aria-label="t('schedule.moveUp')" :disabled="queueLocked || index === 0" @click="moveBook(index, -1)"><ArrowUp class="size-4" /></Button>
                  <Button type="button" size="icon-sm" variant="ghost" :aria-label="t('schedule.moveDown')" :disabled="queueLocked || index === queue.length - 1" @click="moveBook(index, 1)"><ArrowDown class="size-4" /></Button>
                  <Button type="button" size="icon-sm" variant="ghost" :aria-label="t('schedule.remove')" :disabled="queueLocked" @click="removeBook(index)"><Trash2 class="size-4" /></Button>
                </div>
              </li>
            </ol>
            <p v-else class="rounded-md border border-dashed border-line px-3 py-6 text-center text-sm text-ink-soft">{{ t('schedule.emptyQueue') }}</p>
            <p class="text-xs text-ink-soft">{{ t('schedule.queueCount', { count: queue.length }) }}</p>
          </CardContent>
        </Card>
      </div>

      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base">
              <Clock3 class="size-4 text-pine" />{{ t('schedule.nextAction') }}
              <Badge :variant="schedule?.enabled ? 'default' : 'secondary'">{{ schedule?.enabled ? t('schedule.enabled') : t('schedule.disabled') }}</Badge>
            </CardTitle>
          </CardHeader>
          <CardContent class="space-y-3 text-center">
            <p class="text-xs uppercase tracking-widest text-ink-soft">{{ schedule?.next_action === 'start' ? t('schedule.untilStart') : t('schedule.untilStop') }}</p>
            <p class="font-mono text-4xl font-semibold tabular-nums text-pine">{{ formatCountdown(remaining) }}</p>
            <p class="text-xs text-ink-soft">{{ t('schedule.expectedAt') }} {{ formatServerTime(schedule?.next_at || null) }} · {{ schedule?.timezone.label || '—' }}</p>
            <p class="text-sm text-ink">{{ t('schedule.boundTask') }}: {{ schedule?.task_book || t('schedule.noTask') }}</p>
            <div v-if="running" class="space-y-2 pt-2 text-left">
              <div class="flex justify-between text-xs text-ink-soft"><span>{{ currentTaskLabel }}</span><span>{{ Math.round(taskPct) }}%</span></div>
              <Progress :model-value="taskPct" />
              <p class="text-xs text-ink-soft">{{ taskStore.status?.done ?? 0 }} / {{ taskStore.status?.total ?? '—' }}</p>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="text-base">{{ t('schedule.events') }}</CardTitle>
            <CardDescription>{{ t('schedule.eventsHint') }}</CardDescription>
          </CardHeader>
          <CardContent>
            <ol v-if="schedule?.events.length" class="max-h-80 space-y-2 overflow-auto text-xs text-ink-soft" aria-label="Scheduler events">
              <li v-for="(event, index) in [...schedule.events].reverse()" :key="`${event}-${index}`" class="wrap-anywhere border-l-2 border-line pl-2">{{ event }}</li>
            </ol>
            <p v-else class="text-sm text-ink-soft">{{ t('schedule.noEvents') }}</p>
          </CardContent>
        </Card>
      </div>
    </div>
  </div>
</template>
