<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, watchEffect } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Activity, BookOpen, CalendarClock, ChevronLeft, ChevronRight, Cpu, FileText, Languages, LayoutDashboard, Library, Menu, Moon, Settings, Sun, X } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { useUiStore } from '../stores/ui'
import { useTaskStore } from '../stores/task'
import { useDocumentTaskStore } from '../stores/document-task'
import { api, type LocalModelSetupStatus } from '../api'

const ui = useUiStore()
const route = useRoute()
const { t } = useI18n()
const sidebarOpen = ref(false)
const sidebarCollapsed = ref(false)
const currentNav = computed(() => route.name === 'document-review' ? 'documents'
  : route.name === 'book-detail' ? 'library' : route.name)
const isNavActive = (name: string) => currentNav.value === name

const navItems = [
  { name: 'dashboard', to: '/', icon: LayoutDashboard, labelKey: 'shell.navDashboard' },
  { name: 'library', to: '/library', icon: Library, labelKey: 'shell.navLibrary' },
  { name: 'translation', to: '/translate', icon: Languages, labelKey: 'shell.navTranslation' },
  { name: 'models', to: '/models', icon: Cpu, labelKey: 'shell.navModels' },
  { name: 'schedule', to: '/schedule', icon: CalendarClock, labelKey: 'shell.navSchedule' },
  { name: 'documents', to: '/documents', icon: FileText, labelKey: 'shell.navDocuments' },
  { name: 'layout', to: '/layout', icon: BookOpen, labelKey: 'shell.navLayout' },
  { name: 'monitor', to: '/monitor', icon: Activity, labelKey: 'shell.navMonitor' },
  { name: 'settings', to: '/settings', icon: Settings, labelKey: 'shell.navSettings' },
] as const
const groups = [
  { label: 'shell.groupReading', items: ['dashboard', 'library', 'layout'] },
  { label: 'shell.groupWorkflow', items: ['translation', 'documents', 'schedule'] },
  { label: 'shell.groupSystem', items: ['models', 'monitor', 'settings'] },
].map((group) => ({ ...group, links: group.items.flatMap((name) => navItems.filter((item) => item.name === name)) }))
const pageTitle = computed(() => {
  const item = navItems.find((entry) => entry.name === currentNav.value)
  return t(route.name === 'document-review' ? 'documents.reviewPages' : item?.labelKey || 'shell.appTitle')
})

const task = useTaskStore()
task.useStreamLifetime()
const documentTask = useDocumentTaskStore()
documentTask.useStreamLifetime()
const modelSetup = ref<LocalModelSetupStatus | null>(null)
let statusTimer: ReturnType<typeof setInterval> | undefined
let refreshingModel = false

async function refreshBackground(): Promise<void> {
  if (!task.connected) void task.refreshOnce()
  if (refreshingModel) return
  refreshingModel = true
  try { modelSetup.value = await api.localModelSetupStatus() }
  catch { modelSetup.value = null }
  finally { refreshingModel = false }
}

const running = computed(() => [
  { active: ['running', 'stopping'].includes(task.status?.state || ''), to: '/translate',
    label: 'shell.runTranslation', pct: task.status?.pct },
  { active: ['running', 'stopping', 'building'].includes(documentTask.status?.state || ''),
    to: { path: '/documents', query: { id: documentTask.status?.doc_id || undefined } },
    label: 'shell.runDocument', pct: documentTask.status?.pct },
  { active: ['running', 'stopping'].includes(modelSetup.value?.state || ''), to: '/models',
    label: modelSetup.value?.progress?.stage === 'download' ? 'shell.runDownload' : 'shell.runModel',
    pct: modelSetup.value?.progress?.pct },
].filter((item) => item.active))

watchEffect(() => { document.title = `${pageTitle.value} · ${t('shell.appTitle')}` })
onMounted(() => {
  void refreshBackground()
  statusTimer = setInterval(() => { if (!document.hidden) void refreshBackground() }, 5000)
})
onUnmounted(() => clearInterval(statusTimer))

watch(
  () => route.fullPath,
  () => {
    sidebarOpen.value = false
  },
)
</script>

<template>
  <div class="flex min-h-dvh">
    <a
      href="#main"
      class="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-[60] focus:rounded focus:bg-panel focus:px-3 focus:py-1.5 focus:text-sm"
    >
      {{ t('common.skipToContent') }}
    </a>

    <!-- 桌面侧栏 -->
    <aside
      class="sticky top-0 hidden h-dvh shrink-0 flex-col border-r border-line bg-panel transition-[width] duration-150 lg:flex"
      :class="sidebarCollapsed ? 'w-16' : 'w-56'"
    >
      <div class="flex items-center gap-2 px-4 py-4" :class="sidebarCollapsed ? 'justify-center px-2' : ''">
        <span class="flex h-8 w-8 items-center justify-center rounded-md bg-pine text-paper">
          <BookOpen class="h-4 w-4" aria-hidden="true" />
        </span>
        <div v-if="!sidebarCollapsed" class="min-w-0">
          <p class="truncate text-sm font-semibold text-ink">{{ t('shell.appTitle') }}</p>
          <p class="truncate text-[11px] text-ink-soft">{{ t('shell.appSubtitle') }}</p>
        </div>
      </div>
      <nav class="flex-1 space-y-3 overflow-y-auto px-2" aria-label="Main">
        <div v-for="group in groups" :key="group.label" class="space-y-1">
          <p v-if="!sidebarCollapsed" class="px-3 text-[11px] font-medium text-ink-soft">{{ t(group.label) }}</p>
        <RouterLink
          v-for="item in group.links"
          :key="item.name"
          :to="item.to"
          class="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium transition-colors"
          :class="
            [
              isNavActive(item.name)
                ? 'bg-accent-soft text-pine'
                : 'text-ink-soft hover:bg-panel-soft hover:text-ink',
              sidebarCollapsed ? 'justify-center px-2' : 'gap-2.5 px-3',
            ]
          "
          :aria-current="isNavActive(item.name) ? 'page' : undefined"
          :aria-label="sidebarCollapsed ? t(item.labelKey) : undefined"
          :title="sidebarCollapsed ? t(item.labelKey) : undefined"
        >
          <component :is="item.icon" class="h-4 w-4 shrink-0" aria-hidden="true" />
          <span v-if="!sidebarCollapsed">{{ t(item.labelKey) }}</span>
        </RouterLink>
        </div>
      </nav>
      <p v-if="!sidebarCollapsed" class="border-t border-line px-4 py-3 text-[11px] leading-relaxed text-ink-soft">
        {{ t('shell.workspaceHint') }}
      </p>
    </aside>

    <!-- 移动端抽屉 -->
    <Teleport to="body">
      <div v-if="sidebarOpen" class="fixed inset-0 z-50 lg:hidden">
        <div
          class="absolute inset-0 bg-ink/40"
          aria-hidden="true"
          @click="sidebarOpen = false"
        />
        <nav
          class="absolute inset-y-0 left-0 flex w-64 flex-col overflow-y-auto border-r border-line bg-panel shadow-lg"
          aria-label="Mobile"
        >
          <div class="flex items-center justify-between px-4 py-4">
            <p class="text-sm font-semibold text-ink">{{ t('shell.appTitle') }}</p>
            <Button variant="ghost" size="icon-sm" :aria-label="t('common.close')" @click="sidebarOpen = false">
              <X />
            </Button>
          </div>
          <div v-for="group in groups" :key="group.label" class="mb-2">
            <p class="px-4 text-[11px] font-medium text-ink-soft">{{ t(group.label) }}</p>
          <RouterLink
            v-for="item in group.links"
            :key="item.name"
            :to="item.to"
            class="flex items-center gap-2.5 rounded-md px-4 py-2.5 text-sm font-medium"
            :class="
              isNavActive(item.name)
                ? 'bg-accent-soft text-pine'
                : 'text-ink-soft hover:bg-panel-soft hover:text-ink'
            "
          >
            <component :is="item.icon" class="h-4 w-4 shrink-0" aria-hidden="true" />
            {{ t(item.labelKey) }}
          </RouterLink>
          </div>
        </nav>
      </div>
    </Teleport>

    <div class="flex min-w-0 flex-1 flex-col">
      <header
        class="sticky top-0 z-40 flex flex-wrap items-center gap-2 border-b border-line bg-panel/95 px-4 py-2.5 backdrop-blur"
      >
        <Button
          variant="ghost"
          size="icon-sm"
          class="hidden lg:inline-flex"
          :aria-label="sidebarCollapsed ? t('shell.expandNav') : t('shell.collapseNav')"
          :aria-expanded="!sidebarCollapsed"
          @click="sidebarCollapsed = !sidebarCollapsed"
        >
          <ChevronRight v-if="sidebarCollapsed" />
          <ChevronLeft v-else />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          class="lg:hidden"
          :aria-label="t('shell.openMenu')"
          @click="sidebarOpen = true"
        >
          <Menu />
        </Button>
        <h1 class="min-w-0 flex-1 truncate text-sm font-semibold text-ink md:text-base">
          {{ pageTitle }}
        </h1>
        <div v-if="running.length" class="order-last flex w-full flex-wrap gap-1.5 md:order-none md:w-auto">
          <RouterLink v-for="item in running" :key="item.label" :to="item.to"
            class="rounded-full border border-line bg-accent-soft px-2 py-1 text-xs font-medium text-pine hover:underline">
            {{ t(item.label) }}<template v-if="item.pct != null"> · {{ Math.round(item.pct) }}%</template>
          </RouterLink>
        </div>
        <Button
          variant="ghost"
          size="icon-sm"
          :aria-label="ui.theme === 'dark' ? t('shell.themeToLight') : t('shell.themeToDark')"
          @click="ui.toggleTheme()"
        >
          <Sun v-if="ui.theme === 'dark'" />
          <Moon v-else />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          :aria-label="t('shell.language')"
          @click="ui.toggleLocale()"
        >
          <Languages class="size-4" />
          <span class="hidden sm:inline">{{ t('shell.language') }}</span>
        </Button>
      </header>

      <main id="main" class="min-w-0 flex-1 px-4 py-5 sm:px-6 lg:px-8">
        <slot />
      </main>
    </div>
  </div>
</template>
