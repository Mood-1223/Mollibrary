<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Activity, BookOpen, CalendarClock, ChevronLeft, ChevronRight, FileText, Languages, LayoutDashboard, Library, Menu, Moon, Settings, Sun, X } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { useUiStore } from '../stores/ui'

const ui = useUiStore()
const route = useRoute()
const { t } = useI18n()
const sidebarOpen = ref(false)
const sidebarCollapsed = ref(false)
const isNavActive = (name: string) => route.name === name || (name === 'documents' && route.name === 'document-review')

const navItems = [
  { name: 'dashboard', to: '/', icon: LayoutDashboard, labelKey: 'shell.navDashboard' },
  { name: 'library', to: '/library', icon: Library, labelKey: 'shell.navLibrary' },
  { name: 'translation', to: '/translate', icon: Languages, labelKey: 'shell.navTranslation' },
  { name: 'models', to: '/models', icon: Settings, labelKey: 'shell.navModels' },
  { name: 'schedule', to: '/schedule', icon: CalendarClock, labelKey: 'shell.navSchedule' },
  { name: 'documents', to: '/documents', icon: FileText, labelKey: 'shell.navDocuments' },
  { name: 'layout', to: '/layout', icon: BookOpen, labelKey: 'shell.navLayout' },
  { name: 'monitor', to: '/monitor', icon: Activity, labelKey: 'shell.navMonitor' },
  { name: 'settings', to: '/settings', icon: Settings, labelKey: 'shell.navSettings' },
] as const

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
      <nav class="flex-1 space-y-1 px-2" aria-label="Main">
        <RouterLink
          v-for="item in navItems"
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
      </nav>
      <p v-if="!sidebarCollapsed" class="border-t border-line px-4 py-3 text-[11px] leading-relaxed text-ink-soft">
        {{ t('shell.phaseNote') }}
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
          class="absolute inset-y-0 left-0 flex w-64 flex-col border-r border-line bg-panel shadow-lg"
          aria-label="Mobile"
        >
          <div class="flex items-center justify-between px-4 py-4">
            <p class="text-sm font-semibold text-ink">{{ t('shell.appTitle') }}</p>
            <Button variant="ghost" size="icon-sm" :aria-label="t('common.close')" @click="sidebarOpen = false">
              <X />
            </Button>
          </div>
          <RouterLink
            v-for="item in navItems"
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
        </nav>
      </div>
    </Teleport>

    <div class="flex min-w-0 flex-1 flex-col">
      <header
        class="sticky top-0 z-40 flex items-center gap-2 border-b border-line bg-panel/95 px-4 py-2.5 backdrop-blur"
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
          <span class="lg:hidden">{{ t('shell.appTitle') }}</span>
          <span class="hidden lg:inline">{{ t('shell.phaseNote') }}</span>
        </h1>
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
