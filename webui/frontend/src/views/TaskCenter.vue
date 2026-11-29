<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import {
  task, appState, hydrateLogs, fmtDuration, toast,
  copyToClipboard, errorMessage, CAUSE_META, fmtTs,
} from '../store'
import OutputLocationActions from '../components/OutputLocationActions.vue'
import DownloadsPanel from '../components/DownloadsPanel.vue'
import VersionsPanel from '../components/VersionsPanel.vue'
import RunActions from '../components/RunActions.vue'
import RunLogDialog from '../components/RunLogDialog.vue'
import RunsTable from '../components/RunsTable.vue'

const router = useRouter()

const languages = ref([])
const langItems = computed(() => languages.value.map((l) => ({ code: l.code, label: `${l.code} · ${l.name}` })))
const sourceLangItems = computed(() => [
  { code: 'auto', label: 'auto · 自动识别（推荐）' },
  ...langItems.value,
])
const cfg = ref({})
const busy = ref(false)
const err = ref('')
const resume = ref(null)

// 翻译策略（ID 保持 standard / hymt_fast / hymt_literary 不变）：
// 通用策略是常用项；Hy-MT2 专用策略只在本地推理的高级选项里出现。
const strategyItems = {
  standard: { title: '通用策略', subtitle: '按当前模型与 Prompt 原样翻译' },
  hymt_fast: { title: 'Hy-MT2 快速翻译', subtitle: 'Hy-MT2 官方翻译提示 + 异常段落自动修复', advanced: true },
  hymt_literary: { title: 'Hy-MT2 文学翻译', subtitle: '在快速模式上选择性校订长段与异常段', advanced: true },
}
const commonStrategyItems = computed(() => {
  const items = [{ title: strategyItems.standard.title, value: 'standard', subtitle: strategyItems.standard.subtitle }]
  const cur = form.translation_profile
  if (cur !== 'standard' && strategyItems[cur]) {
    items.push({ title: `${strategyItems[cur].title}（高级）`, value: cur, subtitle: strategyItems[cur].subtitle })
  }
  return items
})
const advancedStrategyItems = computed(() => {
  const items = [{ title: '不使用（跟随通用策略）', value: 'standard' }]
  if (form.model_source === 'local') {
    items.push(
      { title: strategyItems.hymt_fast.title, value: 'hymt_fast', subtitle: strategyItems.hymt_fast.subtitle },
      { title: strategyItems.hymt_literary.title, value: 'hymt_literary', subtitle: strategyItems.hymt_literary.subtitle },
    )
  }
  return items
})
const strategyTitle = (v) => strategyItems[v]?.title || v

// 智能分段（常用项）：仅 EPUB 生效——超长段落按该长度切段翻译后合回原位；
// TXT 按整行、SRT 按整条字幕翻译，不受此值影响。0 = 关闭。原始取值语义不变。
const SEG_PRESETS = [160, 320, 640]
const segPreset = computed({
  get() {
    const v = Number(form.max_segment_chars) || 0
    if (SEG_PRESETS.includes(v)) return v
    return v > 0 ? 'custom' : 'off'
  },
  set(v) {
    if (v === 'off') { form.max_segment_chars = 0; return }
    if (v === 'custom') {
      const cur = Number(form.max_segment_chars) || 0
      form.max_segment_chars = cur > 0 && !SEG_PRESETS.includes(cur) ? cur : 480
      return
    }
    form.max_segment_chars = Number(v)
  },
})

// 模型接口信息的编辑入口统一在「模型设置」页，本页仅展示只读摘要
const snack = reactive({ show: false, text: '', color: 'success' })

const form = reactive({
  model_source: 'cloud',     // cloud / local：云端与本地配置在「模型设置」独立保存
  model_name: '',
  api_key: '',
  api_base: '',
  language: 'zh-hans',
  source_language: 'auto',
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

// 按来源展示的模型/接口摘要（编辑入口统一在「模型设置」页）
const sourceLabel = computed(() => (form.model_source === 'local' ? '本地推理' : '云端推理'))
const shownModelName = computed(() =>
  form.model_source === 'local'
    ? (cfg.value.local?.model_name || 'hymt2-local')
    : (form.model_name || '（默认）'))
const shownApiBase = computed(() =>
  form.model_source === 'local'
    ? (cfg.value.local?.api_base || '（本地模型未配置）')
    : (form.api_base || 'OpenAI 官方'))
// 接口协议（云端）：GET /api/config 返回自动推导值；本地推理恒为 OpenAI 兼容
const apiStyleChip = computed(() => {
  if (form.model_source === 'local') return { label: 'OpenAI 兼容（本地）', color: 'success' }
  const s = cfg.value.cloud?.api_style
  return s === 'anthropic'
    ? { label: 'Anthropic 兼容', color: 'warning' }
    : { label: 'OpenAI 兼容', color: 'primary' }
})

function setModelSource(s) {
  if (form.model_source === s) return
  form.model_source = s
  if (s === 'cloud' && form.translation_profile !== 'standard') {
    form.translation_profile = 'standard'
    toast('Hy-MT2 专用策略仅适用于本地推理，已切回通用策略', 'warning')
  }
}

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

function notify(text, color = 'success') {
  snack.text = text; snack.color = color; snack.show = true
}

// ---- 当前运行记录（completed / failed 屏的重放与下载都靠它） ----
const currentRun = ref(null)

async function loadCurrentRun() {
  if (!['completed', 'failed'].includes(st.value.state)) return
  try {
    const r = await api.taskRuns(20)
    const runs = r.runs || []
    currentRun.value =
      (st.value.run_id && runs.find((x) => x.run_id === st.value.run_id)) ||
      runs.find((x) => x.status === st.value.state && (!st.value.book || x.book_name === st.value.book)) ||
      null
  } catch {
    currentRun.value = null   // 运行记录接口不可用时，重试按钮按「缺少快照」降级
  }
}

watch(() => st.value.state, (s, prev) => {
  if (['completed', 'failed'].includes(s) && s !== prev) loadCurrentRun()
})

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
  form.model_source = cfg.value.model_source === 'local' ? 'local' : 'cloud'
  form.model_name = cfg.value.cloud?.model_name || ''
  form.api_base = cfg.value.cloud?.api_base || ''
  form.api_key = cfg.value.cloud?.api_key || ''
  form.language = cfg.value.language || 'zh-hans'
  form.source_language = cfg.value.source_language || 'auto'
  if (cfg.value.temperature != null) form.temperature = cfg.value.temperature
  form.translation_profile = cfg.value.translation_profile || 'standard'
  form.max_segment_chars = cfg.value.max_segment_chars ?? 320
  // 读回已存配置时反向推断段落顺序与术语库开关
  form.order = cfg.value.single_translate ? 'single'
    : cfg.value.translation_first ? 'translation_first' : 'original_first'
  form.glossary = !!cfg.value.glossary
  // 最近一次启动（含书架快速开始）的参数优先：表单与正在运行的任务保持一致
  const p = appState.lastPayload
  if (p) {
    form.model_source = p.model_source === 'local' ? 'local' : form.model_source
    if (p.language) form.language = p.language
    if (p.source_language) form.source_language = p.source_language
    if (p.temperature != null) form.temperature = p.temperature
    if (p.translation_profile) form.translation_profile = p.translation_profile
    if (p.max_segment_chars != null) form.max_segment_chars = p.max_segment_chars
    if (p.glossary != null) form.glossary = !!p.glossary
    if (p.use_context != null) form.use_context = !!p.use_context
    if (p.prompt) form.prompt = p.prompt
  }
  if (appState.selectedBook) {
    try {
      const rows = await api.books()
      termsCount.value = rows.find((b) => b.name === appState.selectedBook)?.terms_count || 0
    } catch { /* 术语条数取不到不影响表单 */ }
  }
  loadCurrentRun()
}

function buildPayload() {
  const local = form.model_source === 'local'
  return {
    book: appState.selectedBook,
    model_source: form.model_source,
    // 本地推理：接口/模型/密钥由服务端按实时本地状态解析，不透传云端字段
    model_name: local ? '' : form.model_name,
    api_key: local ? '' : form.api_key,
    api_base: local ? '' : form.api_base,
    language: form.language,
    source_language: form.source_language,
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

// ---- 失败 / 完成屏共用 ----
const logDialog = ref(false)

async function copyLogPath() {
  try {
    await copyToClipboard(st.value.log_path || '')
    notify('日志路径已复制')
  } catch (e) {
    notify(`复制失败：${errorMessage(e)}`, 'error')
  }
}

const causeMeta = computed(() => (st.value.cause && CAUSE_META[st.value.cause]) || null)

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
  const ext = (st.value.book.match(/\.([^.]+)$/) || [, 'epub'])[1].toLowerCase()
  return st.value.book.replace(/\.[^.]+$/, '') + '_bilingual.' + ext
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

    <!-- 运行日志对话框（完成 / 失败屏用） -->
    <RunLogDialog v-model="logDialog" :run-id="st.run_id || ''"
                  :log-path="st.log_path || ''" :book-name="st.book || ''" />

    <!-- 编辑部落页眉 -->
    <header class="page-head">
      <div style="min-width:0">
        <div class="eyebrow">工作台 · 翻译</div>
        <h1 class="page-title">翻译任务</h1>
        <p class="page-lede">
          <template v-if="running">正在翻译《{{ st.book }}》—— 实时进度与日志见下方。</template>
          <template v-else-if="st.state === 'completed'">译本已生成 —— 下载成品、续译其它章节，或再译一本。</template>
          <template v-else-if="st.state === 'failed'">任务异常退出 —— 查看日志定位问题，进度已保存可续译。</template>
          <template v-else>选好模型与语言，开始一段实时可视的翻译。</template>
        </p>
      </div>
    </header>

    <v-alert v-if="err" type="error" variant="tonal" class="mb-4" closable @click:close="err = ''">
      <b>启动失败：</b>{{ err }}
    </v-alert>

    <!-- ============ 运行中：控制台 ============ -->
    <template v-if="running">
      <v-row>
        <v-col cols="12" lg="4">
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
              <v-icon :color="st.state === 'running' ? 'success' : 'warning'"
                      :class="{ 'pulse-dot': st.state === 'running' }">mdi-circle</v-icon>
              <span class="ml-2">{{ { running: '翻译进行中', stopping: '正在停止…' }[st.state] }}</span>
              <v-spacer />
              <v-btn v-if="st.state === 'running'" color="error" size="small" prepend-icon="mdi-stop"
                     @click="stopConfirm = true">停止</v-btn>
            </v-card-title>
            <v-card-text class="text-center">
              <div class="big-pct" style="color:rgb(var(--v-theme-success))">
                {{ dispPct.toFixed(1) }}<span class="unit">%</span>
              </div>
              <v-progress-linear
                :model-value="dispPct" height="14" rounded class="my-4" color="success"
                :striped="st.state === 'running'" :indeterminate="st.state === 'stopping'"
              />
              <div class="d-flex justify-space-between text-caption text-medium-emphasis">
                <span class="mono">{{ st.done }} / {{ st.total ?? '—' }} 段</span>
                <span>{{ st.resume_used ? '断点续译' : '全新翻译' }}</span>
              </div>

              <v-divider class="my-4" />
              <v-row no-gutters>
                <v-col cols="4">
                  <div class="text-h6 font-weight-bold">{{ speed != null ? speed.toFixed(1) : '—' }}</div>
                  <div class="text-caption text-medium-emphasis">段 / 分钟</div>
                </v-col>
                <v-col cols="4">
                  <div class="text-h6 font-weight-bold mono">{{ st.eta || '—' }}</div>
                  <div class="text-caption text-medium-emphasis">预计剩余</div>
                </v-col>
                <v-col cols="4">
                  <div class="text-h6 font-weight-bold mono">{{ elapsed }}</div>
                  <div class="text-caption text-medium-emphasis">已用时</div>
                </v-col>
              </v-row>

              <svg v-if="spark" class="spark mt-4" width="100%" viewBox="0 0 220 44"
                   preserveAspectRatio="none" style="height:44px">
                <path class="area" :d="spark.area" />
                <path class="line" :d="spark.line" />
              </svg>
            </v-card-text>
          </v-card>

          <v-card>
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-information-outline</v-icon>任务信息
            </v-card-title>
            <v-card-text>
              <v-table density="compact" class="bg-transparent">
                <tbody>
                  <tr><td class="text-medium-emphasis" style="width:64px">书籍</td><td style="word-break:break-all">{{ st.book || '—' }}</td></tr>
                  <tr><td class="text-medium-emphasis">语言</td><td>{{ form.source_language === 'auto' ? '自动识别' : form.source_language }} → {{ form.language }}</td></tr>
                  <tr v-if="st.run_id"><td class="text-medium-emphasis">运行 ID</td><td class="mono" style="word-break:break-all">{{ st.run_id }}</td></tr>
                  <tr v-if="st.pid"><td class="text-medium-emphasis">进程</td><td class="mono">PID {{ st.pid }}</td></tr>
                  <tr><td class="text-medium-emphasis">来源</td><td>{{ st.started_by_scheduler ? '定时计划自动启动' : '手动启动' }}</td></tr>
                </tbody>
              </v-table>
            </v-card-text>
          </v-card>
        </v-col>

        <!-- 日志终端 -->
        <v-col cols="12" lg="8">
          <v-card style="height: clamp(340px, calc(100vh - 250px), 900px); display:flex; flex-direction:column">
            <v-card-title class="d-flex align-center">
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

    <!-- ============ 完成：成果屏 ============ -->
    <template v-else-if="st.state === 'completed'">
      <v-row>
        <v-col cols="12" lg="5">
          <v-alert type="success" variant="tonal" class="mb-4">
            <div class="text-subtitle-1 font-weight-bold d-flex align-center ga-2">
              <v-icon>mdi-check-circle-outline</v-icon>译本已生成
              <v-chip v-if="st.resume_used" size="x-small" color="success" variant="tonal">断点续译</v-chip>
            </div>
            <div class="text-caption mt-2 mono" style="word-break:break-all">{{ outputName }}</div>
            <div class="text-caption text-medium-emphasis mt-1">
              用时 {{ elapsed }}<span v-if="st.run_id"> · <span class="mono">{{ st.run_id }}</span></span>
              <span v-if="st.started_by_scheduler"> · 定时计划启动</span>
            </div>
          </v-alert>

          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
              <v-icon start color="primary">mdi-download-box-outline</v-icon>成品下载
              <v-spacer />
              <OutputLocationActions kind="translation" :name="outputName" />
            </v-card-title>
            <v-card-text>
              <DownloadsPanel :book="st.book || ''" :run-outputs="currentRun?.outputs || null" />
            </v-card-text>
          </v-card>

          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-bookshelf</v-icon>接下来
            </v-card-title>
            <v-card-text>
              <RunActions :run="currentRun" show-new size="default" />
              <div class="text-caption text-medium-emphasis mt-3">
                「重试(续译)」只在该书还有断点进度时可用；「从头重译」会先快照现有译文再开始。
              </div>
            </v-card-text>
          </v-card>

          <v-card>
            <v-card-text>
              <VersionsPanel :book="st.book || ''" />
            </v-card-text>
          </v-card>
        </v-col>

        <v-col cols="12" lg="7">
          <v-card style="height: clamp(380px, 62vh, 640px); display:flex; flex-direction:column">
            <v-card-title class="d-flex align-center">
              <v-icon start color="primary">mdi-console</v-icon>运行日志
              <v-spacer />
              <v-btn v-if="st.run_id" size="small" variant="text" prepend-icon="mdi-card-text-outline"
                     @click="logDialog = true">查看完整日志</v-btn>
            </v-card-title>
            <div class="log-terminal">
              <div v-for="(l, i) in task.logs.slice(-400)" :key="i" class="tl" :class="l.cls">{{ l.text }}</div>
              <div v-if="!task.logs.length" style="color:#6e7681;padding:8px 0">暂无日志</div>
            </div>
          </v-card>
        </v-col>
      </v-row>
    </template>

    <!-- ============ 失败：诊断屏 ============ -->
    <template v-else-if="st.state === 'failed'">
      <v-alert type="error" variant="tonal" class="mb-4">
        <div class="text-subtitle-1 font-weight-bold d-flex align-center ga-2 flex-wrap">
          <v-icon>mdi-alert-circle-outline</v-icon>
          任务异常退出<span v-if="st.exit_code != null" class="mono text-body-2">（exit {{ st.exit_code }}）</span>
          <v-chip v-if="causeMeta" size="small" :color="causeMeta.color" variant="flat"
                  :prepend-icon="causeMeta.icon">{{ causeMeta.label }}</v-chip>
          <v-chip v-if="st.started_by_scheduler" size="x-small" color="info" variant="tonal">定时计划启动</v-chip>
        </div>
        <div class="text-body-2 mt-2" style="word-break:break-all">
          {{ st.error_summary || '进程异常退出，进度已保存到断点。' }}
        </div>
        <div v-if="causeMeta" class="text-caption text-medium-emphasis mt-1">{{ causeMeta.hint }}</div>
        <div v-if="st.log_path" class="d-flex align-center ga-2 mt-2 flex-wrap">
          <span class="text-caption text-medium-emphasis">日志文件</span>
          <code class="mono" style="font-size:11px;word-break:break-all">{{ st.log_path }}</code>
          <v-btn size="x-small" variant="text" prepend-icon="mdi-content-copy" @click="copyLogPath">复制路径</v-btn>
        </div>
        <div class="d-flex flex-wrap ga-2 mt-3">
          <v-btn v-if="st.run_id" size="small" color="error" variant="flat"
                 prepend-icon="mdi-card-text-outline" @click="logDialog = true">查看日志</v-btn>
          <v-btn v-if="st.run_id" size="small" variant="outlined"
                 prepend-icon="mdi-download" :href="api.taskRunLogUrl(st.run_id, true)">下载完整日志</v-btn>
        </div>
      </v-alert>

      <v-row>
        <v-col cols="12" lg="5">
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-bookshelf</v-icon>接下来
            </v-card-title>
            <v-card-text>
              <v-alert type="info" variant="tonal" density="compact" class="mb-3">
                <div class="text-body-2">
                  进度已保存（<b class="mono">{{ st.done ?? 0 }}</b> 段）——
                  排查问题后可直接「重试(续译)」从断点继续。
                </div>
              </v-alert>
              <RunActions :run="currentRun" show-new size="default" />
              <div class="text-caption text-medium-emphasis mt-3">
                「重试(续译)」需要该书存在断点进度（.bin）；若问题出在密钥 / 网络，
                先到<a href="#/settings" style="color:rgb(var(--v-theme-primary))">「模型设置」</a>修正再重试。
              </div>
            </v-card-text>
          </v-card>

          <v-card v-if="currentRun">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-information-outline</v-icon>运行信息
            </v-card-title>
            <v-card-text>
              <v-table density="compact" class="bg-transparent">
                <tbody>
                  <tr><td class="text-medium-emphasis" style="width:80px">书籍</td><td style="word-break:break-all">{{ currentRun.book_name || '—' }}</td></tr>
                  <tr><td class="text-medium-emphasis">运行 ID</td><td class="mono" style="word-break:break-all">{{ currentRun.run_id }}</td></tr>
                  <tr v-if="currentRun.model_name"><td class="text-medium-emphasis">模型</td><td class="mono" style="word-break:break-all">{{ currentRun.model_name }}</td></tr>
                  <tr><td class="text-medium-emphasis">开始时间</td><td class="mono">{{ fmtTs(currentRun.started_at) }}</td></tr>
                </tbody>
              </v-table>
            </v-card-text>
          </v-card>
        </v-col>

        <v-col cols="12" lg="7">
          <v-card style="height: clamp(380px, 62vh, 640px); display:flex; flex-direction:column">
            <v-card-title class="d-flex align-center">
              <v-icon start color="primary">mdi-console</v-icon>实时日志
              <v-spacer />
              <v-btn v-if="st.run_id" size="small" variant="text" prepend-icon="mdi-card-text-outline"
                     @click="logDialog = true">查看完整日志</v-btn>
            </v-card-title>
            <div ref="logBox" class="log-terminal">
              <div v-for="(l, i) in task.logs.slice(-400)" :key="i" class="tl" :class="l.cls">{{ l.text }}</div>
              <div v-if="!task.logs.length" style="color:#6e7681;padding:8px 0">暂无日志</div>
            </div>
          </v-card>
        </v-col>
      </v-row>
    </template>

    <!-- ============ 空闲：配置表单 ============ -->
    <template v-else>
      <v-row>
        <v-col cols="12" lg="7">
          <!-- 书籍 -->
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-book-open-variant</v-icon>待翻译书籍
            </v-card-title>
            <v-card-text class="d-flex align-center flex-wrap ga-3">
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

          <!-- 模型与接口：只读摘要，编辑入口统一在「模型设置」页 -->
          <v-card class="mb-4">
            <v-card-title class="text-subtitle-1 font-weight-bold">
              <v-icon start color="primary">mdi-api</v-icon>模型与接口
            </v-card-title>
            <v-card-text>
              <div class="text-caption text-medium-emphasis mb-1">推理来源</div>
              <v-btn-toggle :model-value="form.model_source" mandatory divided density="comfortable"
                            color="primary" variant="outlined" class="mb-3"
                            @update:model-value="setModelSource">
                <v-btn value="cloud" prepend-icon="mdi-cloud-outline">云端推理</v-btn>
                <v-btn value="local" prepend-icon="mdi-chip">本地推理</v-btn>
              </v-btn-toggle>

              <v-table density="compact" class="bg-transparent mb-2 model-summary">
                <tbody>
                  <tr>
                    <td class="text-medium-emphasis" style="width:84px">来源</td>
                    <td>{{ sourceLabel }}</td>
                  </tr>
                  <tr>
                    <td class="text-medium-emphasis">模型</td>
                    <td class="mono" style="word-break:break-all">{{ shownModelName }}</td>
                  </tr>
                  <tr>
                    <td class="text-medium-emphasis">接口</td>
                    <td class="mono" style="font-size:12px;word-break:break-all">
                      {{ shownApiBase }}
                      <v-chip size="x-small" :color="apiStyleChip.color" variant="tonal" class="ml-1">
                        {{ apiStyleChip.label }}
                      </v-chip>
                    </td>
                  </tr>
                  <tr v-if="form.model_source === 'cloud'">
                    <td class="text-medium-emphasis">密钥</td>
                    <td class="mono">
                      {{ cfg.cloud?.api_key_set ? cfg.cloud.api_key : '未设置（请先在「模型设置」保存）' }}
                    </td>
                  </tr>
                </tbody>
              </v-table>
              <div class="text-caption text-medium-emphasis mb-4">
                接口地址、密钥与模型统一在
                <router-link to="/settings" style="color:rgb(var(--v-theme-primary))">「模型设置」</router-link>
                中编辑；云端与本地配置互相独立，任务按所选来源实时取用。
              </div>

              <v-select
                v-model="form.translation_profile"
                :items="commonStrategyItems"
                item-title="title" item-value="value"
                label="翻译策略"
                prepend-inner-icon="mdi-translate-variant"
                hint="Hy-MT2 专用策略已归入下方「高级选项」（仅本地推理）"
                persistent-hint
                class="mb-4"
              >
                <template #item="{ props, item }">
                  <v-list-item v-bind="props" :subtitle="item.raw.subtitle" />
                </template>
              </v-select>

              <div class="mb-1">
                <div class="text-caption text-medium-emphasis mb-1">
                  智能分段 <span style="color:rgb(var(--v-theme-warning))">（仅 EPUB 生效）</span>
                </div>
                <v-btn-toggle v-model="segPreset" mandatory divided density="comfortable"
                              color="primary" variant="outlined">
                  <v-btn :value="160">160 字</v-btn>
                  <v-btn :value="320">320 字</v-btn>
                  <v-btn :value="640">640 字</v-btn>
                  <v-btn value="custom">自定义</v-btn>
                  <v-btn value="off">关闭</v-btn>
                </v-btn-toggle>
                <v-text-field v-if="segPreset === 'custom'" v-model.number="form.max_segment_chars"
                              type="number" :min="1" :max="5000" label="自定义分段长度（字符）"
                              density="compact" class="mt-2" style="max-width:240px" />
                <div class="text-caption text-medium-emphasis mt-2">
                  EPUB 超长段落按该长度切成小段翻译后合回原位；推荐 320。TXT 按整行、SRT 按整条字幕翻译，不受影响。
                </div>
              </div>

              <v-row class="mt-3">
                <v-col cols="12" sm="6">
                  <v-select
                    v-model="form.source_language"
                    :items="sourceLangItems"
                    item-title="label" item-value="code"
                    label="源语言（本次任务）"
                    prepend-inner-icon="mdi-translate"
                    hint="auto = 由模型自动判断，绝不影响目标语言" persistent-hint
                  />
                </v-col>
                <v-col cols="12" sm="6">
                  <v-select
                    v-model="form.language"
                    :items="langItems"
                    item-title="label" item-value="code"
                    label="目标语言（本次任务）"
                    prepend-inner-icon="mdi-earth"
                  />
                </v-col>
              </v-row>
              <div class="text-caption text-medium-emphasis">
                语言按每次任务选择，不再是全局默认 —— 定时计划沿用绑定任务时选择的语言。
              </div>
            </v-card-text>

            <v-expansion-panels variant="accordion" flat>
              <v-expansion-panel title="高级选项">
                <v-expansion-panel-text>
                  <v-select
                    v-model="form.translation_profile"
                    :items="advancedStrategyItems"
                    item-title="title" item-value="value"
                    label="Hy-MT2 专用策略（进阶）"
                    prepend-inner-icon="mdi-auto-fix"
                    :hint="form.model_source === 'local'
                      ? '仅本地 Hy-MT2 模型有效：官方翻译提示 + 异常译文自动质量修复'
                      : '仅本地推理可用；切换到本地推理后可在此选择'"
                    persistent-hint
                    class="mb-4"
                  >
                    <template #item="{ props, item }">
                      <v-list-item v-bind="props" :subtitle="item.raw.subtitle" />
                    </template>
                  </v-select>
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
                class="mb-4"
              />

              <v-table density="compact" class="bg-transparent mb-4">
                <tbody>
                  <tr><td class="text-medium-emphasis" style="width:80px">来源</td><td>{{ sourceLabel }}</td></tr>
                  <tr><td class="text-medium-emphasis">模型</td><td class="mono" style="word-break:break-all">{{ shownModelName }}</td></tr>
                  <tr><td class="text-medium-emphasis">策略</td><td>{{ strategyTitle(form.translation_profile) }}</td></tr>
                  <tr><td class="text-medium-emphasis">分段</td><td>{{ form.max_segment_chars ? `约 ${form.max_segment_chars} 字符（仅 EPUB）` : '关闭' }}</td></tr>
                  <tr><td class="text-medium-emphasis">语言</td><td>{{ form.source_language === 'auto' ? '自动识别源语言' : form.source_language }} → {{ form.language }}</td></tr>
                  <tr><td class="text-medium-emphasis">顺序</td><td>{{ orderLabel[form.order] }}</td></tr>
                  <tr><td class="text-medium-emphasis">术语库</td><td>{{ form.glossary ? '开启（AI 预扫描）' : '关闭' }}</td></tr>
                  <tr><td class="text-medium-emphasis">接口</td><td class="mono" style="font-size:12px;word-break:break-all">{{ shownApiBase }}</td></tr>
                  <tr><td class="text-medium-emphasis">输出</td><td class="mono">{{ (appState.selectedBook || 'book').replace(/\.[^.]+$/, '') }}_bilingual.*</td></tr>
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

          <v-card v-if="st.done" class="mb-4">
            <v-card-text class="d-flex align-center justify-space-between">
              <span class="text-body-2">
                存在断点进度：<b style="color:rgb(var(--v-theme-warning))" class="mono">{{ st.done }}</b> 段
              </span>
              <v-btn color="primary" size="small" prepend-icon="mdi-play" @click="router.go(0)">继续 / 新任务</v-btn>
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
                <span>API Key 经临时配置文件传给子进程，不出现在命令行参数与运行记录中</span>
              </div>
            </v-card-text>
          </v-card>
        </v-col>
      </v-row>
    </template>

    <!-- 任务历史（所有状态下都可见） -->
    <RunsTable class="mt-4" />
  </div>
</template>

<style scoped>
.pulse-dot { animation: pdot 1.4s ease-in-out infinite; }
@keyframes pdot { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
.model-summary {
  background: rgba(var(--v-theme-on-surface), 0.04);
  border-radius: 8px;
  padding: 4px 8px;
}
.mono { font-family: 'Roboto Mono', ui-monospace, monospace; }
</style>
