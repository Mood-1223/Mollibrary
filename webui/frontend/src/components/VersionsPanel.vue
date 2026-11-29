<script setup>
// 每书版本快照：每次成功完成的运行都会把双语正本归档一份（每书最多保留 20 份）。
// 仅经后端版本索引下载（version_id），不接受任何用户路径。
import { onMounted, ref, watch } from 'vue'
import { api } from '../api'
import { errorMessage, fmtBytes, fmtTs, RUN_STATUS_META, FORMAT_META } from '../store'

const props = defineProps({
  book: { type: String, default: '' },   // 源书文件名
})

const versions = ref([])
const loading = ref(false)
const err = ref('')
const expanded = ref(false)

async function load() {
  if (!props.book) return
  loading.value = true
  err.value = ''
  try {
    const r = await api.versions(props.book)
    versions.value = r.versions || []
  } catch (e) {
    err.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)
// 书架切换选中书时重载该书版本
watch(() => props.book, (b, prev) => { if (b && b !== prev) load() })
defineExpose({ load })
</script>

<template>
  <div>
    <div class="d-flex align-center ga-2 mb-1">
      <v-icon size="18" color="primary">mdi-history</v-icon>
      <span class="text-subtitle-2 font-weight-bold">历史版本</span>
      <v-chip v-if="versions.length" size="x-small" variant="tonal" class="mono">{{ versions.length }}</v-chip>
      <v-spacer />
      <v-btn icon size="x-small" variant="text" :loading="loading" @click="load">
        <v-icon size="16">mdi-refresh</v-icon>
      </v-btn>
    </div>

    <div v-if="loading" class="text-caption text-medium-emphasis">正在读取版本记录…</div>
    <div v-else-if="err" class="text-caption text-medium-emphasis">版本记录暂不可用：{{ err }}</div>
    <div v-else-if="!versions.length" class="text-caption text-medium-emphasis">
      还没有版本快照 —— 每次成功完成会自动归档一份正本（每书保留最近 20 份）。
    </div>

    <v-list v-else density="compact" class="bg-transparent pa-0" :style="expanded ? '' : 'max-height:216px;overflow-y:auto'">
      <v-list-item v-for="v in versions" :key="v.version_id" class="px-1">
        <template #prepend>
          <v-icon size="18" :color="(FORMAT_META[v.format] || {}).color || 'grey'">
            {{ (FORMAT_META[v.format] || {}).icon || 'mdi-file-outline' }}
          </v-icon>
        </template>
        <v-list-item-title class="text-body-2 mono" style="word-break:break-all">
          {{ v.file_name }}
        </v-list-item-title>
        <v-list-item-subtitle class="text-caption">
          {{ fmtTs(v.created_at) }} · {{ fmtBytes(v.size) }}
          <template v-if="v.run_id"> · <span class="mono">{{ v.run_id }}</span></template>
          <template v-if="v.status && v.status !== 'completed'">
            · {{ (RUN_STATUS_META[v.status] || {}).label || v.status }}
          </template>
        </v-list-item-subtitle>
        <template #append>
          <v-btn icon size="small" variant="text" color="primary"
                 :href="api.versionDownloadUrl(v.version_id)">
            <v-icon>mdi-download</v-icon>
          </v-btn>
        </template>
      </v-list-item>
    </v-list>
    <v-btn v-if="versions.length > 4" size="x-small" variant="text" class="mt-1"
           @click="expanded = !expanded">
      {{ expanded ? '收起' : `展开全部 ${versions.length} 份` }}
    </v-btn>
  </div>
</template>
