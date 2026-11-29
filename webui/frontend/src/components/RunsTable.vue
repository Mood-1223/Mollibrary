<script setup>
// 任务历史（持久运行记录）：来自 webui/runs/runs.json 索引，新→旧。
// 每行：时间 / 书籍 / 模型 / 来源 / 状态 / 耗时 / 操作（日志 · 下载 · 续译 · 重译）。
import { onMounted, ref, watch } from 'vue'
import { api } from '../api'
import {
  errorMessage, fmtDuration, fmtTs, RUN_STATUS_META, CAUSE_META, task,
} from '../store'
import RunActions from './RunActions.vue'
import RunLogDialog from './RunLogDialog.vue'

const runs = ref([])
const loading = ref(false)
const err = ref('')
const logRun = ref(null)     // 当前查看日志的运行记录
const dlMenu = ref({})       // 当前展开下载菜单的 run_id

const LIMIT = 50

async function load() {
  loading.value = true
  err.value = ''
  try {
    const r = await api.taskRuns(LIMIT)
    runs.value = r.runs || []
  } catch (e) {
    err.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)
defineExpose({ load })

// 任务状态变化（如某次重放启动/结束）时自动刷新
watch(() => task.status.state, (s, prev) => {
  if (s !== prev) load()
})

function duration(r) {
  if (r.started_at == null) return '—'
  const end = r.finished_at ?? (r.status === 'running' ? Date.now() / 1000 : null)
  return end != null ? fmtDuration(end - r.started_at) : '—'
}

function dlDisabledReason(r) {
  if (!r.outputs?.length) return '该次运行没有成品输出'
  return ''
}
</script>

<template>
  <v-card>
    <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center ga-2">
      <v-icon start color="primary">mdi-clipboard-text-clock-outline</v-icon>
      任务历史
      <span class="text-caption text-medium-emphasis font-weight-regular">
        最近 {{ LIMIT }} 次（含定时计划启动）
      </span>
      <v-spacer />
      <v-btn icon size="small" variant="text" :loading="loading" @click="load">
        <v-icon>mdi-refresh</v-icon>
      </v-btn>
    </v-card-title>
    <v-card-text>
      <v-alert v-if="err" type="warning" variant="tonal" density="compact">
        运行记录暂不可用：{{ err }}
      </v-alert>

      <div v-else-if="!runs.length && !loading" class="text-center text-medium-emphasis pa-6">
        <v-icon size="32" style="opacity:.5" class="mb-2">mdi-clipboard-text-outline</v-icon>
        <div class="text-caption">还没有任务记录 —— 启动一次翻译后，这里会留下可追溯的运行历史</div>
      </div>

      <v-table v-else density="comfortable" class="runs-table">
        <thead>
          <tr>
            <th class="text-medium-emphasis col-time">开始时间</th>
            <th class="text-medium-emphasis">书籍</th>
            <th class="text-medium-emphasis col-model">模型</th>
            <th class="text-medium-emphasis col-source">来源</th>
            <th class="text-medium-emphasis">状态</th>
            <th class="text-medium-emphasis col-duration">耗时</th>
            <th class="text-medium-emphasis text-right">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in runs" :key="r.run_id">
            <td class="text-caption mono text-no-wrap col-time">{{ fmtTs(r.started_at) }}</td>
            <td class="text-body-2 col-book">
              <div class="text-truncate" :title="r.book">
                {{ r.book_name || String(r.book || '').replace(/.*[/\\]/, '') || '—' }}
              </div>
            </td>
            <td class="text-caption mono col-model">
              <div class="text-truncate" :title="r.model_name">{{ r.model_name || '—' }}</div>
            </td>
            <td class="col-source">
              <div class="d-flex ga-1 flex-wrap">
                <v-chip size="x-small" :color="r.started_by_scheduler ? 'info' : 'grey'" variant="tonal">
                  {{ r.started_by_scheduler ? '定时' : '手动' }}
                </v-chip>
                <v-chip size="x-small" :color="r.model_source === 'local' ? 'success' : 'primary'" variant="tonal">
                  {{ r.model_source === 'local' ? '本地' : '云端' }}
                </v-chip>
              </div>
            </td>
            <td>
              <div class="d-flex align-center ga-1 flex-wrap">
                <v-chip size="x-small" :color="(RUN_STATUS_META[r.status] || {}).color || 'grey'" variant="tonal"
                        :prepend-icon="(RUN_STATUS_META[r.status] || {}).icon">
                  {{ (RUN_STATUS_META[r.status] || {}).label || r.status }}
                </v-chip>
                <v-tooltip v-if="r.cause && CAUSE_META[r.cause]" :text="CAUSE_META[r.cause].hint" location="top" max-width="300">
                  <template #activator="{ props: tp }">
                    <v-chip v-bind="tp" size="x-small" :color="CAUSE_META[r.cause].color" variant="outlined">
                      {{ CAUSE_META[r.cause].label }}
                    </v-chip>
                  </template>
                </v-tooltip>
              </div>
            </td>
            <td class="text-caption mono text-no-wrap col-duration">{{ duration(r) }}</td>
            <td class="text-right">
              <div class="d-flex align-center justify-end ga-1">
                <v-tooltip text="查看运行日志" location="top">
                  <template #activator="{ props: tp }">
                    <v-btn v-bind="tp" icon size="small" variant="text" @click="logRun = r">
                      <v-icon size="18">mdi-card-text-outline</v-icon>
                    </v-btn>
                  </template>
                </v-tooltip>

                <v-menu v-if="(r.outputs?.length || 0) > 1" v-model="dlMenu[r.run_id]" location="bottom">
                  <template #activator="{ props: tp }">
                    <v-tooltip text="下载成品" location="top" :disabled="!!dlDisabledReason(r)">
                      <template #activator="{ props: tip }">
                        <span v-bind="tip">
                          <v-btn v-bind="tp" icon size="small" variant="text" color="primary">
                            <v-icon size="18">mdi-download</v-icon>
                          </v-btn>
                        </span>
                      </template>
                    </v-tooltip>
                  </template>
                  <v-list density="compact">
                    <v-list-item v-for="o in r.outputs" :key="o.file" :href="api.downloadUrl(o.file)">
                      <template #prepend>
                        <v-icon size="18">mdi-download</v-icon>
                      </template>
                      <v-list-item-title class="text-body-2 mono">{{ o.file }}</v-list-item-title>
                    </v-list-item>
                  </v-list>
                </v-menu>
                <v-tooltip v-else-if="r.outputs?.length === 1" text="下载成品" location="top">
                  <template #activator="{ props: tp }">
                    <v-btn v-bind="tp" icon size="small" variant="text" color="primary"
                           :href="api.downloadUrl(r.outputs[0].file)">
                      <v-icon size="18">mdi-download</v-icon>
                    </v-btn>
                  </template>
                </v-tooltip>
                <v-tooltip v-else :text="dlDisabledReason(r)" location="top">
                  <template #activator="{ props: tp }">
                    <span v-bind="tp">
                      <v-btn v-bind="tp" icon size="small" variant="text" disabled>
                        <v-icon size="18">mdi-download</v-icon>
                      </v-btn>
                    </span>
                  </template>
                </v-tooltip>

                <RunActions :run="r" compact :book-name="''" @started="load" />
              </div>
            </td>
          </tr>
        </tbody>
      </v-table>
      <div class="text-caption text-medium-emphasis mt-3">
        记录保留最近 200 次；「续译」需该书仍有断点进度，「重译」会先快照现有译文再从头开始。
      </div>
    </v-card-text>

    <RunLogDialog :model-value="logRun != null" :run-id="logRun?.run_id || ''"
                  :log-path="logRun?.log_path || ''" :book-name="logRun?.book_name || ''"
                  @update:model-value="(v) => { if (!v) logRun = null }" />
  </v-card>
</template>

<style scoped>
.runs-table :deep(th) { font-size: 12px; white-space: nowrap; }
.runs-table :deep(.col-book) { max-width: 220px; }
.runs-table :deep(.col-model) { max-width: 170px; }
.mono { font-family: 'Roboto Mono', ui-monospace, monospace; }

/* 窄视口逐列降级：保证 1037 / 768 宽度下整表可见，不出横向裁切 */
@media (max-width: 1550px) {
  .runs-table :deep(.col-model) { display: none; }
}
@media (max-width: 1279px) {
  .runs-table :deep(th), .runs-table :deep(td) { padding-left: 6px !important; padding-right: 6px !important; }
  .runs-table :deep(.col-source) { display: none; }
  .runs-table :deep(.col-time) { font-size: 11px; }
}
@media (max-width: 879px) {
  .runs-table :deep(.col-duration) { display: none; }
  .runs-table :deep(.col-book) { max-width: 130px; }
}
</style>
