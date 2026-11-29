<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api'
import { task, appState } from '../store'

const sched = ref({ enabled: false, start: '23:00', end: '07:00', auto_resume: true, has_task: false })
const form = ref({ start: '23:00', end: '07:00', enabled: false, auto_resume: true })
const busy = ref(false)
const snack = ref({ show: false, text: '', color: 'success' })

const st = computed(() => task.status)

const HM_RE = /^([01]\d|2[0-3]):[0-5]\d$/
const timesValid = computed(() =>
  HM_RE.test(form.value.start || '') && HM_RE.test(form.value.end || ''))
const overnight = computed(() => timesValid.value && form.value.start > form.value.end)
const windowLen = computed(() => {
  if (!timesValid.value) return '—'
  const [sh, sm] = form.value.start.split(':').map(Number)
  const [eh, em] = form.value.end.split(':').map(Number)
  let mins = eh * 60 + em - (sh * 60 + sm)
  if (mins < 0) mins += 24 * 60
  return `${Math.floor(mins / 60)} 小时 ${mins % 60 ? mins % 60 + ' 分' : ''}`.trim()
})
const timeError = computed(() => {
  if (!timesValid.value) return '时间格式应为 HH:MM'
  if (form.value.start === form.value.end) return '开始和结束时间必须不同'
  return ''
})
const tzLabel = computed(() => sched.value.timezone?.label || '')

const cd = ref({ h: '00', m: '00', s: '00' })
let timer = null

async function load() {
  sched.value = await api.schedule()
  form.value = {
    start: sched.value.start, end: sched.value.end,
    enabled: sched.value.enabled, auto_resume: sched.value.auto_resume,
  }
  tickCountdown()
}

function tickCountdown() {
  let secs = sched.value.countdown ?? 0
  clearInterval(timer)
  timer = setInterval(() => {
    secs = Math.max(0, secs - 1)
    cd.value = {
      h: String(Math.floor(secs / 3600)).padStart(2, '0'),
      m: String(Math.floor((secs % 3600) / 60)).padStart(2, '0'),
      s: String(secs % 60).padStart(2, '0'),
    }
  }, 1000)
}

let pollTimer = null
onMounted(async () => {
  await load()
  pollTimer = setInterval(async () => {
    try {
      sched.value = await api.schedule()
      tickCountdown()
    } catch { /* 下次轮询重试 */ }
  }, 15000)
})
onBeforeUnmount(() => { clearInterval(timer); clearInterval(pollTimer) })

async function save() {
  busy.value = true
  try {
    sched.value = await api.saveSchedule({
      enabled: form.value.enabled, start: form.value.start, end: form.value.end,
      auto_resume: form.value.auto_resume,
    })
    tickCountdown()
    snack.value = { show: true, text: '计划已保存', color: 'success' }
  } catch (e) {
    snack.value = { show: true, text: e.message, color: 'error' }
  } finally { busy.value = false }
}

async function bindCurrentTask() {
  const p = appState.lastPayload
  if (!p) { snack.value = { show: true, text: '还没有运行过任务，请先在「翻译任务」页启动一次', color: 'warning' }; return }
  busy.value = true
  try {
    // lastPayload 已带 model_source / source_language；api_key 前后端都会剔除，计划永不存密钥
    sched.value = await api.saveSchedule({ task: { ...p, api_key: '', test: false } })
    tickCountdown()
    snack.value = { show: true, text: '已绑定上次的任务配置', color: 'success' }
  } catch (e) {
    snack.value = { show: true, text: e.message, color: 'error' }
  } finally { busy.value = false }
}

async function bindSelectedBook() {
  if (!appState.selectedBook) { snack.value = { show: true, text: '请先在书库中选择一本书', color: 'warning' }; return }
  busy.value = true
  try {
    const config = await api.config()
    const { language, source_language, temperature, translation_profile,
      max_segment_chars, single_translate, translation_first, glossary, use_context, prompt, model_source } = config
    // 语言是「每次任务」的选择：优先沿用最近一次启动任务所用的语言
    const last = appState.lastPayload || {}
    const base = { language: last.language || language || 'zh-hans',
      source_language: last.source_language || source_language || 'auto',
      temperature, single_translate,
      translation_profile, max_segment_chars, translation_first, glossary, use_context, prompt,
      model_source: model_source || 'cloud' }
    sched.value = await api.saveSchedule({
      task: { ...base, book: appState.selectedBook, only_filelist: appState.onlyFilelist || '', api_key: '' },
    })
    tickCountdown()
    snack.value = { show: true, text: '已绑定书库选中的书', color: 'success' }
  } catch (e) {
    snack.value = { show: true, text: e.message, color: 'error' }
  } finally { busy.value = false }
}

const sourceLabel = (s) => (s === 'local' ? '本地推理' : '云端推理')

function fmtIso(iso) { return iso ? iso.replace('T', ' ') : '—' }
</script>

<template>
  <div>
    <v-snackbar v-model="snack.show" :color="snack.color" timeout="3000" location="bottom right">{{ snack.text }}</v-snackbar>

    <!-- 编辑部落页眉 -->
    <header class="page-head">
      <div style="min-width:0">
        <div class="eyebrow">工作台 · 自动化</div>
        <h1 class="page-title">定时计划</h1>
        <p class="page-lede">设置每日运行窗口，到点自动开工、收工 —— 深夜挂机翻译的好帮手。</p>
      </div>
    </header>

    <v-row>
      <v-col cols="12" lg="7">
        <!-- 时间窗口 -->
        <v-card class="mb-4">
          <v-card-title class="d-flex align-center">
            <v-icon start color="primary">mdi-calendar-clock</v-icon>每日运行窗口
            <v-spacer />
            <v-chip size="small" :color="form.enabled ? 'success' : 'grey'" variant="tonal">
              {{ form.enabled ? '已启用' : '未启用' }}
            </v-chip>
          </v-card-title>
          <v-card-text>
            <v-sheet rounded="lg" class="pa-4 pb-2" color="surface-variant">
              <div class="text-caption text-medium-emphasis mb-2 text-center" style="letter-spacing:3px">
                按服务器时间<template v-if="tzLabel">（{{ tzLabel }}）</template>
              </div>
              <v-row no-gutters>
                <v-col cols="12" xl="6" class="text-center">
                  <div class="text-caption font-weight-medium mb-1">开始 {{ form.start }}</div>
                  <v-time-picker v-model="form.start" format="24hr" elevation="0" title="开始时间"
                                 class="w-100" color="primary" />
                </v-col>
                <v-col cols="12" xl="6" class="text-center">
                  <div class="text-caption font-weight-medium mb-1">结束 {{ form.end }}</div>
                  <v-time-picker v-model="form.end" format="24hr" elevation="0" title="结束时间"
                                 class="w-100" color="primary" />
                </v-col>
              </v-row>
              <div class="text-center pb-2">
                <v-alert v-if="timeError" type="error" variant="tonal" density="compact" class="mb-2">
                  {{ timeError }}
                </v-alert>
                <v-chip v-if="overnight" size="small" color="info" variant="tonal"
                        prepend-icon="mdi-weather-night">
                  跨天窗口：当天 {{ form.start }} 开始，次日 {{ form.end }} 结束
                </v-chip>
                <div class="text-caption text-medium-emphasis mt-2">
                  窗口时长 ≈ <b style="color:rgb(var(--v-theme-warning))">{{ windowLen }}</b>
                </div>
              </div>
            </v-sheet>

            <v-divider class="my-4" />

            <v-switch v-model="form.enabled" color="success" hide-details class="mb-3">
              <template #label>
                <div>
                  <div class="text-body-2 font-weight-medium">启用定时计划</div>
                  <div class="text-caption text-medium-emphasis">到开始时间自动启动任务；到结束时间自动停止（进度已保存）</div>
                </div>
              </template>
            </v-switch>
            <v-switch v-model="form.auto_resume" color="success" hide-details class="mb-4">
              <template #label>
                <div>
                  <div class="text-body-2 font-weight-medium">跨天自动续译</div>
                  <div class="text-caption text-medium-emphasis">第二天进入窗口时从断点继续（--resume），直到整本译完</div>
                </div>
              </template>
            </v-switch>

            <v-tooltip :text="timeError || '保存计划'" location="top" :disabled="!timeError">
              <template #activator="{ props: tp }">
                <span v-bind="tp" class="d-block">
                  <v-btn color="primary" block size="large" prepend-icon="mdi-content-save"
                         :loading="busy" :disabled="!!timeError" @click="save">保存计划</v-btn>
                </span>
              </template>
            </v-tooltip>
          </v-card-text>
        </v-card>

        <!-- 绑定任务 -->
        <v-card>
          <v-card-title class="d-flex align-center flex-wrap ga-1">
            <v-icon start color="primary">mdi-link-box-variant-outline</v-icon>计划绑定的任务
          </v-card-title>
          <v-card-text>
            <v-alert :type="sched.task_book ? 'info' : 'warning'" variant="tonal" density="compact" class="mb-4">
              当前绑定：<b>{{ sched.task_book || '（未绑定）' }}</b><span v-if="sched.completed"> · 已完成</span>
            </v-alert>
            <v-table v-if="sched.task_book" density="compact" class="bg-transparent mb-4">
              <tbody>
                <tr>
                  <td class="text-medium-emphasis" style="width:96px">推理来源</td>
                  <td>{{ sourceLabel(sched.task_model_source) }}（到点按来源实时取接口与密钥）</td>
                </tr>
                <tr>
                  <td class="text-medium-emphasis">语言</td>
                  <td>
                    {{ sched.task_source_language === 'auto' ? '自动识别源语言' : sched.task_source_language }}
                    → {{ sched.task_language || '—' }}
                  </td>
                </tr>
              </tbody>
            </v-table>
            <div class="d-flex ga-3 flex-wrap">
              <v-btn prepend-icon="mdi-bookmark-plus" :loading="busy" @click="bindSelectedBook">
                绑定书库选中的书
              </v-btn>
              <v-btn prepend-icon="mdi-history" :loading="busy" :disabled="!appState.lastPayload"
                     @click="bindCurrentTask">
                绑定上次的任务配置
              </v-btn>
            </div>
            <div class="text-caption text-medium-emphasis mt-3">
              绑定所选书籍时使用已保存的模型设置与推理来源。计划只记录来源（cloud / local），
              运行时按来源实时读取 API Key 或本地模型端口——之后修改模型设置即刻生效。
            </div>
          </v-card-text>
        </v-card>
      </v-col>

      <v-col cols="12" lg="5">
        <!-- 倒计时 -->
        <v-card class="mb-4">
          <v-card-title class="d-flex align-center">
            <v-icon :color="sched.in_window && sched.enabled ? 'success' : 'grey'"
                    :class="{ 'pulse-dot': sched.in_window && sched.enabled }">mdi-circle</v-icon>
            <span class="ml-2">{{ sched.in_window && sched.enabled ? '正处于运行窗口' : '窗口外 · 待命' }}</span>
          </v-card-title>
          <v-card-text class="text-center pa-6">
            <div class="text-caption text-medium-emphasis mb-2" style="letter-spacing:3px">
              {{ sched.next_action === 'start' ? '距自动开工还有' : '距自动收工还有' }}
            </div>
            <div class="countdown-num" style="color:rgb(var(--v-theme-primary))">
              {{ cd.h }}<span class="text-medium-emphasis">:</span>{{ cd.m }}<span class="text-medium-emphasis">:</span>{{ cd.s }}
            </div>
            <div class="text-caption text-medium-emphasis mt-3">
              预计{{ sched.next_action === 'start' ? '开始' : '停止' }}于
              <b style="font-family:'Roboto Mono',monospace;color:rgb(var(--v-theme-on-surface))">{{ fmtIso(sched.next_at) }}</b>
            </div>
            <div v-if="st.state === 'running'" class="mt-4">
              <v-progress-linear :model-value="st.pct ?? 0" color="success" height="6" rounded striped />
              <div class="text-caption text-medium-emphasis mt-2" style="font-family:'Roboto Mono',monospace">
                进行中：{{ st.done }} / {{ st.total ?? '—' }} 段（{{ st.pct?.toFixed(1) ?? '—' }}%）
              </div>
            </div>
          </v-card-text>
        </v-card>

        <!-- 调度日志 -->
        <v-card>
          <v-card-title class="d-flex align-center flex-wrap ga-1">
            <v-icon start color="primary">mdi-text-box-multiple-outline</v-icon>调度日志
          </v-card-title>
          <v-card-text style="max-height:340px;overflow-y:auto">
            <div v-if="!sched.events?.length" class="text-center text-medium-emphasis pa-4">暂无记录</div>
            <v-timeline v-else density="compact" side="end" line-inset="8" class="pa-0">
              <v-timeline-item
                v-for="(e, i) in [...sched.events].reverse()" :key="i"
                size="x-small" dot-color="primary"
              >
                <div class="text-caption" style="font-family:'Roboto Mono',monospace;word-break:break-all">{{ e }}</div>
              </v-timeline-item>
            </v-timeline>
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>

<style scoped>
.pulse-dot { animation: pdot 1.4s ease-in-out infinite; }
@keyframes pdot { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
</style>
