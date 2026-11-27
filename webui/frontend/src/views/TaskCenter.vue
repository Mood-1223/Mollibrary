<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { icons } from '../icons'
import { task, appState, hydrateLogs, fmtDuration } from '../store'

const router = useRouter()

const providers = ref([])
const languages = ref([])
const cfg = ref({})
const busy = ref(false)
const err = ref('')
const showKey = ref(false)
const saveAsDefault = ref(true)
const resume = ref(null) // null = 自动

const form = reactive({
  provider: 'chatgptapi',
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
const provider = computed(() => providers.value.find((p) => p.id === form.provider) || {})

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

const logBox = ref(null)
const autoScroll = ref(true)
watch(() => task.logs.length, async () => {
  if (!autoScroll.value) return
  await nextTick()
  if (logBox.value) logBox.value.scrollTop = logBox.value.scrollHeight
})

function langName(code) {
  const l = languages.value.find((x) => x.code === code)
  return l ? `${code} · ${l.name}` : code
}

function pickProvider(id) {
  form.provider = id
  const p = providers.value.find((x) => x.id === id)
  if (p?.suggests?.length && !form.model_name) form.model_name = p.suggests[0]
}

async function loadAll() {
  const info = await api.info()
  providers.value = info.providers
  languages.value = await api.languages()
  cfg.value = await api.config()
  // 用默认配置预填表单
  form.provider = cfg.value.model || 'chatgptapi'
  form.model_name = cfg.value.model_name || ''
  form.api_base = cfg.value.api_base || ''
  form.api_key = cfg.value.api_key || '' // 掩码值，后端会回落真实 key
  form.language = cfg.value.language || 'zh-hans'
  if (cfg.value.temperature != null) form.temperature = cfg.value.temperature
}

function buildPayload() {
  return {
    book: appState.selectedBook,
    provider: form.provider,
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
        model: form.provider, model_name: form.model_name, api_key: form.api_key,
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
  if (!confirm('停止后进度将保存为断点，之后可用「续译」继续。确认停止？')) return
  busy.value = true
  try { await api.stopTask() } finally { busy.value = false }
}

const outputName = computed(() => {
  if (!st.value.book) return ''
  return st.value.book.replace(/\.[^.]+$/, '') + '_bilingual.epub'
})

onMounted(loadAll)
</script>

<template>
  <div class="col">
    <!-- 错误提示 -->
    <div v-if="err" class="banner banner-err">
      <span style="font-size:20px">⚠</span>
      <div>
        <div class="big">启动失败</div>
        <div class="muted" style="font-size:12.5px">{{ err }}</div>
      </div>
    </div>

    <!-- ============ 空闲：配置表单 ============ -->
    <template v-if="!running && st.state !== 'completed' && st.state !== 'failed'">
      <div class="grid-2" style="grid-template-columns: 1.35fr 1fr; align-items:start">
        <div class="col">
          <!-- 书籍 -->
          <div class="panel rise">
            <div class="panel-h"><span class="dot"></span> 待翻译书籍</div>
            <div class="panel-b row" style="justify-content:space-between">
              <div class="row">
                <span v-html="icons.fileText" style="width:26px;height:26px;color:var(--sky)"></span>
                <div>
                  <div style="font-family:var(--serif);font-weight:700;font-size:16px">
                    {{ appState.selectedBook || '（未选择）' }}
                  </div>
                  <div class="hint">
                    <template v-if="appState.onlyFilelist">仅翻译勾选章节：{{ appState.onlyFilelist }}</template>
                    <template v-else-if="appState.selectedToc?.paragraphs">全书 {{ appState.selectedToc.paragraphs }} 段</template>
                    <template v-else>去书库选择一本书</template>
                  </div>
                </div>
              </div>
              <button class="btn btn-ghost" @click="router.push('/')">
                <span v-html="icons.book"></span> 重选
              </button>
            </div>
          </div>

          <!-- 模型 -->
          <div class="panel rise" style="animation-delay:60ms">
            <div class="panel-h"><span class="dot"></span> 模型与接口</div>
            <div class="panel-b col">
              <div class="field">
                <label>模型供应商</label>
                <div class="provider-grid">
                  <div v-for="p in providers" :key="p.id"
                       class="provider-chip" :class="{ on: form.provider === p.id }"
                       @click="pickProvider(p.id)">
                    <div class="nm">{{ p.name }}</div>
                    <div class="id">{{ p.id }}</div>
                  </div>
                </div>
                <div v-if="provider.note" class="hint">{{ provider.note }}</div>
              </div>

              <div class="grid-2">
                <div class="field">
                  <label>模型名称 <span class="opt">（model_name）</span></label>
                  <input v-model="form.model_name" class="input" list="model-suggest"
                         placeholder="如 gpt-4o-mini / qwen-plus" />
                  <datalist id="model-suggest">
                    <option v-for="s in provider.suggests || []" :key="s" :value="s" />
                  </datalist>
                </div>
                <div class="field">
                  <label>目标语言</label>
                  <select v-model="form.language" class="input">
                    <option v-for="l in languages" :key="l.code" :value="l.code">
                      {{ l.code }} · {{ l.name }}
                    </option>
                  </select>
                </div>
              </div>

              <div class="grid-2">
                <div class="field">
                  <label>API Key</label>
                  <div class="input-wrap">
                    <input v-model="form.api_key" class="input"
                           :type="showKey ? 'text' : 'password'" placeholder="sk-…" />
                    <button class="eye" @click="showKey = !showKey" type="button"
                            v-html="showKey ? icons.eyeOff : icons.eye"></button>
                  </div>
                  <div class="hint">显示 <code>****</code> 表示沿用已保存的密钥；留空则清除</div>
                </div>
                <div class="field">
                  <label>API Base <span class="opt">（第三方接口必填）</span></label>
                  <input v-model="form.api_base" class="input"
                         placeholder="https://api.openai.com/v1 或中转地址" />
                </div>
              </div>
            </div>
          </div>

          <!-- 高级 -->
          <div class="panel rise" style="animation-delay:120ms">
            <div class="panel-b">
              <details class="collapse" style="border-top:none;margin-top:0;padding-top:0">
                <summary>高级选项</summary>
                <div class="inner">
                  <div class="grid-3">
                    <div class="field">
                      <label>Temperature <span class="num">{{ form.temperature }}</span></label>
                      <input type="range" v-model.number="form.temperature" min="0" max="2" step="0.1"
                             style="accent-color:var(--amber)" />
                    </div>
                    <div class="field">
                      <label>翻译标签</label>
                      <input v-model="form.translate_tags" class="input" placeholder="p 或 p,blockquote" />
                    </div>
                    <div class="field">
                      <label>代理 <span class="opt">（可选）</span></label>
                      <input v-model="form.proxy" class="input" placeholder="http://127.0.0.1:7890" />
                    </div>
                  </div>
                  <div class="row" style="gap:26px">
                    <label class="row" style="gap:9px;cursor:pointer">
                      <span class="switch"><input type="checkbox" v-model="form.single_translate" /><span class="track"></span><span class="knob"></span></span>
                      仅译文（不保留双语）
                    </label>
                    <label class="row" style="gap:9px;cursor:pointer">
                      <span class="switch"><input type="checkbox" v-model="form.use_context" /><span class="track"></span><span class="knob"></span></span>
                      上下文记忆（叙事更连贯）
                    </label>
                    <label class="row" style="gap:9px;cursor:pointer">
                      <span class="switch"><input type="checkbox" v-model="form.test" /><span class="track"></span><span class="knob"></span></span>
                      测试模式
                    </label>
                    <div v-if="form.test" class="field" style="flex-direction:row;align-items:center;gap:8px">
                      <label style="font-size:12px">前</label>
                      <input v-model.number="form.test_num" type="number" class="input" style="width:70px" />
                      <label style="font-size:12px">段</label>
                    </div>
                  </div>
                  <div class="field">
                    <label>译文样式 <span class="opt">（CSS，如 color:#808080;font-style:italic）</span></label>
                    <input v-model="form.translation_style" class="input" placeholder="留空 = 默认样式" />
                  </div>
                  <div class="field">
                    <label>自定义 Prompt <span class="opt">（须含 {text} 与 {language}）</span></label>
                    <textarea v-model="form.prompt" class="input" rows="3"
                              placeholder='{"system": "你是专业译者", "user": "将 `{text}` 翻译成{language}"}'></textarea>
                  </div>
                </div>
              </details>
            </div>
          </div>
        </div>

        <!-- 右：启动控制 -->
        <div class="col">
          <div class="panel rise" style="animation-delay:90ms">
            <div class="panel-h"><span class="dot"></span> 启动控制</div>
            <div class="panel-b col">
              <div class="field">
                <label>断点续译</label>
                <select v-model="resume" class="input">
                  <option :value="null">自动（有进度则续译）</option>
                  <option :value="true">强制续译 --resume</option>
                  <option :value="false">从头开始（忽略已有进度）</option>
                </select>
              </div>
              <label class="row" style="gap:9px;cursor:pointer">
                <span class="switch"><input type="checkbox" v-model="saveAsDefault" /><span class="track"></span><span class="knob"></span></span>
                <span style="font-size:13px">同时保存为默认配置 <code class="muted" style="font-family:var(--mono)">config.json</code></span>
              </label>

              <div class="kv"><span class="k">供应商</span><span class="v">{{ provider.name || form.provider }}</span></div>
              <div class="kv"><span class="k">模型</span><span class="v">{{ form.model_name || '（默认）' }}</span></div>
              <div class="kv"><span class="k">语言</span><span class="v">{{ langName(form.language) }}</span></div>
              <div class="kv"><span class="k">输出</span><span class="v">{{ (appState.selectedBook || 'book').replace(/\.[^.]+$/, '') }}_bilingual.*</span></div>

              <button class="btn btn-primary btn-big" style="justify-content:center"
                      :disabled="busy || !appState.selectedBook" @click="start">
                <span v-html="icons.zap"></span>
                {{ busy ? '正在启动…' : '开始翻译' }}
              </button>
              <div v-if="!appState.selectedBook" class="hint" style="text-align:center">
                尚未选书 —— <router-link to="/" style="color:var(--amber)">去书库选择 →</router-link>
              </div>
            </div>
          </div>

          <div class="panel rise" style="animation-delay:150ms">
            <div class="panel-h"><span class="dot"></span> 运行机制说明</div>
            <div class="panel-b" style="font-size:12.5px;color:var(--ink-2);display:grid;gap:9px">
              <div class="row" style="align-items:flex-start;gap:10px">
                <span class="tag tag-jade" style="flex:none">断点</span>
                每 20 段自动保存进度；停止 / 崩溃 / 定时暂停后可一键续译
              </div>
              <div class="row" style="align-items:flex-start;gap:10px">
                <span class="tag tag-amber" style="flex:none">定时</span>
                可在「定时计划」设置运行窗口（如深夜 23:00–07:00），到点自动开工、收工
              </div>
              <div class="row" style="align-items:flex-start;gap:10px">
                <span class="tag tag-sky" style="flex:none">安全</span>
                API Key 经临时配置文件传给子进程，不会出现在命令行参数中
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- ============ 运行 / 结束：控制台 ============ -->
    <template v-else>
      <div class="grid-2" style="grid-template-columns: 360px minmax(0,1fr); align-items:start">
        <div class="col">
          <!-- 大进度 -->
          <div class="panel rise">
            <div class="panel-h">
              <span class="lamp" :class="{
                'lamp-run': st.state === 'running',
                'lamp-warn': st.state === 'stopping',
                'lamp-err': st.state === 'failed',
                'lamp-idle': st.state === 'completed',
              }"></span>
              {{ { running: '翻译进行中', stopping: '正在停止…', completed: '翻译完成', failed: '任务异常退出' }[st.state] }}
              <span class="right">
                <button v-if="st.state === 'running'" class="btn btn-danger" :disabled="busy" @click="stop">
                  <span v-html="icons.stop"></span> 停止
                </button>
              </span>
            </div>
            <div class="panel-b" style="text-align:center">
              <div class="big-pct">
                {{ dispPct.toFixed(1) }}<span class="unit">%</span>
              </div>
              <div class="progress-track mt" style="height:16px">
                <div class="progress-fill" :class="{ running: st.state === 'running' }"
                     :style="{ width: dispPct + '%' }"></div>
              </div>
              <div class="row mt" style="justify-content:space-between;font-size:12px;color:var(--ink-3)">
                <span class="num">{{ st.done }} / {{ st.total ?? '—' }} 段</span>
                <span>{{ st.resume_used ? '断点续译' : '全新翻译' }}</span>
              </div>

              <hr class="hr" />
              <div class="grid-3" style="gap:8px;text-align:center">
                <div>
                  <div class="num" style="font-size:19px;font-weight:700;color:var(--ink)">
                    {{ speed != null ? speed.toFixed(1) : '—' }}
                  </div>
                  <div class="muted" style="font-size:10.5px">段 / 分钟</div>
                </div>
                <div>
                  <div class="num" style="font-size:19px;font-weight:700;color:var(--ink)">{{ st.eta || '—' }}</div>
                  <div class="muted" style="font-size:10.5px">预计剩余</div>
                </div>
                <div>
                  <div class="num" style="font-size:19px;font-weight:700;color:var(--ink)">{{ elapsed }}</div>
                  <div class="muted" style="font-size:10.5px">已用时</div>
                </div>
              </div>

              <svg v-if="spark && st.state === 'running'" class="spark mt" width="100%" viewBox="0 0 220 44" preserveAspectRatio="none" style="height:44px">
                <path class="area" :d="spark.area" />
                <path :d="spark.line" />
              </svg>
            </div>
          </div>

          <!-- 完成 / 失败横幅 -->
          <div v-if="st.state === 'completed'" class="banner banner-ok rise">
            <span style="font-size:22px">✓</span>
            <div style="flex:1">
              <div class="big">译本已生成</div>
              <div class="muted" style="font-size:12px">{{ outputName }} · 用时 {{ elapsed }}</div>
            </div>
            <a class="btn btn-primary" :href="api.downloadUrl(outputName)">
              <span v-html="icons.download"></span> 下载
            </a>
          </div>
          <div v-else-if="st.state === 'failed'" class="banner banner-err rise">
            <span style="font-size:22px">✗</span>
            <div style="flex:1">
              <div class="big">任务退出（code {{ st.exit_code }}）</div>
              <div class="muted" style="font-size:12px">进度已保存，可调整配置后续译</div>
            </div>
            <button class="btn" @click="router.push('/task'); location.reload()">
              <span v-html="icons.refresh"></span> 重新配置
            </button>
          </div>
          <div v-else-if="st.state === 'idle' && st.done" class="panel rise" style="padding:14px 18px">
            <div class="row" style="justify-content:space-between">
              <div style="font-size:12.5px;color:var(--ink-2)">
                存在断点进度：<b class="num" style="color:var(--amber)">{{ st.done }}</b> 段
              </div>
              <button class="btn btn-primary" @click="router.go(0)">
                <span v-html="icons.play"></span> 继续 / 新任务
              </button>
            </div>
          </div>

          <!-- 任务信息 -->
          <div class="panel rise" style="animation-delay:60ms">
            <div class="panel-h"><span class="dot"></span> 任务信息</div>
            <div class="panel-b">
              <div class="kv"><span class="k">书籍</span><span class="v">{{ st.book || '—' }}</span></div>
              <div class="kv"><span class="k">进程</span><span class="v">PID {{ st.pid ?? '—' }}</span></div>
              <div class="kv"><span class="k">来源</span><span class="v">{{ st.started_by_scheduler ? '定时计划自动启动' : '手动启动' }}</span></div>
            </div>
          </div>
        </div>

        <!-- 日志终端 -->
        <div class="panel rise" style="animation-delay:90ms; height: calc(100vh - 170px); display:flex; flex-direction:column">
          <div class="panel-h">
            <span class="dot"></span> 实时日志
            <span class="right">
              <label class="row" style="gap:7px;font-size:12px;color:var(--ink-3);cursor:pointer">
                <span class="switch" style="width:34px;height:19px">
                  <input type="checkbox" v-model="autoScroll" />
                  <span class="track"></span>
                  <span class="knob" style="width:12px;height:12px"></span>
                </span>
                自动滚动
              </label>
              <button class="btn btn-ghost" style="padding:4px 10px;font-size:12px"
                      @click="task.logs = []">清空</button>
            </span>
          </div>
          <div class="terminal" ref="logBox" style="flex:1;border-radius:0 0 14px 14px">
            <div v-for="(l, i) in task.logs" :key="i" class="tl" :class="l.cls">{{ l.text }}</div>
            <span v-if="st.state === 'running'" class="cursor"></span>
            <div v-if="!task.logs.length" class="muted" style="padding:8px 0">等待输出…</div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
