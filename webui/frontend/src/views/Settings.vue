<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { icons } from '../icons'

const providers = ref([])
const languages = ref([])
const info = ref({})
const cfg = reactive({ model: 'chatgptapi', model_name: '', api_key: '', api_base: '', language: 'zh-hans', temperature: 1.0, prompt: '' })
const showKey = ref(false)
const busy = ref(false)
const msg = ref({ type: '', text: '' })

const testing = ref(false)
const testResult = ref(null)

async function load() {
  const i = await api.info()
  providers.value = i.providers
  info.value = i
  languages.value = await api.languages()
  Object.assign(cfg, await api.config())
}

async function save() {
  busy.value = true
  msg.value = { type: '', text: '' }
  try {
    await api.saveConfig({ ...cfg })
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
      provider: cfg.model, api_key: cfg.api_key, api_base: cfg.api_base,
      model_name: cfg.model_name, language: cfg.language,
    })
  } catch (e) {
    testResult.value = { ok: false, error: e.message }
  } finally { testing.value = false }
}

const provider = ref(null)
function pickProvider(id) {
  cfg.model = id
  provider.value = providers.value.find((p) => p.id === id)
  if (provider.value?.suggests?.length && !cfg.model_name) cfg.model_name = provider.value.suggests[0]
}

onMounted(load)
</script>

<template>
  <div class="grid-2" style="grid-template-columns: 1.35fr 1fr; align-items:start">
    <div class="col">
      <div class="panel rise">
        <div class="panel-h"><span class="dot"></span> 默认模型配置 <small>写入项目根目录 config.json，CLI 同样生效</small></div>
        <div class="panel-b col">
          <div class="field">
            <label>模型供应商</label>
            <div class="provider-grid">
              <div v-for="p in providers" :key="p.id"
                   class="provider-chip" :class="{ on: cfg.model === p.id }" @click="pickProvider(p.id)">
                <div class="nm">{{ p.name }}</div>
                <div class="id">{{ p.id }}</div>
              </div>
            </div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label>模型名称 <span class="opt">model_name</span></label>
              <input v-model="cfg.model_name" class="input" list="cfg-models" placeholder="如 gpt-4o-mini / qwen-plus" />
              <datalist id="cfg-models">
                <option v-for="s in (providers.find((p) => p.id === cfg.model)?.suggests || [])" :key="s" :value="s" />
              </datalist>
            </div>
            <div class="field">
              <label>默认目标语言</label>
              <select v-model="cfg.language" class="input">
                <option v-for="l in languages" :key="l.code" :value="l.code">{{ l.code }} · {{ l.name }}</option>
              </select>
            </div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label>API Key</label>
              <div class="input-wrap">
                <input v-model="cfg.api_key" class="input" :type="showKey ? 'text' : 'password'" placeholder="sk-…" />
                <button class="eye" type="button" @click="showKey = !showKey" v-html="showKey ? icons.eyeOff : icons.eye"></button>
              </div>
              <div class="hint"><code>****</code> 掩码 = 保持现有密钥不变；留空 = 删除</div>
            </div>
            <div class="field">
              <label>API Base <span class="opt">api_base</span></label>
              <input v-model="cfg.api_base" class="input" placeholder="https://api.openai.com/v1" />
            </div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label>Temperature <span class="num">{{ cfg.temperature }}</span></label>
              <input type="range" v-model.number="cfg.temperature" min="0" max="2" step="0.1" style="accent-color:var(--amber)" />
            </div>
            <div class="field">
              <label>默认 Prompt <span class="opt">（可选）</span></label>
              <textarea v-model="cfg.prompt" class="input" rows="2"
                        placeholder='{"system": "…", "user": "将 `{text}` 翻译成{language}"}'></textarea>
            </div>
          </div>

          <div class="row" style="justify-content:flex-end;gap:10px">
            <button v-if="msg.text" class="hint" :style="{ color: msg.type === 'ok' ? 'var(--jade)' : 'var(--verm)' }">
              {{ msg.text }}
            </button>
            <button class="btn btn-primary" :disabled="busy" @click="save">
              <span v-html="icons.check"></span> 保存默认配置
            </button>
          </div>
        </div>
      </div>

      <div class="panel rise" style="animation-delay:80ms">
        <div class="panel-h"><span class="dot"></span> 连接测试 <small>用当前配置试译一句话</small></div>
        <div class="panel-b">
          <button class="btn" :disabled="testing" @click="testConn">
            <span v-html="icons.zap"></span> {{ testing ? '正在请求接口…' : '测试连接' }}
          </button>
          <div v-if="testResult" class="mt">
            <div v-if="testResult.ok" class="banner banner-ok" style="padding:12px 16px">
              <span>✓</span>
              <div style="flex:1">
                <div style="font-weight:700;font-size:13.5px">连接正常 <span class="num muted" style="font-size:11px">（{{ testResult.ms }}ms）</span></div>
                <div style="font-size:12.5px;color:var(--ink-2);margin-top:3px">译文：{{ testResult.text }}</div>
              </div>
            </div>
            <div v-else class="banner banner-err" style="padding:12px 16px">
              <span>✗</span>
              <div style="font-size:12.5px;word-break:break-all">{{ testResult.error }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="col">
      <div class="panel rise" style="animation-delay:50ms">
        <div class="panel-h"><span class="dot"></span> 环境信息</div>
        <div class="panel-b">
          <div class="kv"><span class="k">WebUI 版本</span><span class="v">{{ info.version }}</span></div>
          <div class="kv"><span class="k">Python</span><span class="v">{{ info.python }}</span></div>
          <div class="kv"><span class="k">书库目录</span><span class="v">{{ info.books_dir }}</span></div>
          <div class="kv"><span class="k">配置文件</span><span class="v">config.json（项目根目录）</span></div>
          <div class="kv"><span class="k">服务器时间</span><span class="v">{{ info.time }}</span></div>
        </div>
      </div>

      <div class="panel rise" style="animation-delay:110ms">
        <div class="panel-h"><span class="dot"></span> 供应商与密钥字段对照</div>
        <div class="panel-b" style="font-size:12px">
          <div class="kv" v-for="p in providers" :key="p.id">
            <span class="k">{{ p.id }}</span>
            <span class="v">{{ p.key_arg || '无需密钥' }}</span>
          </div>
          <div class="hint mt">
            WebUI 会把密钥映射到对应 CLI 参数（<code>--openai_key</code> / <code>--claude_key</code> / <code>--gemini_key</code> …），
            与 <code>python make_book.py</code> 完全一致。
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
