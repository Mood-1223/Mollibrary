<script setup lang="ts">
import type { Component } from 'vue'

defineProps<{ icon?: Component; title: string; hint?: string }>()
</script>

<template>
  <div class="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-line px-6 py-10 text-center">
    <component :is="icon" v-if="icon" class="h-8 w-8 text-ink-soft/60" aria-hidden="true" />
    <p class="text-sm font-medium text-ink">{{ title }}</p>
    <p v-if="hint" class="max-w-sm text-xs text-ink-soft">{{ hint }}</p>
    <slot />
  </div>
</template>
