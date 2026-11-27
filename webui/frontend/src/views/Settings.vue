<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { fmtBytes } from '../store'

const languages = ref([])
const langItems = computed(() => languages.value.map((l) => ({ code: l.code, label: `${l.code} · ${l.name}` })))
const info = ref({})
const cfg = reactive({
  model_name: '', api_key: '', api_base: '', language: 'zh-hans', temperature: 1.0,
  prompt: '', translation_profile: 'standard', max_segment_chars: 320, glossary: false,
})
const hyMtModel = 'hf.co/tencent/Hy-MT2-1.8B-GGUF:Q4_K_M'
const localRuntime = ref('llama')
const hyMtCommand = computed(() => localRuntime.value === 'llama'
  ? 'llama serve -hf tencent/Hy-MT2-1.8B-GGUF:Q4_K_M --alias hymt2-local --host 127.0.0.1 --port 8080 -ngl 99'
  : `ollama pull ${hyMtModel}`)
const showKey = ref(false)
const busy = ref(false)
const msg = ref({ type: '', text: '' })
const snack = reactive({ show: false, text: '', color: 'success' })

// 模型自动获取（与任务页同样的交互）
const modelList = ref([])
const modelsLoading = ref(false)
let lastFetchedBase = ''

const testing = ref(false)
const testResult = ref(null)

async function load() {
  const i = await api.info()
  info.value = i
  languages.value = await api.languages()
  Object.assign(cfg, await api.config())
  if (cfg.api_base) fetchModels(true)
  loadCache()
}

// ---- 缓存清理 ----
const cache = ref({ books: [], grand_total: 0 })
const cacheLoading = ref(false)
const clearing = ref(false)
const clearTarget = ref(null)      // 单本清除确认（delTarget 式）
const clearAllConfirm = ref(false) // 全部清除二次确认

const tempSize = (row) => (row.temp || []).reduce((s, t) => s + t.size, 0)

async function loadCache() {
  cacheLoading.value = true
  try {
    cache.value = await api.cache()
  } catch (e) {
    snack.text = `缓存清单加载失败：${e.message}`; snack.color = 'error'; snack.show = true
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
    snack.text = e.message; snack.color = 'error'; snack.show = true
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
    snack.text = e.message; snack.color = 'error'; snack.show = true
  } finally {
    clearing.value = false
  }
}

async function fetchModels(silent = false) {
  if (!cfg.api_base) return
  modelsLoading.value = true
  try {
    const r = await api.fetchModels(cfg.api_base, cfg.api_key)
    if (r.ok) {
      modelList.value = r.models
      lastFetchedBase = cfg.api_base
      if (!silent) { snack.text = `获取到 ${r.models.length} 个模型`; snack.color = 'success'; snack.show = true }
      if (!cfg.model_name && r.models.length) cfg.model_name = r.models[0]
    } else if (!silent) {
      snack.text = `获取失败：${r.error}（可手动输入）`; snack.color = 'warning'; snack.show = true
    }
  } catch (e) {
    if (!silent) { snack.text = `获取失败：${e.message}`; snack.color = 'warning'; snack.show = true }
  } finally {
    modelsLoading.value = false
  }
}

function onBaseBlur() {
  if (cfg.api_base && cfg.api_base !== lastFetchedBase) fetchModels()
}

function applyHyMtPreset() {
  cfg.api_base = localRuntime.value === 'llama'
    ? 'http://127.0.0.1:8080/v1'
    : 'http://127.0.0.1:11434/v1'
  cfg.api_key = ''
  cfg.model_name = localRuntime.value === 'llama' ? 'hymt2-local' : hyMtModel
  cfg.temperature = 0.7
  cfg.translation_profile = 'hymt_fast'
  cfg.max_segment_chars = 320
  cfg.glossary = true
  modelList.value = [cfg.model_name]
  snack.text = '已应用 Hy-MT2 本机预设，请保存配置并测试连接'
  snack.color = 'success'
  snack.show = true
}

async function copyHyMtCommand() {
  await navigator.clipboard.writeText(hyMtCommand.value)
  snack.text = '启动命令已复制'
  snack.color = 'success'
  snack.show = true
}

async function save() {
  busy.value = true
  msg.value = { type: '', text: '' }
  try {
    await api.saveConfig({ model: 'chatgptapi', ...cfg })
    msg.value = { type: 'ok', text: '默认配置已保存到 config.json' }
  } catch (e) {
    msg.value = { type: 'err', text: e.message }
  } finally { busy.value = false }
}

async function testConn() {
  testing.value = true
  testResult.value = null
  try {
    testResult.value = await api.testConnection({
      api_key: cfg.api_key, api_base: cfg.api_base,
      model_name: cfg.model_name, language: cfg.language,
      translation_profile: cfg.translation_profile,
    })
  } catch (e) {
    testResult.value = { ok: false, error: e.message }
  } finally { testing.value = false }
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

    <v-row>
      <v-col cols="12" lg="7">
        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-tune-variant</v-icon>默认模型配置
            <v-chip size="x-small" variant="tonal" color="primary" class="ml-2">OpenAI 兼容</v-chip>
          </v-card-title>
          <v-card-subtitle class="pt-2">写入项目根目录 config.json，命令行同样生效</v-card-subtitle>
          <v-card-text>
            <v-alert type="info" variant="tonal" class="mb-4" title="推荐本机方案 · Hy-MT2 1.8B Q4">
              <v-btn-toggle v-model="localRuntime" mandatory divided density="compact" class="mb-3">
                <v-btn value="llama">llama.cpp · RX 580 Vulkan</v-btn>
                <v-btn value="ollama">Ollama</v-btn>
              </v-btn-toggle>
              <div class="text-body-2 mb-2">先在终端运行以下命令。首次运行会下载模型，之后可完全离线使用。</div>
              <code class="d-block mb-3" style="overflow-wrap:anywhere">{{ hyMtCommand }}</code>
              <div class="d-flex ga-2 flex-wrap">
                <v-btn size="small" variant="outlined" prepend-icon="mdi-content-copy" @click="copyHyMtCommand">复制命令</v-btn>
                <v-btn size="small" color="primary" prepend-icon="mdi-tune-variant" @click="applyHyMtPreset">应用推荐配置</v-btn>
              </div>
            </v-alert>
            <v-text-field
              v-model="cfg.api_base"
              label="API Base"
              placeholder="https://api.openai.com/v1"
              prepend-inner-icon="mdi-link-variant"
              hint="填写后失焦自动拉取模型列表"
              persistent-hint
              class="mb-3"
              @blur="onBaseBlur"
              @keyup.enter="fetchModels()"
            />
            <v-text-field
              v-model="cfg.api_key"
              label="API Key"
              :type="showKey ? 'text' : 'password'"
              placeholder="sk-…"
              prepend-inner-icon="mdi-key-outline"
              :append-inner-icon="showKey ? 'mdi-eye-off' : 'mdi-eye'"
              hint="**** 掩码 = 保持现有密钥不变；留空 = 删除"
              persistent-hint
              class="mb-3"
              @click:append-inner="showKey = !showKey"
            />

            <v-row>
              <v-col cols="12" sm="7">
                <v-combobox
                  v-model="cfg.model_name"
                  :items="modelList"
                  :loading="modelsLoading"
                  label="模型名称（可选列表 / 手动输入）"
                  prepend-inner-icon="mdi-robot-outline"
                  clearable
                >
                  <template #append-inner>
                    <v-btn icon size="small" variant="text" :loading="modelsLoading"
                           @click.stop="fetchModels()">
                      <v-icon>mdi-refresh</v-icon>
                    </v-btn>
                  </template>
                </v-combobox>
              </v-col>
              <v-col cols="12" sm="5">
                <v-select v-model="cfg.language" :items="langItems"
                          item-title="label" item-value="code"
                          label="默认目标语言" prepend-inner-icon="mdi-earth" />
              </v-col>
            </v-row>

            <v-row class="mt-1">
              <v-col cols="12" sm="7">
                <v-select v-model="cfg.translation_profile"
                          :items="[
                            { title: '通用模式', value: 'standard' },
                            { title: 'Hy-MT2 快速翻译', value: 'hymt_fast' },
                            { title: 'Hy-MT2 文学翻译', value: 'hymt_literary' },
                          ]"
                          label="默认翻译档位" />
              </v-col>
              <v-col cols="12" sm="5">
                <v-text-field v-model.number="cfg.max_segment_chars" type="number"
                              :min="0" :max="5000" label="智能分段长度"
                              hint="推荐 320；0 表示关闭" persistent-hint />
              </v-col>
              <v-col cols="12" sm="5">
                <div class="text-caption text-medium-emphasis mb-1">
                  Temperature：<b>{{ cfg.temperature }}</b>
                </div>
                <v-slider v-model="cfg.temperature" :min="0" :max="2" :step="0.1" thumb-label color="primary" />
              </v-col>
              <v-col cols="12" sm="7">
                <v-textarea v-model="cfg.prompt" rows="2" label="默认 Prompt（可选）"
                            placeholder='{"system": "…", "user": "将 `{text}` 翻译成{language}"}'
                            style="font-family:'Roboto Mono',monospace;font-size:13px" />
              </v-col>
            </v-row>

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

        <v-card>
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-connection</v-icon>连接测试
            <span class="text-caption text-medium-emphasis font-weight-regular ml-2">用当前配置试译一句话</span>
          </v-card-title>
          <v-card-text>
            <v-btn prepend-icon="mdi-lightning-bolt" :loading="testing" @click="testConn">测试连接</v-btn>
            <v-alert v-if="testResult?.ok" type="success" variant="tonal" class="mt-4">
              <b>连接正常</b> <span class="text-caption">（{{ testResult.ms }}ms）</span>
              <div class="text-body-2 mt-1">译文：{{ testResult.text }}</div>
            </v-alert>
            <v-alert v-else-if="testResult && !testResult.ok" type="error" variant="tonal" class="mt-4"
                     style="word-break:break-all">
              {{ testResult.error }}
            </v-alert>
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
                <tr><td class="text-medium-emphasis">Python</td><td style="font-family:'Roboto Mono',monospace">{{ info.python }}</td></tr>
                <tr><td class="text-medium-emphasis">书库目录</td><td style="word-break:break-all;font-size:12px">{{ info.books_dir }}</td></tr>
                <tr><td class="text-medium-emphasis">配置文件</td><td>config.json（项目根目录）</td></tr>
                <tr><td class="text-medium-emphasis">服务器时间</td><td style="font-family:'Roboto Mono',monospace">{{ info.time }}</td></tr>
              </tbody>
            </v-table>
          </v-card-text>
        </v-card>

        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
            <v-icon start color="primary">mdi-broom</v-icon>缓存清理
            <v-spacer />
            <span class="text-caption text-medium-emphasis font-weight-regular mr-2"
                  style="font-family:'Roboto Mono',monospace">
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
                <v-list-item-subtitle style="font-family:'Roboto Mono',monospace">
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
            WebUI 统一走 <b>OpenAI 兼容协议</b>：任何兼容接口（OpenAI / DeepSeek / 阿里百炼 /
            Ollama / one-api 中转站…）只需填写对应的 API Base 与 Key 即可。
            <br><br>
            命令行仍保留 Claude / Gemini / DeepL 等原生渠道支持（<code>--model claude</code> 等），
            详见 <code>docs/cmd.md</code>。
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>
