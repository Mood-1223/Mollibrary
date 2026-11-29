<script setup>
// 运行日志对话框：拉取某次运行（run_id）的持久化日志尾部。
// 日志文件在服务器 webui/runs/<run_id>/task.log，log_path 仅作展示/复制。
import { ref, watch } from 'vue'
import { api } from '../api'
import { copyToClipboard, errorMessage, toast } from '../store'

const open = defineModel({ type: Boolean, default: false })

const props = defineProps({
  runId: { type: String, default: '' },
  logPath: { type: String, default: '' },
  bookName: { type: String, default: '' },
})

const lines = ref([])
const loading = ref(false)
const err = ref('')

async function load() {
  if (!props.runId) return
  loading.value = true
  err.value = ''
  lines.value = []
  try {
    const text = await api.taskRunLog(props.runId)
    lines.value = String(text).split('\n')
    if (lines.value.length && lines.value[lines.value.length - 1] === '') lines.value.pop()
  } catch (e) {
    err.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

watch(open, (v) => { if (v) load() })

async function copyPath() {
  try {
    await copyToClipboard(props.logPath)
    toast('日志路径已复制')
  } catch (e) {
    toast(`复制失败：${errorMessage(e)}`, 'error')
  }
}
</script>

<template>
  <v-dialog v-model="open" max-width="860" scrollable>
    <v-card>
      <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center ga-2">
        <v-icon color="primary">mdi-card-text-outline</v-icon>
        运行日志
        <span v-if="bookName" class="text-body-2 text-medium-emphasis font-weight-regular text-truncate">
          {{ bookName }}
        </span>
        <v-chip v-if="runId" size="x-small" variant="tonal" class="mono">{{ runId }}</v-chip>
        <v-spacer />
        <v-btn icon size="small" variant="text" @click="open = false">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </v-card-title>

      <v-card-text v-if="logPath" class="pb-0 pt-3">
        <div class="d-flex align-center ga-2 flex-wrap">
          <span class="text-caption text-medium-emphasis">日志文件</span>
          <code class="mono log-path">{{ logPath }}</code>
          <v-btn size="x-small" variant="text" prepend-icon="mdi-content-copy" @click="copyPath">复制路径</v-btn>
          <v-spacer />
          <v-btn size="small" variant="outlined" prepend-icon="mdi-download"
                 :href="api.taskRunLogUrl(runId, true)">下载完整日志</v-btn>
        </div>
        <v-divider class="my-3" />
      </v-card-text>

      <v-card-text style="min-height:220px;max-height:56vh;overflow-y:auto" class="pa-0">
        <div v-if="loading" class="text-center text-medium-emphasis pa-8">
          <v-progress-circular indeterminate color="primary" size="28" class="mb-2" />
          <div class="text-caption">正在读取运行日志…</div>
        </div>
        <v-alert v-else-if="err" type="warning" variant="tonal" density="compact" class="ma-4">
          运行日志读取失败：{{ err }}
        </v-alert>
        <div v-else class="log-terminal" style="border-radius:0;max-height:52vh">
          <div v-for="(l, i) in lines" :key="i" class="tl" :class="l.startsWith('[webui]') ? 't-webui' : ''">{{ l }}</div>
          <div v-if="!lines.length" style="color:#6e7681;padding:8px 0">日志为空</div>
        </div>
      </v-card-text>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.log-path {
  font-size: 11px;
  word-break: break-all;
  max-width: 420px;
}
</style>
