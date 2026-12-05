<script setup lang="ts">
import { ref, watch } from 'vue'
import { BookOpen } from 'lucide-vue-next'
import { coverUrl } from '../api'

const props = defineProps<{ name: string; title: string }>()
const failed = ref(false)

// 换书时重置回退状态，让新封面有机会加载
watch(
  () => props.name,
  () => {
    failed.value = false
  },
)
</script>

<template>
  <div class="relative aspect-[3/4] w-full overflow-hidden rounded-md border border-line bg-panel-soft">
    <img
      v-if="!failed"
      :key="props.name"
      :src="coverUrl(props.name)"
      :alt="props.title"
      loading="lazy"
      class="h-full w-full object-cover"
      @error="failed = true"
    />
    <div v-else class="flex h-full w-full flex-col items-center justify-center gap-1.5 text-pine-soft">
      <BookOpen class="h-7 w-7" aria-hidden="true" />
      <span class="line-clamp-3 max-w-[90%] text-center text-[10px] leading-tight text-ink-soft">
        {{ props.title }}
      </span>
    </div>
  </div>
</template>
