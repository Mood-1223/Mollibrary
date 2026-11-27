<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'

const languages = ref([])
const langItems = computed(() => languages.value.map((l) => ({ code: l.code, label: `${l.code} · ${l.name}` })))
const info = ref({})
const cfg = reactive({ model_name: '', api_key: '', api_base: '', language: 'zh-hans', temperature: 1.0, prompt: '' })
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

    <v-row>
      <v-col cols="12" lg="7">
        <v-card class="mb-4">
          <v-card-title class="text-subtitle-1 font-weight-bold">
            <v-icon start color="primary">mdi-tune-variant</v-icon>默认模型配置
            <v-chip size="x-small" variant="tonal" color="primary" class="ml-2">OpenAI 兼容</v-chip>
          </v-card-title>
          <v-card-subtitle class="pt-2">写入项目根目录 config.json，命令行同样生效</v-card-subtitle>
          <v-card-text>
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
