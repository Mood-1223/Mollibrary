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
const profileItems = [
  { title: '通用模式', value: 'standard', subtitle: '沿用当前模型和自定义 Prompt' },
  { title: 'Hy-MT2 快速翻译', value: 'hymt_fast', subtitle: '专用提示、结构检查、异常段落自动修复' },
  { title: 'Hy-MT2 文学翻译', value: 'hymt_literary', subtitle: '在快速模式上选择性校订长段与异常段' },
]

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
  translation_profile: 'standard',
  max_segment_chars: 320,
  order: 'original_first',   // original_first / translation_first / single
  glossary: false,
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
  form.translation_profile = cfg.value.translation_profile || 'standard'
  form.max_segment_chars = cfg.value.max_segment_chars ?? 320
  // 读回已存配置时反向推断段落顺序与术语库开关
  form.order = cfg.value.single_translate ? 'single'
    : cfg.value.translation_first ? 'translation_first' : 'original_first'
  form.glossary = !!cfg.value.glossary
  if (form.api_base) fetchModels(true)
  if (appState.selectedBook) {
    try {
      const rows = await api.books()
      termsCount.value = rows.find((b) => b.name === appState.selectedBook)?.terms_count || 0
    } catch { /* 术语条数取不到不影响表单 */ }
  }
}

function buildPayload() {
  return {
    book: appState.selectedBook,
    model_name: form.model_name,
    api_key: form.api_key,
    api_base: form.api_base,
    language: form.language,
    temperature: form.temperature,
    translation_profile: form.translation_profile,
    max_segment_chars: form.max_segment_chars,
    single_translate: form.order === 'single',
    translation_first: form.order === 'translation_first',
    glossary: form.glossary,
    glossary_refresh: false,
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
        translation_profile: form.translation_profile,
        max_segment_chars: form.max_segment_chars,
        single_translate: form.order === 'single',
        translation_first: form.order === 'translation_first',
        glossary: form.glossary,
        use_context: form.use_context,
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

// ---- 术语库 ----
const termsCount = ref(0)
const termsDialog = ref(false)
const termsLoading = ref(false)
const termsSaving = ref(false)
const termsDelConfirm = ref(false)
const termsRows = ref([])
const termsMeta = ref({ exists: false, count: 0, updated_at: null })

async function openTermsDialog() {
  if (!appState.selectedBook) return
  termsDialog.value = true
  termsLoading.value = true
  try {
    const r = await api.bookTerms(appState.selectedBook)
    termsMeta.value = { exists: r.exists, count: r.count, updated_at: r.updated_at }
    termsRows.value = (r.terms || []).map((t) => ({ src: t.src, dst: t.dst, note: t.note || '' }))
  } catch (e) {
    notify(`术语库加载失败：${e.message}`, 'error')
  } finally {
    termsLoading.value = false
  }
}

function addTermRow() {
  termsRows.value.push({ src: '', dst: '', note: '' })
}

async function saveTermsAll() {
  // 三栏全空的行视为占位，直接丢弃；其余交后端校验
  const rows = termsRows.value
    .filter((t) => t.src.trim() || t.dst.trim())
    .map((t) => ({ src: t.src.trim(), dst: t.dst.trim(), note: t.note?.trim() || undefined }))
  termsSaving.value = true
  try {
    const r = await api.saveTerms(appState.selectedBook, rows)
    termsRows.value = rows.map((t) => ({ src: t.src, dst: t.dst, note: t.note || '' }))
    termsCount.value = r.count
    termsMeta.value = { ...termsMeta.value, exists: true, count: r.count }
    notify(`术语库已保存：${r.count} 条`)
  } catch (e) {
    notify(`术语库保存失败：${e.message}`, 'error')
  } finally {
    termsSaving.value = false
  }
}

async function deleteTermsFile() {
  termsDelConfirm.value = false
  try {
    await api.deleteTerms(appState.selectedBook)
    termsRows.value = []
    termsCount.value = 0
    termsMeta.value = { exists: false, count: 0, updated_at: null }
    notify('术语库已删除')
  } catch (e) {
    notify(`术语库删除失败：${e.message}`, 'error')
  }
}

const orderLabel = { original_first: '原文在前', translation_first: '译文在前', single: '仅译文' }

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

    <!-- 术语库编辑 -->
    <v-dialog v-model="termsDialog" max-width="760">
      <v-card>
        <v-card-title class="text-h6 d-flex align-center ga-2">
          <v-icon color="primary">mdi-format-list-text</v-icon>
          <span>术语库</span>
          <span class="text-body-2 text-medium-emphasis font-weight-regular" style="word-break:break-all">
            {{ appState.selectedBook }}
          </span>
          <v-spacer />
          <v-chip v-if="termsMeta.exists" size="small" color="info" variant="tonal">{{ termsMeta.count }} 条</v-chip>
        </v-card-title>
        <v-card-subtitle v-if="termsMeta.updated_at" class="pt-1">最近更新：{{ termsMeta.updated_at }}</v-card-subtitle>
        <v-card-text style="max-height:54vh;overflow-y:auto">
          <div v-if="termsLoading" class="text-center text-medium-emphasis pa-8">
            <v-progress-circular indeterminate color="primary" size="30" class="mb-2" />
            <div class="text-caption">正在读取术语库…</div>
          </div>
          <template v-else>
            <div v-if="!termsRows.length" class="text-center text-medium-emphasis pa-6">
              <v-icon size="36" style="opacity:.5">mdi-book-cog-outline</v-icon>
              <div class="mt-2">暂无术语 —— 点下方「添加术语」手工录入，</div>
              <div>或在高级选项开启「术语库（AI 预扫描）」由 AI 自动生成</div>
            </div>
            <v-row v-for="(t, i) in termsRows" :key="i" dense align="center">
              <v-col cols="4">
                <v-text-field v-model="t.src" label="原文" density="comfortable" hide-details
                              placeholder="Alice" />
              </v-col>
              <v-col cols="4">
                <v-text-field v-model="t.dst" label="译文" density="comfortable" hide-details
                              placeholder="爱丽丝" />
              </v-col>
              <v-col cols="3">
                <v-text-field v-model="t.note" label="备注（可选）" density="comfortable" hide-details
                              placeholder="人名 / 地名…" />
              </v-col>
              <v-col cols="1" class="text-center">
                <v-btn icon size="small" variant="text" color="error"
                       @click="termsRows.splice(i, 1)">
                  <v-icon size="18">mdi-delete-outline</v-icon>
                </v-btn>
              </v-col>
            </v-row>
          </template>
        </v-card-text>
        <v-card-text class="pt-0">
          <div class="text-caption text-medium-emphasis">
            术语库在任务启动时读入；修改对新任务/续译生效。开启术语库任务后日志流会出现 [术语] 前缀行。
          </div>
        </v-card-text>
        <v-card-actions>
          <v-btn variant="text" prepend-icon="mdi-plus" :disabled="termsLoading" @click="addTermRow">添加术语</v-btn>
          <v-spacer />
          <v-btn v-if="termsMeta.exists" color="error" variant="text"
                 :disabled="termsLoading" @click="termsDelConfirm = true">删除术语库</v-btn>
          <v-btn variant="text" @click="termsDialog = false">关闭</v-btn>
          <v-btn color="primary" variant="flat" prepend-icon="mdi-content-save"
                 :loading="termsSaving" :disabled="termsLoading" @click="saveTermsAll">保存</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 删除术语库确认 -->
    <v-dialog v-model="termsDelConfirm" max-width="420">
      <v-card>
        <v-card-title class="text-h6">删除术语库？</v-card-title>
        <v-card-text>将删除该书的术语文件，不可恢复；下次开启术语库任务时会重新预扫描生成。</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="termsDelConfirm = false">取消</v-btn>
          <v-btn color="error" variant="flat" @click="deleteTermsFile">删除</v-btn>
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
              <v-chip v-if="termsCount" size="small" color="info" variant="tonal">术语 {{ termsCount }}</v-chip>
              <v-btn variant="outlined" prepend-icon="mdi-format-list-text"
                     :disabled="!appState.selectedBook" @click="openTermsDialog">术语库</v-btn>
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
              <v-select
                v-model="form.translation_profile"
                :items="profileItems"
                item-title="title" item-value="value"
                label="翻译档位"
                prepend-inner-icon="mdi-translate-variant"
                hint="Hy-MT2 档位使用官方翻译提示，并对异常译文自动做质量修复"
                persistent-hint
                class="mb-4"
              >
                <template #item="{ props, item }">
                  <v-list-item v-bind="props" :subtitle="item.raw.subtitle" />
                </template>
              </v-select>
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
                    <v-col cols="12" sm="4">
                      <v-text-field v-model.number="form.max_segment_chars" type="number"
                                    :min="0" :max="5000" label="智能分段长度"
                                    hint="推荐 320；设为 0 可关闭" persistent-hint density="compact" />
                    </v-col>
                  </v-row>
                  <div class="d-flex flex-wrap align-start ga-6 mb-2">
                    <div>
                      <div class="text-caption text-medium-emphasis mb-1">原文 / 译文顺序</div>
                      <v-btn-toggle v-model="form.order" mandatory divided density="comfortable"
                                    color="primary" variant="outlined">
                        <v-btn value="original_first">原文在前</v-btn>
                        <v-btn value="translation_first">译文在前</v-btn>
                        <v-btn value="single">仅译文</v-btn>
                      </v-btn-toggle>
                    </div>
                    <v-switch v-model="form.glossary" hide-details>
                      <template #label>
                        <span>
                          术语库（AI 预扫描）
                          <span class="text-caption text-medium-emphasis d-block" style="line-height:1.4">
                            翻译前扫描全书提取专有名词，保证译名全书一致
                          </span>
                        </span>
                      </template>
                    </v-switch>
                    <v-switch v-model="form.use_context" label="上下文记忆" hide-details />
                    <v-switch v-model="form.test" label="试译（单独保存）" hide-details />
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
                  <tr><td class="text-medium-emphasis">档位</td><td>{{ profileItems.find((item) => item.value === form.translation_profile)?.title }}</td></tr>
                  <tr><td class="text-medium-emphasis">分段</td><td>{{ form.max_segment_chars ? `约 ${form.max_segment_chars} 字符` : '关闭' }}</td></tr>
                  <tr><td class="text-medium-emphasis">语言</td><td>{{ form.language }}</td></tr>
                  <tr><td class="text-medium-emphasis">顺序</td><td>{{ orderLabel[form.order] }}</td></tr>
                  <tr><td class="text-medium-emphasis">术语库</td><td>{{ form.glossary ? '开启（AI 预扫描）' : '关闭' }}</td></tr>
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
