<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, watchEffect } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  Activity, BookOpen, CalendarClock, ChevronLeft, ChevronRight, CircleOff,
  Cpu, FileText, Languages, LayoutDashboard, Library, Menu, Moon, Settings,
  Snowflake, Sparkles, Sun, X,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import {
  DialogContent, DialogOverlay, DialogPortal, DialogRoot, DialogTitle, DialogTrigger,
} from 'reka-ui'
import AmbientBackdrop from './AmbientBackdrop.vue'
import InteractiveEffects from './InteractiveEffects.vue'
import { useUiStore } from '../stores/ui'
import { useTaskStore } from '../stores/task'
import { useDocumentTaskStore } from '../stores/document-task'
import { useLocalModelStore } from '../stores/local-model'

const ui = useUiStore()
const route = useRoute()
const { t } = useI18n()
const sidebarOpen = ref(false)
const sidebarCollapsed = ref(false)
const currentNav = computed(() => route.name === 'document-review' ? 'documents'
  : (route.name === 'book-detail' || route.name === 'book-merge') ? 'library' : route.name)
const isNavActive = (name: string) => currentNav.value === name

const navItems = [
  { name: 'dashboard', to: '/', icon: LayoutDashboard, labelKey: 'shell.navDashboard', secondary: false },
  { name: 'library', to: '/library', icon: Library, labelKey: 'shell.navLibrary', secondary: false },
  { name: 'layout', to: '/layout', icon: BookOpen, labelKey: 'shell.navLayout', secondary: false },
  { name: 'translation', to: '/translate', icon: Languages, labelKey: 'shell.navTranslation', secondary: false },
  { name: 'schedule', to: '/schedule', icon: CalendarClock, labelKey: 'shell.navSchedule', secondary: true },
  { name: 'documents', to: '/documents', icon: FileText, labelKey: 'shell.navDocuments', secondary: false },
  { name: 'models', to: '/models', icon: Cpu, labelKey: 'shell.navModels', secondary: false },
  { name: 'settings', to: '/settings', icon: Settings, labelKey: 'shell.navSettings', secondary: false },
  { name: 'monitor', to: '/monitor', icon: Activity, labelKey: 'shell.navMonitor', secondary: true },
] as const

const groups = [
  { label: 'shell.groupReading', items: ['dashboard', 'library', 'layout'] },
  { label: 'shell.groupWorkflow', items: ['translation', 'schedule', 'documents'] },
  { label: 'shell.groupSystem', items: ['models', 'settings', 'monitor'] },
].map((group) => ({ ...group, links: group.items.flatMap((name) => navItems.filter((item) => item.name === name)) }))

const pageTitle = computed(() => {
  if (route.name === 'document-review') return t('documents.reviewPages')
  if (route.name === 'book-merge') return t('bookMerge.title')
  const item = navItems.find((entry) => entry.name === currentNav.value)
  return t(item?.labelKey || 'shell.appTitle')
})

const task = useTaskStore()
task.useStreamLifetime()
const documentTask = useDocumentTaskStore()
documentTask.useStreamLifetime()
const localModel = useLocalModelStore()
let statusTimer: ReturnType<typeof setInterval> | undefined
let desktopViewport: MediaQueryList | undefined

function closeDrawerOnDesktop(event: MediaQueryListEvent): void {
  if (event.matches) sidebarOpen.value = false
}

async function refreshBackground(): Promise<void> {
  if (!task.connected) void task.refreshOnce()
  await localModel.refreshSetupStatus()
}

const running = computed(() => [
  { active: ['running', 'stopping'].includes(task.status?.state || ''), to: '/translate',
    label: 'shell.runTranslation', pct: task.status?.pct },
  { active: ['running', 'stopping', 'building'].includes(documentTask.status?.state || ''),
    to: { path: '/documents', query: { id: documentTask.status?.doc_id || undefined } },
    label: 'shell.runDocument', pct: documentTask.status?.pct },
  { active: ['running', 'stopping'].includes(localModel.setupStatus.state || ''), to: '/models',
    label: localModel.setupStatus.progress?.stage === 'download' ? 'shell.runDownload' : 'shell.runModel',
    pct: localModel.setupStatus.progress?.pct },
].filter((item) => item.active))

const topProgressPct = computed(() => {
  const first = running.value[0]
  if (!first) return 0
  return first.pct != null ? Math.max(8, Math.min(100, Math.round(first.pct))) : 35
})

const effectLabel = computed(() => (ui.effect === 'on' ? t('shell.effectOn') : t('shell.effectOff')))

watchEffect(() => { document.title = `${pageTitle.value} · ${t('shell.appTitle')}` })
onMounted(() => {
  void refreshBackground()
  statusTimer = setInterval(() => { if (!document.hidden) void refreshBackground() }, 5000)
  desktopViewport = window.matchMedia('(min-width: 64rem)')
  desktopViewport.addEventListener('change', closeDrawerOnDesktop)
})
onUnmounted(() => {
  clearInterval(statusTimer)
  desktopViewport?.removeEventListener('change', closeDrawerOnDesktop)
})

watch(
  () => route.fullPath,
  () => {
    sidebarOpen.value = false
  },
)
</script>

<template>
  <AmbientBackdrop />
  <InteractiveEffects />
  <div class="relative z-10 flex min-h-dvh">
    <a
      href="#main"
      class="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-[60] focus:rounded focus:bg-panel focus:px-3 focus:py-1.5 focus:text-sm"
    >
      {{ t('common.skipToContent') }}
    </a>

    <!-- 桌面侧栏 -->
    <aside
      class="sticky top-0 hidden h-dvh shrink-0 flex-col border-r border-line/70 bg-panel/72 backdrop-blur-xl transition-[width,background-color] duration-200 lg:flex"
      :class="sidebarCollapsed ? 'w-16' : 'w-58'"
    >
      <div class="flex items-center gap-2.5 px-4 py-4" :class="sidebarCollapsed ? 'justify-center px-2' : ''">
        <span class="fx-breathe flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-pine via-pine to-pine-soft text-paper shadow-sm ring-1 ring-white/25">
          <BookOpen class="h-4 w-4" aria-hidden="true" />
        </span>
        <div v-if="!sidebarCollapsed" class="min-w-0">
          <p class="font-display truncate text-sm font-semibold text-ink">{{ t('shell.appTitle') }}</p>
          <p class="truncate text-[11px] text-ink-soft">{{ t('shell.appSubtitle') }}</p>
        </div>
      </div>
      <nav class="flex-1 space-y-4 overflow-y-auto px-2.5 py-1" aria-label="Main">
        <div v-for="group in groups" :key="group.label" class="space-y-0.5">
          <p v-if="!sidebarCollapsed" class="px-2.5 pb-1 text-[10px] font-semibold tracking-wider uppercase text-ink-soft/80">
            {{ t(group.label) }}
          </p>
          <RouterLink
            v-for="item in group.links"
            :key="item.name"
            :to="item.to"
            class="nav-link-fx group flex items-center rounded-lg py-2 text-sm font-medium transition-all duration-150 active:scale-[0.97]"
            :class="[
              isNavActive(item.name)
                ? 'bg-gradient-to-r from-accent-soft via-accent-soft/85 to-accent-soft/35 text-pine shadow-[inset_3px_0_0_0_var(--pine),0_1px_8px_-4px_color-mix(in_srgb,var(--pine)_35%,transparent)]'
                : 'text-ink-soft hover:bg-panel-soft/75 hover:text-ink',
              sidebarCollapsed ? 'justify-center px-2' : (item.secondary ? 'gap-2.5 pl-6 pr-3 text-[13px]' : 'gap-2.5 px-3'),
            ]"
            :aria-current="isNavActive(item.name) ? 'page' : undefined"
            :aria-label="sidebarCollapsed ? t(item.labelKey) : undefined"
            :title="sidebarCollapsed ? t(item.labelKey) : undefined"
          >
            <component :is="item.icon" class="h-4 w-4 shrink-0 transition-transform duration-200 group-hover:scale-110 group-hover:-rotate-6" aria-hidden="true" />
            <span v-if="!sidebarCollapsed" class="truncate">{{ t(item.labelKey) }}</span>
          </RouterLink>
        </div>
      </nav>
      <p v-if="!sidebarCollapsed" class="border-t border-line/70 px-4 py-3 text-[11px] leading-relaxed text-ink-soft">
        {{ t('shell.workspaceHint') }}
      </p>
    </aside>

    <div class="flex min-w-0 flex-1 flex-col">
      <header
        class="relative sticky top-0 z-40 flex flex-wrap items-center gap-2 border-b border-line/70 bg-panel/72 px-4 py-2.5 backdrop-blur-xl transition-colors duration-300"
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
        <!-- 移动端抽屉 -->
        <DialogRoot v-model:open="sidebarOpen">
          <DialogTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              class="lg:hidden"
              :aria-label="t('shell.openMenu')"
            >
              <Menu />
            </Button>
          </DialogTrigger>
          <DialogPortal>
            <DialogOverlay class="fixed inset-0 z-50 bg-ink/40 backdrop-blur-xs lg:hidden" />
            <DialogContent
              class="fixed inset-y-0 left-0 z-50 flex w-64 flex-col overflow-y-auto border-r border-line/80 bg-panel/95 backdrop-blur-md shadow-lg outline-none lg:hidden"
              :aria-describedby="undefined"
            >
              <div class="flex items-center justify-between px-4 py-4">
                <DialogTitle class="font-display text-sm font-semibold text-ink">{{ t('shell.appTitle') }}</DialogTitle>
                <Button variant="ghost" size="icon-sm" :aria-label="t('common.close')" @click="sidebarOpen = false">
                  <X />
                </Button>
              </div>
              <nav aria-label="Mobile">
                <div v-for="group in groups" :key="group.label" class="mb-3 space-y-0.5 px-2">
                  <p class="px-3 pb-1 text-[10px] font-semibold tracking-wider uppercase text-ink-soft/80">{{ t(group.label) }}</p>
                  <RouterLink
                    v-for="item in group.links"
                    :key="item.name"
                    :to="item.to"
                    class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium"
                    :class="[
                      isNavActive(item.name)
                        ? 'bg-accent-soft text-pine'
                        : 'text-ink-soft hover:bg-panel-soft hover:text-ink',
                      item.secondary ? 'pl-6 text-[13px]' : '',
                    ]"
                    :aria-current="isNavActive(item.name) ? 'page' : undefined"
                    @click="sidebarOpen = false"
                  >
                    <component :is="item.icon" class="h-4 w-4 shrink-0 transition-transform duration-200 group-hover:scale-110 group-hover:-rotate-6" aria-hidden="true" />
                    {{ t(item.labelKey) }}
                  </RouterLink>
                </div>
              </nav>
            </DialogContent>
          </DialogPortal>
        </DialogRoot>
        <p class="font-display min-w-0 flex-1 truncate text-sm font-semibold text-ink md:text-base">
          {{ pageTitle }}
        </p>
        <div v-if="running.length" class="order-last flex w-full flex-wrap gap-1.5 md:order-none md:w-auto">
          <RouterLink
            v-for="item in running"
            :key="item.label"
            :to="item.to"
            class="inline-flex items-center gap-1.5 rounded-full border border-pine/30 bg-accent-soft/85 px-2.5 py-1 text-xs font-medium text-pine hover:underline"
          >
            <span class="size-1.5 animate-pulse rounded-full bg-pine" aria-hidden="true" />
            {{ t(item.label) }}<template v-if="item.pct != null"> · {{ Math.round(item.pct) }}%</template>
          </RouterLink>
        </div>
        <Button
          variant="outline"
          size="sm"
          class="rounded-full px-3"
          :class="ui.effect === 'on' ? 'border-pine/40 bg-accent-soft/80 text-pine shadow-xs' : 'text-ink-soft'"
          :aria-pressed="ui.effect === 'on'"
          :aria-label="t('shell.effectToggle', { mode: effectLabel })"
          :title="t('shell.effectToggle', { mode: effectLabel })"
          @click="ui.toggleEffect()"
        >
          <CircleOff v-if="ui.effect === 'off'" class="size-3.5 text-ink-soft" />
          <Snowflake v-else-if="ui.theme === 'dark'" class="size-3.5 text-pine" />
          <Sparkles v-else class="size-3.5 text-pine" />
          <span class="hidden md:inline text-xs font-medium">{{ effectLabel }}</span>
        </Button>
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
        <!-- 顶栏底部 2px 渐变活动细线 -->
        <div
          v-if="running.length"
          class="pointer-events-none absolute inset-x-0 bottom-0 h-[2px] overflow-hidden bg-line/40"
          aria-hidden="true"
        >
          <div
            class="h-full bg-gradient-to-r from-pine via-pine-soft to-emerald-400 transition-[width] duration-500"
            :style="{ width: `${topProgressPct}%` }"
          />
        </div>
      </header>

      <main id="main" class="min-w-0 flex-1 px-4 py-5 sm:px-6 lg:px-8">
        <slot />
      </main>
    </div>
  </div>
</template>
