<script setup lang="ts">
import type { TocEntry } from '../api'

defineProps<{ entries: TocEntry[] }>()
</script>

<template>
  <ul class="space-y-1">
    <li v-for="(e, i) in entries" :key="`${e.href ?? i}-${e.title ?? ''}`">
      <p class="truncate text-sm text-ink" :title="e.title ?? ''">{{ e.title || '—' }}</p>
      <TocTree v-if="e.children.length > 0" :entries="e.children" class="ml-4 border-l border-line pl-3" />
    </li>
  </ul>
</template>
