<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import {
  copyToClipboard, deriveApiStyle, errorMessage, fmtBytes, scrubSecret, toast,
} from '../store'

const info = ref({})
const cfg = reactive({
  temperature: 1.0, prompt: '', translation_profile: 'standard',
  max_segment_chars: 320, glossary: false,
})
// 云端 profile：独立编辑，独立保存；「切换本地推理」绝不触碰这些字段
const cloud = reactive({ api_base: '', model_name: '', api_key: '' })
// 接口协议：auto = 按 API Base 自动推导（含 /anthropic → Anthropic 兼容）；可显式覆盖
const cloudStyle = ref('auto')
const styleItems = [
  { title: '自动识别（按 API Base 判断）', value: 'auto' },
  { title: 'OpenAI 兼容（OpenAI / DeepSeek / 百炼 / one-api…）', value: 'openai' },
  { title: 'Anthropic 兼容（Claude 系接口）', value: 'anthropic' },
]
const effectiveStyle = computed(() =>
  cloudStyle.value !== 'auto' ? cloudStyle.value : deriveApiStyle(cloud.api_base))
const styleChip = computed(() => effectiveStyle.value === 'anthropic'
  ? { label: 'Anthropic 兼容', color: 'warning', icon: 'mdi-robot-happy-outline' }
  : { label: 'OpenAI 兼容', color: 'primary', icon: 'mdi-robot-outline' })

const local = ref({ available: false, active: false, api_base: '', model_name: '', device_label: '', verified_at: '' })
const modelSource = ref('cloud')
const showKey = ref(false)
const busy = ref(false)
const msg = ref({ type: '', text: '' })
const snack = reactive({ show: false, text: '', color: 'success' })

// 旧版把本地端点写进云端平铺字段的痕迹：云端字段与实时本地端点一致时提示迁移
const cloudLooksLegacyLocal = computed(() =>
  local.value.available && !!cloud.api_base && cloud.api_base === local.value.api_base)

// 本机启动器接入（具体安装/启动逻辑由启动器 --setup-local 完成，页面只展示入口）
const LAUNCH_COMMANDS = [
  { platform: 'Linux', cmd: 'bash webui/start_webui.sh --setup-local' },
  { platform: 'Windows', cmd: 'webui\\start_webui.bat --setup-local' },
]
async function copyText(text) {
  try {
    await copyToClipboard(text)
    snack.text = '命令已复制'; snack.color = 'success'; snack.show = true
  } catch (e) {
    snack.text = `复制失败：${errorMessage(e)}`; snack.color = 'error'; snack.show = true
  }
}

// 翻译策略（ID 不变）：通用策略常用；Hy-MT2 专用策略仅本地推理可选
const commonStrategyItems = [{ title: '通用策略', value: 'standard' }]
const advancedStrategyItems = computed(() => {
  const items = [{ title: '不使用（跟随通用策略）', value: 'standard' }]
  if (modelSource.value === 'local') {
    items.push(
      { title: 'Hy-MT2 快速翻译', value: 'hymt_fast' },
      { title: 'Hy-MT2 文学翻译', value: 'hymt_literary' },
    )
  }
  return items
})

// 智能分段（常用项）：仅 EPUB 生效；TXT 按整行、SRT 按整条字幕翻译。0 = 关闭。
const SEG_PRESETS = [160, 320, 640]
const segPreset = computed({
  get() {
    const v = Number(cfg.max_segment_chars) || 0
    if (SEG_PRESETS.includes(v)) return v
    return v > 0 ? 'custom' : 'off'
  },
  set(v) {
    if (v === 'off') { cfg.max_segment_chars = 0; return }
    if (v === 'custom') {
      const cur = Number(cfg.max_segment_chars) || 0
      cfg.max_segment_chars = cur > 0 && !SEG_PRESETS.includes(cur) ? cur : 480
      return
    }
    cfg.max_segment_chars = Number(v)
  },
})

// 模型自动获取（云端接口；anthropic 风格也能拉列表）
const modelList = ref([])
const modelsLoading = ref(false)
const modelsError = ref('')
let lastFetchedBase = ''
let lastFetchedStyle = ''

// 模型验证（两阶段：模型列表 + 当前模型短试译）；语言由任务决定，验证固定用服务端默认样本
const verifying = ref(false)
const verifyResult = ref(null)
const verifySource = ref('cloud')

async function load() {
  const i = await api.info()
  info.value = i
  const c = await api.config()
  Object.assign(cfg, {
    temperature: c.temperature ?? 1.0,
    prompt: c.prompt || '',
    translation_profile: c.translation_profile || 'standard',
    max_segment_chars: c.max_segment_chars ?? 320,
    glossary: !!c.glossary,
  })
  cloud.api_base = c.cloud?.api_base || ''
  cloud.model_name = c.cloud?.model_name || ''
  cloud.api_key = c.cloud?.api_key || ''
  // cloud.api_style = 存储的显式覆盖（"" = 未覆盖，走自动推导）；平铺 api_style = 推导生效值
  cloudStyle.value = c.cloud?.api_style || 'auto'
  local.value = c.local || local.value
  modelSource.value = c.model_source || 'cloud'
  verifySource.value = modelSource.value === 'local' ? 'local' : 'cloud'
  if (cloud.api_base) fetchModels(true)
  loadCache()
}

// ---- 推理来源切换：只保存 model_source，云端字段原样保留 ----
async function setModelSource(s) {
  if (modelSource.value === s) return
  const prev = modelSource.value
  modelSource.value = s
  if (s === 'cloud' && cfg.translation_profile !== 'standard') {
    cfg.translation_profile = 'standard'
    toast('Hy-MT2 专用策略仅适用于本地推理，已切回通用策略', 'warning')
  }
  try {
    const c = await api.saveConfig({ model_source: s })
    local.value = c.local || local.value
    snack.text = s === 'local' ? '已切换为本地推理（云端配置原样保留）' : '已切换为云端推理（本地模型不受影响）'
    snack.color = 'success'; snack.show = true
  } catch (e) {
    modelSource.value = prev
    snack.text = `切换失败：${errorMessage(e)}`; snack.color = 'error'; snack.show = true
  }
}

// ---- 缓存清理 ----
const cache = ref({ books: [], grand_total: 0 })
const cacheLoading = ref(false)
const clearing = ref(false)
const clearTarget = ref(null)      // 单本清除确认
const clearAllConfirm = ref(false) // 全部清除二次确认

const tempSize = (row) => (row.temp || []).reduce((s, t) => s + t.size, 0)

async function loadCache() {
  cacheLoading.value = true
  try {
    cache.value = await api.cache()
  } catch (e) {
    snack.text = `缓存清单加载失败：${errorMessage(e)}`; snack.color = 'error'; snack.show = true
  } finally {
    cacheLoading.value = false
  }
}

async function clearOne(name) {
  clearTarget.value = null
  clearing.value = true
  try {
    await api.clearCache({ name })
    await loadCache()
    snack.text = '该书缓存已清除'; snack.color = 'success'; snack.show = true
  } catch (e) {
    snack.text = errorMessage(e); snack.color = 'error'; snack.show = true
  } finally {
    clearing.value = false
  }
}

async function clearAll() {
  clearAllConfirm.value = false
  clearing.value = true
  try {
    await api.clearCache({ all: 1 })
    await loadCache()
    snack.text = '全部缓存已清除'; snack.color = 'success'; snack.show = true
  } catch (e) {
    snack.text = errorMessage(e); snack.color = 'error'; snack.show = true
  } finally {
    clearing.value = false
  }
}

// 拉模型列表用的协议：显式覆盖优先，否则按 API Base 推导
function fetchStyle() {
  return cloudStyle.value !== 'auto' ? cloudStyle.value : deriveApiStyle(cloud.api_base)
}

async function fetchModels(silent = false) {
  if (!cloud.api_base) { modelsError.value = ''; return }
  modelsLoading.value = true
  modelsError.value = ''
  try {
    const r = await api.fetchModels(cloud.api_base, cloud.api_key, fetchStyle())
    if (r.ok) {
      modelList.value = r.models
      lastFetchedBase = cloud.api_base
      lastFetchedStyle = fetchStyle()
      if (!silent) { snack.text = `获取到 ${r.models.length} 个模型`; snack.color = 'success'; snack.show = true }
      if (!cloud.model_name && r.models.length) cloud.model_name = r.models[0]
    } else if (!silent) {
      modelsError.value = r.error || '拉取模型列表失败'
    }
  } catch (e) {
    if (!silent) modelsError.value = errorMessage(e)
  } finally {
    modelsLoading.value = false
  }
}

function onBaseBlur() {
  if (cloud.api_base && (cloud.api_base !== lastFetchedBase || fetchStyle() !== lastFetchedStyle)) fetchModels()
}

// ---- 模型列表错误诊断：把后端报错翻译成可操作的排查建议（文案永不回显密钥） ----
const modelsErrorDiag = computed(() => {
  const low = String(modelsError.value || '').toLowerCase()
  if (/invalidurl|invalid url|failed (to|could not) parse|unable to parse/.test(low))
    return { badge: 'InvalidURL', tone: 'warning', icon: 'mdi-link-variant-off',
      hint: 'API Base 或代理地址无法解析 —— 检查是否以 http(s):// 开头、有无多余空格或缺失路径段，改好后点「重试获取」。' }
  if (/socks|proxy|tunnel|refused|econnrefused|etimedout|timeout|unreachable|network|getaddrinfo/.test(low))
    return { badge: '网络 / 代理', tone: 'warning', icon: 'mdi-lan-disconnect',
      hint: '连不上 API Base —— 确认代理可用、地址与端口正确；本机中转地址必须与服务器同机可达。' }
  if (/401|403|unauthorized|forbidden|authentication|invalid.*key|key.*invalid|permission/.test(low))
    return { badge: '鉴权失败', tone: 'error', icon: 'mdi-key-remove-outline',
      hint: '接口拒绝了请求 —— 核对 API Key 是否有效、账户是否有列出模型的权限；Key 不会出现在任何错误信息里。' }
  if (/404|not found/.test(low))
    return { badge: '路径 404', tone: 'warning', icon: 'mdi-map-marker-question-outline',
      hint: 'API Base 路径可能不完整 —— OpenAI 兼容端点通常以 /v1 结尾，Anthropic 兼容以 /anthropic 结尾。' }
  if (/429|rate limit|too many/.test(low))
    return { badge: '上游限流', tone: 'warning', icon: 'mdi-timer-sand',
      hint: '请求过于频繁 —— 稍候再点「重试获取」。' }
  if (/ssl|certificate|tls/.test(low))
    return { badge: '证书异常', tone: 'warning', icon: 'mdi-certificate-outline',
      hint: 'TLS 校验失败 —— 自签名证书的中转站需在系统层信任证书。' }
  return { badge: '获取失败', tone: 'warning', icon: 'mdi-alert-circle-outline',
    hint: '可直接在上方输入框手动填写模型名，或检查协议选择后重试。' }
})

function onStyleChange() {
  // 协议变化后旧列表可能不适用：非静默重拉一次
  if (cloud.api_base && (cloud.api_base !== lastFetchedBase || fetchStyle() !== lastFetchedStyle)) fetchModels()
}

async function save() {
  busy.value = true
  msg.value = { type: '', text: '' }
  try {
    await api.saveConfig({
      model: 'chatgptapi',
      model_source: modelSource.value,
      cloud: {
        api_base: cloud.api_base,
        model_name: cloud.model_name,
        api_key: cloud.api_key,
        api_style: cloudStyle.value,   // auto → 删除存储键回到自动推导；openai/anthropic 显式覆盖
      },
      temperature: cfg.temperature,
      prompt: cfg.prompt,
      translation_profile: cfg.translation_profile,
      max_segment_chars: cfg.max_segment_chars,
      glossary: cfg.glossary,
    })
    msg.value = { type: 'ok', text: '配置已保存到 config.json（云端接口与推理来源独立存放）' }
    await load()   // 回读推导结果，刷新 api_style 徽标
  } catch (e) {
    msg.value = { type: 'err', text: errorMessage(e) }
  } finally { busy.value = false }
}

async function verifyModel() {
  verifying.value = true
  verifyResult.value = null
  try {
    verifyResult.value = await api.verifyModel({
      model_source: verifySource.value,
      api_key: verifySource.value === 'cloud' ? cloud.api_key : '',
      api_base: verifySource.value === 'cloud' ? cloud.api_base : '',
      model_name: verifySource.value === 'cloud' ? cloud.model_name : '',
      translation_profile: cfg.translation_profile,
    })
    // 顺手把探测到的模型列表填进下拉（不影响手填的模型名）
    const models = verifyResult.value?.stages?.models?.models || []
    if (models.length && !modelList.value.length) modelList.value = models
  } catch (e) {
    verifyResult.value = {
      ok: false, model_list_ok: null, translate_ok: false,
      stages: { models: { ok: false, error: errorMessage(e) }, translate: { ok: false, error: errorMessage(e) } },
    }
  } finally { verifying.value = false }
}

onMounted(load)
</script>

<template>
  <div>
    <v-snackbar v-model="snack.show" :color="snack.color" timeout="3000" location="bottom right">
      {{ snack.text }}
    </v-snackbar>

    <!-- 单本清除确认 -->
    <v-dialog v-model="clearTarget" max-width="420">
      <v-card v-if="clearTarget">
        <v-card-title class="text-h6">清除缓存？</v-card-title>
        <v-card-text>
          将清除《{{ clearTarget.name }}》的断点 / 术语 / 临时文件（共 {{ fmtBytes(clearTarget.total) }}），
          译文成品保留。清除断点后再译将从头开始。
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="clearTarget = null">取消</v-btn>
          <v-btn color="error" variant="flat" :loading="clearing" @click="clearOne(clearTarget.name)">清除</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 全部清除二次确认 -->
    <v-dialog v-model="clearAllConfirm" max-width="420">
      <v-card>
        <v-card-title class="text-h6">清除全部缓存？</v-card-title>
        <v-card-text>
          将清除所有书籍的断点 / 术语 / 临时文件（合计 {{ fmtBytes(cache.grand_total) }}），
          译文成品保留，不可恢复。
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="clearAllConfirm = false">取消</v-btn>
          <v-btn color="error" variant="flat" :loading="clearing" @click="clearAll">全部清除</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 编辑部落页眉 -->
    <header class="page-head">
      <div style="min-width:0">
        <div class="eyebrow">工作台 · 配置</div>
        <h1 class="page-title">模型设置</h1>
        <p class="page-lede">云端接口与本地推理两套配置独立保存、互不覆盖；语言在每次创建任务时选择。</p>
      </div>
    </header>

    <v-row>
      <v-col cols="12" lg="7">
        <!-- 推理来源 -->
        <v-card class="mb-4">
          <v-card-title class="d-flex align-center">
            <v-icon start color="primary">mdi-swap-vertical-circle-outline</v-icon>推理来源
            <v-chip size="x-small" variant="tonal" :color="modelSource === 'local' ? 'success' : 'primary'" class="ml-2">
              {{ modelSource === 'local' ? '当前：本地推理' : '当前：云端推理' }}
            </v-chip>
          </v-card-title>
          <v-card-text>
            <v-btn-toggle :model-value="modelSource" mandatory divided density="comfortable"
                          color="primary" variant="outlined" class="mb-2" @update:model-value="setModelSource">
              <v-btn value="cloud" prepend-icon="mdi-cloud-outline">云端推理</v-btn>
              <v-btn value="local" prepend-icon="mdi-chip">本地推理</v-btn>
            </v-btn-toggle>
            <div class="text-caption text-medium-emphasis">
              新任务、试译与定时计划都按此来源取接口与密钥：云端用下方保存的配置，本地实时读取本机模型端口；
              两套配置互相独立，切换不会覆盖任何一端。源语言与目标语言在每次创建任务时选择，不再在这里设置。
            </div>
          </v-card-text>
        </v-card>

        <!-- 云端接口配置 -->
        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-cloud-braces</v-icon>云端接口配置
            <v-chip size="x-small" variant="tonal" :color="styleChip.color" :prepend-icon="styleChip.icon" class="ml-2">
              {{ styleChip.label }}
            </v-chip>
            <v-chip v-if="modelSource === 'cloud'" size="x-small" color="success" variant="tonal" class="ml-1">当前使用</v-chip>
          </v-card-title>
          <v-card-subtitle class="pt-2">保存 API Base / 模型 / API Key 到项目根目录 config.json，命令行同样生效</v-card-subtitle>
          <v-card-text>
            <v-alert v-if="cloudLooksLegacyLocal" type="warning" variant="tonal" density="compact" class="mb-4">
              检测到旧版本把本地模型端点写进了云端配置（两者当前相同）。在下方填写你的云端
              API Base 与 Key 并保存即可覆盖修复；在此之前云端推理不可用，可先切换到本地推理。
            </v-alert>
            <v-text-field
              v-model="cloud.api_base"
              label="API Base（云端）"
              :placeholder="effectiveStyle === 'anthropic' ? 'https://api.anthropic.com/anthropic' : 'https://api.openai.com/v1'"
              prepend-inner-icon="mdi-link-variant"
              :hint="effectiveStyle === 'anthropic'
                ? '识别为 Anthropic 兼容端点 —— 模型列表与翻译都按 Anthropic 协议发送'
                : '填写后失焦自动拉取模型列表'"
              persistent-hint
              class="mb-3"
              @blur="onBaseBlur"
              @keyup.enter="fetchModels()"
            />
            <v-text-field
              v-model="cloud.api_key"
              label="API Key（云端）"
              :type="showKey ? 'text' : 'password'"
              placeholder="sk-…"
              prepend-inner-icon="mdi-key-outline"
              :append-inner-icon="showKey ? 'mdi-eye-off' : 'mdi-eye'"
              hint="**** 掩码 = 保持现有密钥不变；留空 = 删除"
              persistent-hint
              class="mb-3"
              @click:append-inner="showKey = !showKey"
            />

            <v-select
              v-model="cloudStyle"
              :items="styleItems"
              item-title="title" item-value="value"
              label="接口协议"
              prepend-inner-icon="mdi-swap-horizontal-circle-outline"
              hint="自动识别：API Base 含 /anthropic 即按 Anthropic 兼容协议；显式选择可覆盖"
              persistent-hint
              class="mb-3"
              @update:model-value="onStyleChange"
            />

            <v-row>
              <v-col cols="12" sm="8">
                <v-combobox
                  v-model="cloud.model_name"
                  :items="modelList"
                  :loading="modelsLoading"
                  label="模型名称（自动获取列表 / 手动输入）"
                  prepend-inner-icon="mdi-robot-outline"
                  clearable
                >
                  <template #append-inner>
                    <v-tooltip text="按当前协议重新拉取模型列表" location="top">
                      <template #activator="{ props: tp }">
                        <v-btn v-bind="tp" icon size="small" variant="text" :loading="modelsLoading"
                               @click.stop="fetchModels()">
                          <v-icon>mdi-refresh</v-icon>
                        </v-btn>
                      </template>
                    </v-tooltip>
                  </template>
                </v-combobox>
                <v-alert v-if="modelsError" :type="modelsErrorDiag.tone" variant="tonal" density="compact"
                         class="mt-1 mb-2" data-test="model-fetch-error">
                  <div class="d-flex align-center flex-wrap ga-2" style="min-width:0">
                    <v-chip size="x-small" :color="modelsErrorDiag.tone" variant="flat"
                            :prepend-icon="modelsErrorDiag.icon" class="flex-none">
                      {{ modelsErrorDiag.badge }}
                    </v-chip>
                    <span class="text-body-2" style="word-break:break-all;min-width:0">
                      模型列表获取失败：{{ scrubSecret(modelsError) }}
                    </span>
                  </div>
                  <div class="text-caption mt-1">{{ modelsErrorDiag.hint }}</div>
                  <div class="d-flex align-center ga-2 mt-2 flex-wrap">
                    <v-btn size="x-small" variant="outlined" color="primary" prepend-icon="mdi-refresh"
                           :loading="modelsLoading" data-test="retry-model-fetch" @click="fetchModels()">
                      重试获取
                    </v-btn>
                    <span class="text-caption text-medium-emphasis">也可直接手动填写模型名，不受影响</span>
                  </div>
                </v-alert>
                <div v-else-if="modelList.length" class="text-caption text-medium-emphasis mt-1 mb-2">
                  已获取 {{ modelList.length }} 个模型 —— 仍可手动输入任意名称。
                </div>
              </v-col>
              <v-col cols="12" sm="4">
                <div class="text-caption text-medium-emphasis mb-1">配置存放</div>
                <div class="d-flex flex-column ga-1 align-start">
                  <v-chip size="small" variant="outlined" prepend-icon="mdi-cloud-outline">云端：config.json</v-chip>
                  <v-chip size="small" variant="outlined" prepend-icon="mdi-chip">本地：实时端口</v-chip>
                </div>
              </v-col>
            </v-row>

            <v-row class="mt-1">
              <v-col cols="12" sm="7">
                <v-select v-model="cfg.translation_profile" :items="commonStrategyItems"
                          label="默认翻译策略"
                          hint="Hy-MT2 专用策略在下方「进阶」里设置（仅本地推理可选）" persistent-hint />
              </v-col>
              <v-col cols="12" sm="5">
                <div class="text-caption text-medium-emphasis mb-1">
                  智能分段 <span style="color:rgb(var(--v-theme-warning))">（仅 EPUB 生效）</span>
                </div>
                <v-btn-toggle v-model="segPreset" mandatory divided density="comfortable"
                              color="primary" variant="outlined">
                  <v-btn :value="160">160</v-btn>
                  <v-btn :value="320">320</v-btn>
                  <v-btn :value="640">640</v-btn>
                  <v-btn value="custom">自定义</v-btn>
                  <v-btn value="off">关闭</v-btn>
                </v-btn-toggle>
                <v-text-field v-if="segPreset === 'custom'" v-model.number="cfg.max_segment_chars"
                              type="number" :min="1" :max="5000" label="自定义长度（字符）"
                              density="compact" class="mt-2" />
                <div class="text-caption text-medium-emphasis mt-1">推荐 320；TXT 按整行、SRT 按整条字幕，不受影响</div>
              </v-col>
              <v-col cols="12" sm="5">
                <div class="text-caption text-medium-emphasis mb-1">
                  Temperature：<b>{{ cfg.temperature }}</b>
                </div>
                <v-slider v-model="cfg.temperature" :min="0" :max="2" :step="0.1" thumb-label color="primary" />
              </v-col>
              <v-col cols="12" sm="7">
                <v-textarea v-model="cfg.prompt" rows="2" label="默认 Prompt（可选）"
                            placeholder='{"system": "…", "user": "将 `{text}` 从{source_language}翻译成{language}"}'
                            style="font-family:'Roboto Mono',monospace;font-size:13px" />
              </v-col>
            </v-row>

            <v-expansion-panels variant="accordion" flat class="mb-2">
              <v-expansion-panel title="进阶 · Hy-MT2 专用策略">
                <v-expansion-panel-text>
                  <v-alert v-if="modelSource !== 'local'" type="info" variant="tonal" density="compact" class="mb-3">
                    Hy-MT2 快速 / 文学策略仅适用于本地推理。切换到「本地推理」后可在此选择。
                  </v-alert>
                  <v-select v-model="cfg.translation_profile" :items="advancedStrategyItems"
                            label="Hy-MT2 专用策略"
                            :hint="modelSource === 'local'
                              ? '仅本地 Hy-MT2 模型有效：官方翻译提示 + 异常译文自动质量修复'
                              : '当前为云端推理，仅可选择通用策略'"
                            persistent-hint />
                  <v-switch v-model="cfg.glossary" color="primary" hide-details class="mt-2">
                    <template #label>
                      <span class="text-body-2">默认开启术语库（AI 预扫描）</span>
                    </template>
                  </v-switch>
                </v-expansion-panel-text>
              </v-expansion-panel>
            </v-expansion-panels>

            <div class="d-flex align-center justify-end ga-3">
              <span v-if="msg.text" class="text-caption"
                    :style="{ color: msg.type === 'ok' ? 'rgb(var(--v-theme-success))' : 'rgb(var(--v-theme-error))' }">
                {{ msg.text }}
              </span>
              <v-btn color="primary" prepend-icon="mdi-content-save" :loading="busy" @click="save">
                保存默认配置
              </v-btn>
            </div>
          </v-card-text>
        </v-card>

        <!-- 本地模型状态 -->
        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
            <v-icon start color="primary">mdi-chip</v-icon>本地模型状态
            <v-chip v-if="modelSource === 'local'" size="x-small" color="success" variant="tonal" class="ml-2">当前使用</v-chip>
            <v-spacer />
            <v-chip size="x-small" :color="local.active ? 'success' : local.available ? 'warning' : 'grey'" variant="tonal">
              {{ local.active ? '运行中' : local.available ? '已配置（未在运行）' : '未配置' }}
            </v-chip>
          </v-card-title>
          <v-card-text>
            <v-table v-if="local.available" density="compact" class="bg-transparent mb-3">
              <tbody>
                <tr><td class="text-medium-emphasis" style="width:110px">接口地址（实时）</td>
                    <td class="mono" style="word-break:break-all">{{ local.api_base }}</td></tr>
                <tr><td class="text-medium-emphasis">模型</td>
                    <td class="mono">{{ local.model_name }}</td></tr>
                <tr v-if="local.device_label"><td class="text-medium-emphasis">设备</td><td>{{ local.device_label }}</td></tr>
                <tr v-if="local.verified_at"><td class="text-medium-emphasis">最近验证</td>
                    <td class="mono">{{ local.verified_at }}</td></tr>
              </tbody>
            </v-table>
            <div class="text-caption text-medium-emphasis mb-3">
              接口地址每次实时读取本机模型状态（启动器注入的活动端口 / webui/local_model.json），
              不使用保存过的旧端口快照；本地推理不需要 API Key。
            </div>

            <v-alert type="info" variant="tonal" density="compact">
              <div class="text-body-2 mb-3">
                用项目自带启动器的 <code>--setup-local</code> 完成本机翻译模型的安装与启动
                （首次运行会下载模型，之后可完全离线使用）。在项目根目录的终端里执行：
              </div>
              <div v-for="c in LAUNCH_COMMANDS" :key="c.platform"
                   class="d-flex align-center ga-2 mb-2 flex-wrap">
                <span class="text-caption text-medium-emphasis" style="width:96px">{{ c.platform }}</span>
                <code style="overflow-wrap:anywhere">{{ c.cmd }}</code>
                <v-btn size="x-small" icon variant="text" @click="copyText(c.cmd)">
                  <v-icon size="16">mdi-content-copy</v-icon>
                </v-btn>
              </div>
              <div class="text-caption mt-1">
                启动器验证成功后回到本页，在上方「推理来源」切换为本地推理即可。
              </div>
            </v-alert>
          </v-card-text>
        </v-card>

        <!-- 模型验证 -->
        <v-card>
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-check-decimal</v-icon>模型验证
            <span class="text-caption text-medium-emphasis font-weight-regular ml-2">探测模型列表 + 用当前模型短试译</span>
          </v-card-title>
          <v-card-text>
            <div class="d-flex align-center flex-wrap ga-3 mb-3">
              <v-btn-toggle v-model="verifySource" mandatory divided density="comfortable"
                            color="primary" variant="outlined">
                <v-btn value="cloud">验证云端</v-btn>
                <v-btn value="local">验证本地</v-btn>
              </v-btn-toggle>
            </div>
            <div class="d-flex align-center flex-wrap ga-3">
              <v-btn color="primary" prepend-icon="mdi-check-circle-outline" :loading="verifying"
                     @click="verifyModel">验证当前模型</v-btn>
              <span class="text-caption text-medium-emphasis">
                {{ verifySource === 'local'
                  ? `本地：${local.api_base || '（未配置）'} · ${local.model_name}`
                  : `云端：${cloud.model_name || '（默认）'} · ${styleChip.label}` }}
                · API Key 只在服务器端使用，任何结果里都不会出现
              </span>
            </div>

            <template v-if="verifyResult">
              <!-- 阶段 1：模型列表（失败不阻断阶段 2） -->
              <div class="d-flex align-center ga-2 mt-4">
                <v-icon size="16" :color="verifyResult.stages.models.ok ? 'success' : 'warning'">
                  {{ verifyResult.stages.models.ok ? 'mdi-check-circle' : 'mdi-alert-circle-outline' }}
                </v-icon>
                <span class="text-body-2 font-weight-medium">① 模型列表</span>
                <span class="text-caption text-medium-emphasis">
                  {{ verifyResult.stages.models.ok
                    ? `成功 · 共 ${verifyResult.stages.models.count} 个 · ${verifyResult.stages.models.ms}ms`
                    : `失败（不影响下方试译）· ${verifyResult.stages.models.ms}ms` }}
                </span>
              </div>
              <v-alert v-if="verifyResult.stages.models.ok === false && verifyResult.stages.models.error"
                       type="warning" variant="tonal" density="compact" class="mt-1"
                       style="word-break:break-all">
                {{ scrubSecret(verifyResult.stages.models.error) }}（可手动填写模型名继续）
              </v-alert>
              <div v-else-if="verifyResult.stages.models.ok"
                   class="text-caption text-medium-emphasis mt-1" style="word-break:break-all">
                {{ (verifyResult.stages.models.models || []).slice(0, 12).join('、') }}
                <span v-if="verifyResult.stages.models.count > 12"> … 等共 {{ verifyResult.stages.models.count }} 个</span>
              </div>

              <!-- 阶段 2：短试译 -->
              <v-divider class="my-3" />
              <div class="d-flex align-center ga-2">
                <v-icon size="16" :color="verifyResult.stages.translate.ok ? 'success' : 'error'">
                  {{ verifyResult.stages.translate.ok ? 'mdi-check-circle' : 'mdi-close-circle' }}
                </v-icon>
                <span class="text-body-2 font-weight-medium">② 试译</span>
                <span class="text-caption text-medium-emphasis">{{ verifyResult.stages.translate.ms }}ms</span>
              </div>
              <v-alert v-if="verifyResult.ok" type="success" variant="tonal" class="mt-2">
                <div class="text-body-2"><b>验证通过</b><span class="text-caption">（总耗时 {{ verifyResult.ms }}ms）</span></div>
                <div class="text-caption mt-2 text-medium-emphasis">
                  来源 · {{ verifyResult.model_source === 'local' ? '本地推理' : '云端推理' }}
                </div>
                <div class="text-caption text-medium-emphasis">原文 · {{ verifyResult.source_text }}</div>
                <div class="text-caption text-medium-emphasis">
                  {{ verifyResult.source_language }} → {{ verifyResult.language }}（{{ verifyResult.language_code }}）
                </div>
                <div class="text-body-2 mt-1">译文 · {{ verifyResult.result_text || '（空）' }}</div>
              </v-alert>
              <template v-else>
                <div class="text-caption text-medium-emphasis mt-2">原文 · {{ verifyResult.source_text }}</div>
                <v-alert v-if="verifyResult.stages.translate.error" type="error" variant="tonal" class="mt-2"
                         style="word-break:break-all">
                  {{ scrubSecret(verifyResult.stages.translate.error) }}
                </v-alert>
              </template>
            </template>
          </v-card-text>
        </v-card>
      </v-col>

      <v-col cols="12" lg="5">
        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-server-network</v-icon>环境信息
          </v-card-title>
          <v-card-text>
            <v-table density="compact" class="bg-transparent">
              <tbody>
                <tr><td class="text-medium-emphasis" style="width:110px">WebUI 版本</td><td>{{ info.version }}</td></tr>
                <tr><td class="text-medium-emphasis">Python</td><td class="mono">{{ info.python }}</td></tr>
                <tr><td class="text-medium-emphasis">书库目录</td><td style="word-break:break-all;font-size:12px">{{ info.books_dir }}</td></tr>
                <tr><td class="text-medium-emphasis">Calibre</td>
                    <td>
                      <v-chip v-if="info.calibre" size="x-small"
                              :color="info.calibre.available ? 'success' : 'warning'" variant="tonal">
                        {{ info.calibre.available ? `可用${info.calibre.version ? ' · ' + info.calibre.version : ''}` : '未安装（PDF/MOBI 导出不可用）' }}
                      </v-chip>
                      <span v-else class="text-caption text-medium-emphasis">—</span>
                    </td></tr>
                <tr><td class="text-medium-emphasis">云端配置</td><td>config.json（项目根目录）</td></tr>
                <tr><td class="text-medium-emphasis">本地配置</td><td>webui/local_model.json + 活动端口（实时）</td></tr>
                <tr><td class="text-medium-emphasis">服务器时间</td><td class="mono">{{ info.time }}</td></tr>
              </tbody>
            </v-table>
          </v-card-text>
        </v-card>

        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
            <v-icon start color="primary">mdi-broom</v-icon>缓存清理
            <v-spacer />
            <span class="text-caption text-medium-emphasis font-weight-regular mr-2 mono">
              合计 {{ fmtBytes(cache.grand_total) }}
            </span>
            <v-btn icon size="small" variant="text" :loading="cacheLoading" @click="loadCache">
              <v-icon>mdi-refresh</v-icon>
            </v-btn>
            <v-btn size="small" color="error" variant="tonal" prepend-icon="mdi-delete-alert-outline"
                   :disabled="!cache.books.length" :loading="clearing" @click="clearAllConfirm = true">
              全部清除
            </v-btn>
          </v-card-title>
          <v-card-text>
            <v-alert v-if="!cache.books.length" variant="outlined" type="info" class="text-body-2">
              暂无缓存文件
            </v-alert>
            <v-list v-else density="compact" class="bg-transparent pa-0">
              <v-list-item v-for="c in cache.books" :key="c.name" class="px-1">
                <v-list-item-title class="text-body-2" style="word-break:break-all;line-height:1.4">
                  {{ c.name }}
                </v-list-item-title>
                <v-list-item-subtitle class="mono">
                  {{ fmtBytes(c.total) }}
                </v-list-item-subtitle>
                <template #append>
                  <div class="d-flex align-center ga-1 flex-wrap justify-end" style="max-width:400px">
                    <v-chip v-if="c.bin" size="x-small" color="warning" variant="tonal">断点 {{ fmtBytes(c.bin.size) }}</v-chip>
                    <v-chip v-if="c.terms" size="x-small" color="info" variant="tonal">术语 {{ fmtBytes(c.terms.size) }}</v-chip>
                    <v-chip v-if="tempSize(c)" size="x-small" variant="tonal">临时 {{ fmtBytes(tempSize(c)) }}</v-chip>
                    <v-tooltip text="清除该书缓存" location="top">
                      <template #activator="{ props }">
                        <v-btn v-bind="props" icon size="x-small" variant="text" color="error"
                               @click="clearTarget = c">
                          <v-icon size="16">mdi-broom</v-icon>
                        </v-btn>
                      </template>
                    </v-tooltip>
                  </div>
                </template>
              </v-list-item>
            </v-list>
            <div class="text-caption text-medium-emphasis mt-3">
              含续译断点 .bin / 术语库 / _bilingual_temp 中间文件；译文成品不在清理范围内。
            </div>
          </v-card-text>
        </v-card>

        <v-card>
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-lightbulb-on-outline</v-icon>说明
          </v-card-title>
          <v-card-text class="text-body-2 text-medium-emphasis">
            云端与本地是两套独立配置：云端走 <b>OpenAI 兼容</b>或 <b>Anthropic 兼容</b>协议
            （OpenAI / DeepSeek / 阿里百炼 / one-api 中转站 / Claude 系接口…，填 API Base 与 Key，
            协议按 API Base 自动识别、可显式覆盖）；本地由启动器安装的 Hy-MT2 模型提供，实时读取端口。
            任务、试译与定时计划按所选推理来源取用对应配置，保存的任务与计划只记录来源，不保存任何密钥。
            源语言 / 目标语言在每次创建任务时选择。
            <br><br>
            命令行仍保留 Claude / Gemini / DeepL 等原生渠道支持（<code>--model claude</code> 等），
            详见 <code>docs/cmd.md</code>。
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>

<style scoped>
.mono { font-family: 'Roboto Mono', ui-monospace, monospace; }
</style>
