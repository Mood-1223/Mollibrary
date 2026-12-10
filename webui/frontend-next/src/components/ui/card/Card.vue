<script setup lang="ts">
import type { HTMLAttributes } from "vue"
import { cn } from "cn"

const props = defineProps<{
  class?: HTMLAttributes["class"]
}>()
</script>

<template>
  <div
    data-slot="card"
    :class="
      cn(
        'studio-card bg-card/78 backdrop-blur-xl text-card-foreground border-line/75 flex flex-col gap-6 rounded-2xl border py-6',
        props.class,
      )
    "
  >
    <slot />
  </div>
</template>
