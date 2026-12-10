<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { coverUrl } from '../api'

const props = withDefaults(defineProps<{
  name: string
  title: string
  author?: string
  format?: string
  hasCover?: boolean
}>(), {
  author: '',
  format: '',
  hasCover: undefined,
})

const failed = ref(false)

// 换书或服务端确认存在封面时重置状态
watch(
  () => [props.name, props.hasCover] as const,
  () => {
    failed.value = false
  },
)

const shouldShowImage = computed(() => props.hasCover !== false && !failed.value)

const CLOTH_PALETTES = [
  'from-[#355341] via-[#2b4435] to-[#213529] text-[#f3efe3]', // 松墨绿
  'from-[#5d4738] via-[#4c3a2d] to-[#3a2c22] text-[#f5efe6]', // 亚麻褐
  'from-[#36495c] via-[#2b3b4b] to-[#212e3b] text-[#eef2f5]', // 黛青蓝
  'from-[#6e4539] via-[#5a372d] to-[#462a22] text-[#f7eee8]', // 暖赭石
  'from-[#3f4b46] via-[#323c38] to-[#262f2c] text-[#eef0ec]', // 岩灰青
]

const palette = computed(() => {
  let hash = 0
  for (let i = 0; i < props.name.length; i += 1) {
    hash = ((hash << 5) - hash + props.name.charCodeAt(i)) | 0
  }
  return CLOTH_PALETTES[Math.abs(hash) % CLOTH_PALETTES.length]!
})

const badgeText = computed(() => {
  if (props.format) return props.format.toUpperCase()
  const match = /\.([a-z0-9]+)$/i.exec(props.name)
  return match ? match[1]!.toUpperCase() : 'BOOK'
})
</script>

<template>
  <div class="relative aspect-[3/4] w-full overflow-hidden rounded-xl border border-line/80 bg-panel-soft shadow-sm transition-all duration-300 group-hover:-translate-y-1.5 group-hover:shadow-xl">
    <img
      v-if="shouldShowImage"
      :key="props.name"
      :src="coverUrl(props.name)"
      :alt="props.title"
      loading="lazy"
      class="h-full w-full object-cover transition-transform duration-500 group-hover:scale-[1.03]"
      @error="failed = true"
    />
    <div
      v-else
      class="relative flex h-full w-full flex-col justify-between bg-gradient-to-br p-3.5 pl-4.5 select-none"
      :class="palette"
    >
      <!-- 书脊凹槽与高光 -->
      <div class="pointer-events-none absolute inset-y-0 left-0 w-2.5 bg-gradient-to-r from-black/30 via-black/10 to-white/10" aria-hidden="true" />
      <div class="pointer-events-none absolute inset-y-2.5 right-2.5 left-4 rounded-sm border border-current/20" aria-hidden="true" />

      <div class="relative flex items-center justify-between gap-1">
        <span class="rounded border border-current/30 bg-black/15 px-1.5 py-0.5 text-[9px] font-medium tracking-wider opacity-85">
          {{ badgeText }}
        </span>
      </div>

      <div class="relative my-auto px-1 text-center">
        <p class="font-display line-clamp-4 text-sm leading-snug font-semibold tracking-tight drop-shadow-xs">
          {{ props.title }}
        </p>
      </div>

      <div class="relative truncate text-center text-[10px] opacity-75">
        {{ props.author || 'Mollibrary' }}
      </div>
    </div>
    <!-- 封面斜向玻璃高光 -->
    <div
      class="pointer-events-none absolute inset-0 bg-gradient-to-tr from-transparent via-white/0 to-white/25 opacity-0 transition-opacity duration-300 group-hover:opacity-100"
      aria-hidden="true"
    />
  </div>
</template>
