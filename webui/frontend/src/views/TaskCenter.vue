<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { task, appState, hydrateLogs, fmtDuration } from '../store'

const router = useRouter()

const languages = ref([])
const langItems = computed(() => languages.value.map((l) => ({ code: l.code, label: `${l.code} · ${l.name}` })))
const cfg = ref({})
const busy = ref(false)
const err = ref('')
const showKey = ref(false)
const saveAsDefault = ref(true)
const resume = ref(null)

// 模型自动获取
const modelList = ref([])
const modelsLoading = ref(false)
let lastFetchedBase = ''
const snack = reactive({ show: false, text: '', color: 'success' })

const form = reactive({
  model_name: '',
  api_key: '',
  api_base: '',
  language: 'zh-hans',
  temperature: 1.0,
  single_translate: false,
  use_context: false,
  translate_tags: 'p',
  translation_style: '',
  prompt: '',
  test: false,
  test_num: 10,
  proxy: '',
})

const st = computed(() => task.status)
const running = computed(() => ['running', 'stopping'].includes(st.value.state))
const dispPct = computed(() => (st.value.state === 'completed' ? 100 : st.value.pct ?? 0))

const elapsed = computed(() => {
  if (!st.value.started_at) return '—'
  const end = st.value.finished_at || Date.now() / 1000
  return fmtDuration(end - st.value.started_at)
})

const speed = computed(() => st.value.speed)
const spark = computed(() => {
  const pts = task.history.slice(-60)
  if (pts.length < 2) return null
  const w = 220, h = 44
  const ds = pts.map((p) => p.done)
  const min = Math.min(...ds), max = Math.max(...ds)
  const rng = max - min || 1
  const step = w / (pts.length - 1)
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${(i * step).toFixed(1)},${(h - 4 - ((p.done - min) / rng) * (h - 10)).toFixed(1)}`).join('')
  return { line, area: `${line}L${w},${h}L0,${h}Z` }
})

// ---- 模型列表自动拉取 ----
async function fetchModels(silent = false) {
  if (!form.api_base) return
  modelsLoading.value = true
  try {
    const r = await api.fetchModels(form.api_base, form.api_key)
    if (r.ok) {
      modelList.value = r.models
      lastFetchedBase = form.api_base
      if (!silent) notify(`获取到 ${r.models.length} 个模型`, 'success')
      // 当前模型名不在列表里且为空时，默认选中第一个
      if (!form.model_name && r.models.length) form.model_name = r.models[0]
    } else if (!silent) {
      notify(`模型列表获取失败：${r.error}（可手动输入模型名）`, 'warning')
    }
  } catch (e) {
    if (!silent) notify(`模型列表获取失败：${e.message}`, 'warning')
  } finally {
    modelsLoading.value = false
  }
}

function onBaseBlur() {
  if (form.api_base && form.api_base !== lastFetchedBase) fetchModels()
}

function notify(text, color = 'success') {
  snack.text = text; snack.color = color; snack.show = true
}

// ---- 日志 ----
const logBox = ref(null)
const autoScroll = ref(true)
watch(() => task.logs.length, async () => {
  if (!autoScroll.value) return
  await nextTick()
  if (logBox.value) logBox.value.scrollTop = logBox.value.scrollHeight
})

async function loadAll() {
  languages.value = await api.languages()
  cfg.value = await api.config()
  form.model_name = cfg.value.model_name || ''
  form.api_base = cfg.value.api_base || ''
  form.api_key = cfg.value.api_key || ''
  form.language = cfg.value.language || 'zh-hans'
  if (cfg.value.temperature != null) form.temperature = cfg.value.temperature
  if (form.api_base) fetchModels(true)
}

function buildPayload() {
  return {
    book: appState.selectedBook,
    model_name: form.model_name,
    api_key: form.api_key,
    api_base: form.api_base,
    language: form.language,
    temperature: form.temperature,
    single_translate: form.single_translate,
    use_context: form.use_context,
    translate_tags: form.translate_tags,
    translation_style: form.translation_style,
    prompt: form.prompt,
    test: form.test,
    test_num: form.test_num,
    proxy: form.proxy,
    only_filelist: appState.onlyFilelist || '',
    resume: resume.value,
  }
}

async function start() {
  if (!appState.selectedBook) { router.push('/'); return }
  busy.value = true; err.value = ''
  try {
    const payload = buildPayload()
    if (saveAsDefault.value) {
      await api.saveConfig({
        model: 'chatgptapi', model_name: form.model_name, api_key: form.api_key,
        api_base: form.api_base, language: form.language, temperature: form.temperature,
        single_translate: form.single_translate, use_context: form.use_context,
        prompt: form.prompt,
      })
    }
    await api.startTask(payload)
    appState.lastPayload = payload
    await hydrateLogs()
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = false
  }
}

async function stop() {
  busy.value = true
  try { await api.stopTask() } finally { busy.value = false }
}
const stopConfirm = ref(false)

const outputName = computed(() => {
  if (!st.value.book) return ''
  return st.value.book.replace(/\.[^.]+$/, '') + '_bilingual.epub'
})

onMounted(loadAll)
</script>

<template>
  <div>
    <v-snackbar v-model="snack.show" :color="snack.color" timeout="3000" location="bottom right">
      {{ snack.text }}
    </v-snackbar>

    <!-- 停止确认 -->
    <v-dialog v-model="stopConfirm" max-width="420">
      <v-card>
        <v-card-title class="text-h6">停止任务？</v-card-title>
        <v-card-text>停止后进度将保存为断点，之后可继续续译。</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="stopConfirm = false">取消</v-btn>
          <v-btn color="error" variant="flat" :loading="busy"
                 @click="stopConfirm = false; stop()">确认停止</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-alert v-if="err" type="error" variant="tonal" class="mb-4" closable @click:close="err = ''">
      <b>启动失败：</b>{{ err }}
    </v-alert>

    <!-- ============ 空闲：配置表单 ============ -->
    <template v-if="!running && st.state !== 'completed' && st.state !== 'failed'">
      <v-row>
        <v-col cols="12" lg="7">
          <!-- 书籍 -->
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-book-open-variant</v-icon>待翻译书籍
            </v-card-title>
            <v-card-text class="d-flex align-center ga-3">
              <v-icon size="34" color="secondary">mdi-file-document-outline</v-icon>
              <div class="flex-grow-1">
                <div class="text-body-1 font-weight-bold" style="font-family:'Noto Sans SC',serif">
                  {{ appState.selectedBook || '（未选择）' }}
                </div>
                <div class="text-caption text-medium-emphasis">
                  <template v-if="appState.onlyFilelist">仅翻译勾选章节：{{ appState.onlyFilelist }}</template>
                  <template v-else-if="appState.selectedToc?.paragraphs">全书 {{ appState.selectedToc.paragraphs }} 段</template>
                  <template v-else>去书库选择一本书</template>
                </div>
              </div>
              <v-btn variant="outlined" prepend-icon="mdi-swap-horizontal" @click="router.push('/')">重选</v-btn>
            </v-card-text>
          </v-card>

          <!-- 模型与接口 -->
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-api</v-icon>模型与接口
              <v-chip size="x-small" variant="tonal" color="primary" class="ml-2">OpenAI 兼容</v-chip>
            </v-card-title>
            <v-card-text>
              <v-text-field
                v-model="form.api_base"
                label="API Base"
                placeholder="https://api.openai.com/v1 或中转地址"
                prepend-inner-icon="mdi-link-variant"
                hint="填写后失焦会自动拉取该接口的模型列表"
                persistent-hint
                class="mb-3"
                @blur="onBaseBlur"
                @keyup.enter="fetchModels()"
              />

              <v-text-field
                v-model="form.api_key"
                :label="'API Key'"
                :type="showKey ? 'text' : 'password'"
                placeholder="sk-…"
                prepend-inner-icon="mdi-key-outline"
                :append-inner-icon="showKey ? 'mdi-eye-off' : 'mdi-eye'"
                hint="显示 **** 表示沿用已保存的密钥；留空则清除"
                persistent-hint
                class="mb-3"
                @click:append-inner="showKey = !showKey"
              />

              <v-row>
                <v-col cols="12" sm="7">
                  <v-combobox
                    v-model="form.model_name"
                    :items="modelList"
                    :loading="modelsLoading"
                    label="模型名称（可从列表选择，也可手动输入）"
                    prepend-inner-icon="mdi-robot-outline"
                    clearable
                  >
                    <template #append-inner>
                      <v-tooltip text="重新拉取模型列表" location="top">
                        <template #activator="{ props }">
                          <v-btn v-bind="props" icon size="small" variant="text"
                                 :loading="modelsLoading" @click.stop="fetchModels()">
                            <v-icon>mdi-refresh</v-icon>
                          </v-btn>
                        </template>
                      </v-tooltip>
                    </template>
                    <template #no-data>
                      <v-list-item>
                        <v-list-item-title class="text-caption text-medium-emphasis">
                          暂无列表 —— 直接输入模型名即可
                        </v-list-item-title>
                      </v-list-item>
                    </template>
                  </v-combobox>
                </v-col>
                <v-col cols="12" sm="5">
                  <v-select
                    v-model="form.language"
                    :items="langItems"
                    item-title="label" item-value="code"
                    label="目标语言"
                    prepend-inner-icon="mdi-earth"
                  />
                </v-col>
              </v-row>
            </v-card-text>

            <v-expansion-panels variant="accordion" flat>
              <v-expansion-panel title="高级选项">
                <v-expansion-panel-text>
                  <v-row>
                    <v-col cols="12" sm="4">
                      <div class="text-caption text-medium-emphasis mb-1">
                        Temperature：<b>{{ form.temperature }}</b>
                      </div>
                      <v-slider v-model="form.temperature" :min="0" :max="2" :step="0.1"
                                thumb-label color="primary" />
                    </v-col>
                    <v-col cols="12" sm="4">
                      <v-text-field v-model="form.translate_tags" label="翻译标签"
                                    placeholder="p 或 p,blockquote" density="compact" />
                    </v-col>
                    <v-col cols="12" sm="4">
                      <v-text-field v-model="form.proxy" label="代理（可选）"
                                    placeholder="http://127.0.0.1:7890" density="compact" />
                    </v-col>
                  </v-row>
                  <div class="d-flex flex-wrap ga-6 mb-2">
                    <v-switch v-model="form.single_translate" label="仅译文（不保留双语）" hide-details />
                    <v-switch v-model="form.use_context" label="上下文记忆" hide-details />
                    <v-switch v-model="form.test" label="测试模式" hide-details />
                    <v-text-field v-if="form.test" v-model.number="form.test_num" type="number"
                                  label="前 N 段" style="max-width:110px" density="compact" hide-details />
                  </div>
                  <v-text-field v-model="form.translation_style" class="mt-2"
                                label="译文样式（CSS，如 color:#808080;font-style:italic）" density="compact" />
                  <v-textarea v-model="form.prompt" rows="3" class="mt-2"
                              label='自定义 Prompt（须含 {text} 与 {language}）'
                              placeholder='{"system": "你是专业译者", "user": "将 `{text}` 翻译成{language}"}'
                              style="font-family:'Roboto Mono',monospace;font-size:13px" />
                </v-expansion-panel-text>
              </v-expansion-panel>
            </v-expansion-panels>
          </v-card>
        </v-col>

        <!-- 右：启动控制 -->
        <v-col cols="12" lg="5">
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-rocket-launch-outline</v-icon>启动控制
            </v-card-title>
            <v-card-text>
              <v-select
                v-model="resume"
                :items="[
                  { title: '自动（有进度则续译）', value: null },
                  { title: '强制续译 --resume', value: true },
                  { title: '从头开始（忽略已有进度）', value: false },
                ]"
                label="断点续译"
                class="mb-3"
              />
              <v-switch v-model="saveAsDefault" hide-details class="mb-4">
                <template #label>
                  <span>同时保存为默认配置 <code class="text-caption">config.json</code></span>
                </template>
              </v-switch>

              <v-table density="compact" class="bg-transparent mb-4">
                <tbody>
                  <tr><td class="text-medium-emphasis" style="width:80px">模型</td><td style="font-family:'Roboto Mono',monospace">{{ form.model_name || '（默认）' }}</td></tr>
                  <tr><td class="text-medium-emphasis">语言</td><td>{{ form.language }}</td></tr>
                  <tr><td class="text-medium-emphasis">接口</td><td style="font-family:'Roboto Mono',monospace;font-size:12px;word-break:break-all">{{ form.api_base || 'OpenAI 官方' }}</td></tr>
                  <tr><td class="text-medium-emphasis">输出</td><td style="font-family:'Roboto Mono',monospace">{{ (appState.selectedBook || 'book').replace(/\.[^.]+$/, '') }}_bilingual.*</td></tr>
                </tbody>
              </v-table>

              <v-btn color="primary" size="large" block prepend-icon="mdi-lightning-bolt"
                     :loading="busy" :disabled="!appState.selectedBook" @click="start">
                开始翻译
              </v-btn>
              <div v-if="!appState.selectedBook" class="text-caption text-medium-emphasis text-center mt-2">
                尚未选书 —— <router-link to="/" style="color:rgb(var(--v-theme-primary))">去书库选择 →</router-link>
              </div>
            </v-card-text>
          </v-card>

          <v-card>
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-information-outline</v-icon>运行机制
            </v-card-title>
            <v-card-text class="text-body-2 text-medium-emphasis">
              <div class="d-flex ga-3 mb-3">
                <v-chip size="small" color="success" variant="tonal">断点</v-chip>
                <span>每 20 段自动保存进度；停止 / 崩溃 / 定时暂停后可续译</span>
              </div>
              <div class="d-flex ga-3 mb-3">
                <v-chip size="small" color="warning" variant="tonal">定时</v-chip>
                <span>在「定时计划」设置运行窗口（如深夜 23:00–07:00），到点自动开工收工</span>
              </div>
              <div class="d-flex ga-3">
                <v-chip size="small" color="info" variant="tonal">安全</v-chip>
                <span>API Key 经临时配置文件传给子进程，不出现在命令行参数中</span>
              </div>
            </v-card-text>
          </v-card>
        </v-col>
      </v-row>
    </template>

    <!-- ============ 运行 / 结束：控制台 ============ -->
    <template v-else>
      <v-row>
        <v-col cols="12" lg="4">
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
              <v-icon :color="st.state === 'running' ? 'success' : st.state === 'stopping' ? 'warning' : st.state === 'failed' ? 'error' : 'info'"
                      :class="{ 'pulse-dot': st.state === 'running' }">mdi-circle</v-icon>
              <span class="ml-2">
                {{ { running: '翻译进行中', stopping: '正在停止…', completed: '翻译完成', failed: '任务异常退出' }[st.state] }}
              </span>
              <v-spacer />
              <v-btn v-if="st.state === 'running'" color="error" size="small" prepend-icon="mdi-stop"
                     @click="stopConfirm = true">停止</v-btn>
            </v-card-title>
            <v-card-text class="text-center">
              <div class="big-pct" :style="{ color: st.state === 'failed' ? 'rgb(var(--v-theme-error))' : 'rgb(var(--v-theme-success))' }">
                {{ dispPct.toFixed(1) }}<span class="unit">%</span>
              </div>
              <v-progress-linear
                :model-value="dispPct" height="14" rounded class="my-4"
                :color="st.state === 'failed' ? 'error' : 'success'"
                :striped="st.state === 'running'" :indeterminate="st.state === 'stopping'"
              />
              <div class="d-flex justify-space-between text-caption text-medium-emphasis">
                <span style="font-family:'Roboto Mono',monospace">{{ st.done }} / {{ st.total ?? '—' }} 段</span>
                <span>{{ st.resume_used ? '断点续译' : '全新翻译' }}</span>
              </div>

              <v-divider class="my-4" />
              <v-row no-gutters>
                <v-col cols="4">
                  <div class="text-h6 font-weight-bold">{{ speed != null ? speed.toFixed(1) : '—' }}</div>
                  <div class="text-caption text-medium-emphasis">段 / 分钟</div>
                </v-col>
                <v-col cols="4">
                  <div class="text-h6 font-weight-bold" style="font-family:'Roboto Mono',monospace">{{ st.eta || '—' }}</div>
                  <div class="text-caption text-medium-emphasis">预计剩余</div>
                </v-col>
                <v-col cols="4">
                  <div class="text-h6 font-weight-bold" style="font-family:'Roboto Mono',monospace">{{ elapsed }}</div>
                  <div class="text-caption text-medium-emphasis">已用时</div>
                </v-col>
              </v-row>

              <svg v-if="spark && st.state === 'running'" class="spark mt-4" width="100%" viewBox="0 0 220 44"
                   preserveAspectRatio="none" style="height:44px">
                <path class="area" :d="spark.area" />
                <path class="line" :d="spark.line" />
              </svg>
            </v-card-text>
          </v-card>

          <v-alert v-if="st.state === 'completed'" type="success" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">译本已生成</div>
            <div class="text-caption mb-2">{{ outputName }} · 用时 {{ elapsed }}</div>
            <v-btn :href="api.downloadUrl(outputName)" color="success" size="small"
                   prepend-icon="mdi-download">下载译本</v-btn>
          </v-alert>
          <v-alert v-else-if="st.state === 'failed'" type="error" variant="tonal" class="mb-4">
            <div class="text-subtitle-2 font-weight-bold">任务退出（code {{ st.exit_code }}）</div>
            <div class="text-caption">进度已保存，可调整配置后续译</div>
          </v-alert>
          <v-card v-else-if="st.state === 'idle' && st.done" class="mb-4">
            <v-card-text class="d-flex align-center justify-space-between">
              <span class="text-body-2">
                存在断点进度：<b style="color:rgb(var(--v-theme-warning))">{{ st.done }}</b> 段
              </span>
              <v-btn color="primary" size="small" prepend-icon="mdi-play" @click="router.go(0)">继续 / 新任务</v-btn>
            </v-card-text>
          </v-card>

          <v-card>
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-card-text-outline</v-icon>任务信息
            </v-card-title>
            <v-card-text>
              <v-table density="compact" class="bg-transparent">
                <tbody>
                  <tr><td class="text-medium-emphasis" style="width:64px">书籍</td><td style="word-break:break-all">{{ st.book || '—' }}</td></tr>
                  <tr><td class="text-medium-emphasis">进程</td><td style="font-family:'Roboto Mono',monospace">PID {{ st.pid ?? '—' }}</td></tr>
                  <tr><td class="text-medium-emphasis">来源</td><td>{{ st.started_by_scheduler ? '定时计划自动启动' : '手动启动' }}</td></tr>
                </tbody>
              </v-table>
            </v-card-text>
          </v-card>
        </v-col>

        <!-- 日志终端 -->
        <v-col cols="12" lg="8">
          <v-card style="height: calc(100vh - 150px); display:flex; flex-direction:column">
            <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
              <v-icon start color="primary">mdi-console</v-icon>实时日志
              <v-spacer />
              <v-switch v-model="autoScroll" label="自动滚动" hide-details density="compact" class="mr-3" />
              <v-btn variant="text" size="small" @click="task.logs = []">清空</v-btn>
            </v-card-title>
            <div ref="logBox" class="log-terminal">
              <div v-for="(l, i) in task.logs" :key="i" class="tl" :class="l.cls">{{ l.text }}</div>
              <span v-if="st.state === 'running'" class="cursor"></span>
              <div v-if="!task.logs.length" style="color:#6e7681;padding:8px 0">等待输出…</div>
            </div>
          </v-card>
        </v-col>
      </v-row>
    </template>

  </div>
</template>

<style scoped>
.pulse-dot { animation: pdot 1.4s ease-in-out infinite; }
@keyframes pdot { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
</style>
