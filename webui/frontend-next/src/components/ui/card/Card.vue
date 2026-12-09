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
        'bg-card/88 backdrop-blur-md text-card-foreground border-line/75 flex flex-col gap-6 rounded-xl border py-6 shadow-[0_2px_14px_-4px_rgba(41,51,45,0.07)] dark:shadow-[0_4px_22px_-6px_rgba(0,0,0,0.42)]',
        props.class,
      )
    "
  >
    <slot />
  </div>
</template>
