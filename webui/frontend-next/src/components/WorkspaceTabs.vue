<script setup lang="ts">
import { computed, getCurrentInstance } from 'vue'
import { useRoute } from 'vue-router'

export interface WorkspaceTabItem {
  to: string
  routeName: string
  label: string
}

defineProps<{
  tabs: WorkspaceTabItem[]
}>()

const hasRouter = computed(() => Boolean(getCurrentInstance()?.appContext.components.RouterLink))
const route = computed(() => (hasRouter.value ? useRoute() : undefined))
</script>

<template>
  <nav
    class="inline-flex flex-wrap items-center gap-1 rounded-xl border border-line/80 bg-panel/80 p-1 backdrop-blur-sm"
    aria-label="Workspace tabs"
  >
    <component
      :is="hasRouter ? 'RouterLink' : 'a'"
      v-for="tab in tabs"
      :key="tab.routeName"
      :to="hasRouter ? tab.to : undefined"
      :href="hasRouter ? undefined : tab.to"
      class="rounded-lg px-3 py-1.5 text-xs font-medium transition-all sm:text-sm"
      :class="route?.name === tab.routeName
        ? 'bg-gradient-to-r from-pine to-pine-soft text-paper shadow-xs'
        : 'text-ink-soft hover:bg-panel-soft/80 hover:text-ink'"
    >
      {{ tab.label }}
    </component>
  </nav>
</template>
