<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BookOpen,
  CalendarClock,
  Clock3,
  Cpu,
  ExternalLink,
  FileText,
  FolderOpen,
  Languages,
  Library as LibraryIcon,
  RefreshCw,
  Upload,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Progress } from '@/components/ui/progress'
import { api, downloadUrl, type DocTaskStatus, type LocalModelHealth, type OutputRow, type ScheduleStatus, type ServerInfo } from '../api'
import { errorMessage } from '../stores/library'
import { useTaskStore } from '../stores/task'
import { useDocumentTaskStore } from '../stores/document-task'
import { formatServerTime, formatSize, formatTimestamp } from '../utils/format'

const { t, te } = useI18n()
const task = useTaskStore()

const info = ref<ServerInfo | null>(null)
const docStatus = ref<DocTaskStatus | null>(null)
const docLoaded = ref(false)
const documentTask = useDocumentTaskStore()
documentTask.useStreamLifetime()
watch(() => documentTask.status, (snapshot) => {
  if (snapshot) {
    docStatus.value = snapshot
    docLoaded.value = true
  }
})
const modelHealth = ref<LocalModelHealth | null>(null)
const modelLoaded = ref(false)
const schedule = ref<ScheduleStatus | null>(null)
const scheduleLoaded = ref(false)
const outputs = ref<OutputRow[]>([])
const outputsLoaded = ref(false)
const outputsUnavailable = ref(false)
const booksLoaded = ref(false)
const booksCount = ref<number | null>(null)
const error = ref<string | null>(null)

async function load(): Promise<void> {
  error.value = null
  booksLoaded.value = false
  docLoaded.value = false
  modelLoaded.value = false
  scheduleLoaded.value = false
  outputsLoaded.value = false
  outputsUnavailable.value = false
  booksCount.value = null
  outputs.value = []
  const results = await Promise.allSettled([
    api.info(),
    api.listBooks(),
    api.docStatus(),
    api.localModelHealth(),
    api.schedule(),
    api.outputs(),
  ])
  const [rInfo, rBooks, rDoc, rModel, rSchedule, rOutputs] = results
  if (rInfo.status === 'fulfilled') info.value = rInfo.value
  if (rBooks.status === 'fulfilled') booksCount.value = rBooks.value.length
  booksLoaded.value = true
  if (rDoc.status === 'fulfilled') {
    docStatus.value = rDoc.value
  }
  docLoaded.value = true
  if (rModel.status === 'fulfilled') {
    modelHealth.value = rModel.value
  }
  modelLoaded.value = true
  if (rSchedule.status === 'fulfilled') {
    schedule.value = rSchedule.value
  }
  scheduleLoaded.value = true
  if (rOutputs.status === 'fulfilled') {
    outputs.value = rOutputs.value.slice(0, 5)
  }
  outputsUnavailable.value = rOutputs.status === 'rejected'
  outputsLoaded.value = true
  if (results.every((r) => r.status === 'rejected')) {
    error.value = errorMessage((rInfo as PromiseRejectedResult).reason)
  }
}

onMounted(load)
task.useStreamLifetime()

const taskRunning = (): boolean => task.status?.state === 'running' || task.status?.state === 'stopping'

function docStateVariant(state: string | null): 'default' | 'secondary' | 'destructive' {
  if (state === 'running') return 'default'
  if (state === 'failed' || state === 'cancelled') return 'destructive'
  return 'secondary'
}

function stateLabel(state: string): string {
  const key = `dashboard.state_${state}`
  return te(key) ? t(key) : t('common.unavailable')
}

async function openBooksDir(): Promise<void> {
  try {
    await api.revealDirectory('books')
  } catch (err) {
    error.value = errorMessage(err)
  }
}

async function openOutputFile(name: string): Promise<void> {
  try {
    await api.openOutput(name)
  } catch (err) {
    error.value = errorMessage(err)
  }
}

async function revealOutputFolder(name: string): Promise<void> {
  try {
    await api.revealOutput(name)
  } catch (err) {
    error.value = errorMessage(err)
  }
}
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-6">
    <section class="studio-hero px-5 py-5 sm:px-6 sm:py-6">
      <div class="relative flex flex-wrap items-center justify-between gap-4">
        <div class="space-y-1.5">
          <p class="inline-flex items-center gap-1.5 rounded-full border border-pine/20 bg-accent-soft/80 px-2.5 py-0.5 text-[11px] font-semibold tracking-wide text-pine">
            <span class="size-1.5 rounded-full bg-pine" aria-hidden="true" />
            {{ t('shell.appSubtitle') }}
          </p>
          <h2 class="font-display text-2xl font-semibold tracking-tight text-ink sm:text-[1.65rem]">{{ t('dashboard.title') }}</h2>
          <p class="max-w-xl text-sm text-ink-soft">{{ t('dashboard.subtitle') }}</p>
        </div>
        <div class="flex flex-wrap gap-2">
          <Button as-child>
            <RouterLink to="/library" class="flex items-center gap-1.5">
              <Upload class="size-4" />{{ t('dashboard.quickUpload') }}
            </RouterLink>
          </Button>
          <Button as-child variant="outline">
            <RouterLink to="/library/merge" class="flex items-center gap-1.5">
              <BookOpen class="size-4" />{{ t('bookMerge.title') }}
            </RouterLink>
          </Button>
          <Button as-child variant="outline">
            <RouterLink to="/translate" class="flex items-center gap-1.5">
              <Languages class="size-4" />{{ t('dashboard.quickTranslate') }}
            </RouterLink>
          </Button>
          <Button v-if="info?.local_open" variant="outline" @click="openBooksDir">
            <FolderOpen class="size-4" />{{ t('library.openBooksDir') }}
          </Button>
        </div>
      </div>
    </section>

    <div v-if="error" class="flex flex-wrap items-center gap-3 rounded-lg border border-danger/40 bg-danger/10 px-4 py-3">
      <p class="text-sm text-danger">{{ error }}</p>
      <Button variant="outline" size="sm" @click="load">
        <RefreshCw class="size-3.5" />{{ t('common.retry') }}
      </Button>
    </div>

    <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
      <!-- 书库 -->
      <Card class="studio-card-lift">
        <CardHeader>
          <CardTitle class="flex items-center gap-2.5 text-base">
            <span class="flex size-8 items-center justify-center rounded-lg bg-accent-soft text-pine ring-1 ring-pine/15">
              <LibraryIcon class="size-4" aria-hidden="true" />
            </span>
            {{ t('dashboard.cardLibrary') }}
          </CardTitle>
          <CardDescription v-if="booksCount !== null">{{ t('dashboard.cardLibraryHint', { count: booksCount }) }}</CardDescription>
          <CardDescription v-else-if="booksLoaded">{{ t('common.unavailable') }}</CardDescription>
          <CardDescription v-else>{{ t('common.loading') }}</CardDescription>
        </CardHeader>
        <CardContent v-if="booksCount !== null">
          <RouterLink to="/library" class="text-sm font-medium text-pine hover:underline">
            {{ t('dashboard.viewAll') }}
          </RouterLink>
        </CardContent>
        <CardContent v-else-if="booksLoaded" class="text-sm text-ink-soft">
          {{ t('common.unavailable') }}
        </CardContent>
      </Card>

      <!-- 翻译任务 -->
      <Card class="studio-card-lift">
        <CardHeader>
          <CardTitle class="flex items-center gap-2.5 text-base">
            <span class="flex size-8 items-center justify-center rounded-lg bg-accent-soft text-pine ring-1 ring-pine/15">
              <BookOpen class="size-4" aria-hidden="true" />
            </span>
            {{ t('dashboard.cardTask') }}
          </CardTitle>
        </CardHeader>
        <CardContent class="space-y-2 text-sm">
          <template v-if="task.status && (taskRunning() || task.status.state === 'done' || task.status.book)">
            <p class="truncate text-ink">
              <span class="text-ink-soft">{{ t('dashboard.taskBook') }}: </span>{{ task.status.book ?? '—' }}
            </p>
            <div v-if="task.status.pct !== null" class="space-y-1">
              <Progress :model-value="task.status.pct" aria-hidden="true" />
              <p class="text-xs text-ink-soft">
                {{ t('dashboard.taskProgress') }}: {{ task.status.done }}/{{ task.status.total }}
                <template v-if="task.status.speed"> · {{ t('dashboard.taskSpeed') }}: {{ task.status.speed }}</template>
                <template v-if="task.status.eta"> · {{ t('dashboard.taskEta') }}: {{ task.status.eta }}</template>
              </p>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <Badge :variant="taskRunning() ? 'default' : 'secondary'">{{ stateLabel(task.status.state) }}</Badge>
              <Badge v-if="task.status.resume_used" variant="outline">{{ t('dashboard.taskResume') }}</Badge>
              <Badge v-if="task.status.started_by_scheduler" variant="outline">{{ t('dashboard.taskScheduler') }}</Badge>
            </div>
          </template>
          <p v-else-if="task.status" class="text-ink-soft">{{ t('dashboard.taskIdle') }}</p>
          <p v-else-if="task.statusUnavailable" class="text-ink-soft">{{ t('common.unavailable') }}</p>
          <p v-else class="text-ink-soft">{{ t('common.loading') }}</p>
          <RouterLink to="/translate" class="inline-block font-medium text-pine hover:underline">{{ t('shell.navTranslation') }}</RouterLink>
        </CardContent>
      </Card>

      <!-- PDF 任务 -->
      <Card class="studio-card-lift">
        <CardHeader class="flex flex-row items-center justify-between gap-2">
          <CardTitle class="flex items-center gap-2.5 text-base">
            <span class="flex size-8 items-center justify-center rounded-lg bg-accent-soft text-pine ring-1 ring-pine/15">
              <FileText class="size-4" aria-hidden="true" />
            </span>
            {{ t('dashboard.cardDoc') }}
          </CardTitle>
          <Badge v-if="docLoaded && docStatus?.state" :variant="docStateVariant(docStatus.state)">{{ stateLabel(docStatus.state) }}</Badge>
        </CardHeader>
        <CardContent class="space-y-2 text-sm">
          <template v-if="docLoaded && docStatus">
            <p v-if="docStatus.state && docStatus.state !== 'idle'" class="truncate text-ink">
              {{ docStatus.title || docStatus.doc_id || '—' }}
            </p>
            <div v-if="docStatus.pct !== null" class="space-y-1">
              <Progress :model-value="docStatus.pct" aria-hidden="true" />
              <p class="text-xs text-ink-soft">
                <template v-if="docStatus.stage">{{ t('dashboard.docStage') }}: {{ docStatus.stage }} · </template>
                {{ docStatus.done ?? 0 }}/{{ docStatus.total ?? 0 }}
              </p>
            </div>
            <p v-else class="text-ink-soft">{{ t('dashboard.docIdle') }}</p>
          </template>
          <p v-else-if="docLoaded" class="text-ink-soft">{{ t('dashboard.docUnavailable') }}</p>
          <p v-else class="text-ink-soft">{{ t('common.loading') }}</p>
          <RouterLink :to="{ path: '/documents', query: { id: docStatus?.doc_id || undefined } }" class="inline-block font-medium text-pine hover:underline">{{ t('shell.navDocuments') }}</RouterLink>
        </CardContent>
      </Card>

      <!-- 本地模型 -->
      <Card class="studio-card-lift">
        <CardHeader class="flex flex-row items-center justify-between gap-2">
          <CardTitle class="flex items-center gap-2.5 text-base">
            <span class="flex size-8 items-center justify-center rounded-lg bg-accent-soft text-pine ring-1 ring-pine/15">
              <Cpu class="size-4" aria-hidden="true" />
            </span>
            {{ t('dashboard.cardModel') }}
          </CardTitle>
          <Badge v-if="modelLoaded && modelHealth?.available" :tone="modelHealth.healthy ? 'green' : 'amber'">
            {{ modelHealth.healthy ? t('dashboard.modelHealthy') : t('dashboard.modelUnhealthy') }}
          </Badge>
        </CardHeader>
        <CardContent class="space-y-1.5 text-sm">
          <template v-if="modelLoaded && modelHealth">
            <p v-if="!modelHealth.available" class="text-ink-soft">{{ t('dashboard.modelNotConfigured') }}</p>
            <template v-else>
              <p v-if="modelHealth.model_label || modelHealth.model_name" class="truncate text-ink" :title="modelHealth.model_label || modelHealth.model_key || modelHealth.model_name">
                {{ modelHealth.model_label || modelHealth.model_key || modelHealth.model_name }}
              </p>
              <p v-if="!modelHealth.healthy && modelHealth.hint" class="text-xs leading-relaxed text-warn">{{ modelHealth.hint }}</p>
            </template>
          </template>
          <p v-else-if="modelLoaded" class="text-ink-soft">{{ t('common.unavailable') }}</p>
          <p v-else class="text-ink-soft">{{ t('common.loading') }}</p>
          <RouterLink to="/models" class="inline-block font-medium text-pine hover:underline">{{ t('shell.navModels') }}</RouterLink>
        </CardContent>
      </Card>

      <!-- 定时计划 -->
      <Card class="studio-card-lift">
        <CardHeader>
          <CardTitle class="flex items-center gap-2.5 text-base">
            <span class="flex size-8 items-center justify-center rounded-lg bg-accent-soft text-pine ring-1 ring-pine/15">
              <CalendarClock class="size-4" aria-hidden="true" />
            </span>
            {{ t('dashboard.cardSchedule') }}
          </CardTitle>
        </CardHeader>
        <CardContent class="space-y-1 text-sm">
          <template v-if="scheduleLoaded && schedule">
            <p v-if="!schedule.enabled" class="text-ink-soft">{{ t('dashboard.scheduleDisabled') }}</p>
            <template v-else>
              <p class="flex items-center gap-1.5 text-ink">
                <Clock3 class="size-3.5 text-ink-soft" aria-hidden="true" />
                {{ t('dashboard.scheduleWindow') }}: {{ schedule.start }} – {{ schedule.end }}
                <Badge v-if="schedule.in_window" variant="default">{{ t('dashboard.scheduleInWindow') }}</Badge>
              </p>
              <p class="text-xs text-ink-soft">{{ schedule.next_action }} · {{ formatServerTime(schedule.next_at) }} · {{ schedule.timezone.label }}</p>
              <p class="text-xs text-ink-soft">
                {{ t('dashboard.scheduleBook') }}: {{ schedule.task_book ?? t('dashboard.scheduleNone') }}
              </p>
            </template>
          </template>
          <p v-else-if="scheduleLoaded" class="text-ink-soft">{{ t('common.unavailable') }}</p>
          <p v-else class="text-ink-soft">{{ t('common.loading') }}</p>
          <RouterLink to="/schedule" class="inline-block font-medium text-pine hover:underline">{{ t('shell.navSchedule') }}</RouterLink>
        </CardContent>
      </Card>

      <!-- 近期成品 -->
      <Card class="studio-card-lift sm:col-span-2 lg:col-span-1">
        <CardHeader>
          <CardTitle class="flex items-center gap-2.5 text-base">
            <span class="flex size-8 items-center justify-center rounded-lg bg-accent-soft text-pine ring-1 ring-pine/15">
              <ExternalLink class="size-4" aria-hidden="true" />
            </span>
            {{ t('dashboard.cardOutputs') }}
          </CardTitle>
        </CardHeader>
        <CardContent class="space-y-2 text-sm">
          <template v-if="outputsLoaded">
            <p v-if="outputsUnavailable" class="text-ink-soft">{{ t('common.unavailable') }}</p>
            <p v-else-if="outputs.length === 0" class="text-ink-soft">{{ t('dashboard.outputsNone') }}</p>
            <ul v-else class="space-y-2.5">
              <li v-for="o in outputs" :key="o.name" class="flex items-start justify-between gap-2 min-w-0">
                <div class="min-w-0 flex-1">
                  <a
                    :href="downloadUrl('/api/download', { name: o.name })"
                    class="block truncate font-medium text-ink hover:text-pine hover:underline"
                    :title="o.name"
                  >{{ o.name }}</a>
                  <p class="text-xs text-ink-soft">{{ formatSize(o.size) }} · {{ formatTimestamp(o.mtime) }}</p>
                </div>
                <div v-if="info?.local_open" class="flex shrink-0 items-center gap-0.5">
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    :title="t('common.openFile')"
                    :aria-label="`${t('common.openFile')} ${o.name}`"
                    @click="openOutputFile(o.name)"
                  >
                    <ExternalLink class="size-3.5" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    :title="t('common.revealFolder')"
                    :aria-label="`${t('common.revealFolder')} ${o.name}`"
                    @click="revealOutputFolder(o.name)"
                  >
                    <FolderOpen class="size-3.5" />
                  </Button>
                </div>
              </li>
            </ul>
            <RouterLink v-if="outputs.length > 0" to="/library" class="text-sm font-medium text-pine hover:underline">
              {{ t('dashboard.viewAll') }}
            </RouterLink>
          </template>
          <p v-else class="text-ink-soft">{{ t('common.loading') }}</p>
        </CardContent>
      </Card>
    </div>
  </div>
</template>
