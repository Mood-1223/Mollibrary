<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api'
import { icons } from '../icons'
import { task, appState } from '../store'

const sched = ref({ enabled: false, start: '23:00', end: '07:00', auto_resume: true, has_task: false })
const form = ref({ start: '23:00', end: '07:00', enabled: false, auto_resume: true })
const busy = ref(false)
const saved = ref(false)

const st = computed(() => task.status)

const overnight = computed(() => form.value.start >= form.value.end)
const windowLen = computed(() => {
  const [sh, sm] = form.value.start.split(':').map(Number)
  const [eh, em] = form.value.end.split(':').map(Number)
  let mins = eh * 60 + em - (sh * 60 + sm)
  if (mins <= 0) mins += 24 * 60
  return `${Math.floor(mins / 60)} 小时 ${mins % 60 ? mins % 60 + ' 分' : ''}`.trim()
})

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
  // 本地每秒递减，每 15s 由轮询校正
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
  pollTimer = setInterval(load, 15000)
})
onBeforeUnmount(() => { clearInterval(timer); clearInterval(pollTimer) })

async function save() {
  busy.value = true; saved.value = false
  try {
    sched.value = await api.saveSchedule({
      enabled: form.value.enabled, start: form.value.start, end: form.value.end,
      auto_resume: form.value.auto_resume,
    })
    tickCountdown()
    saved.value = true
    setTimeout(() => (saved.value = false), 2500)
  } finally { busy.value = false }
}

async function bindCurrentTask() {
  const p = appState.lastPayload
  if (!p) { alert('还没有运行过任务，请先在「翻译任务」页启动一次（或至少选好书籍）'); return }
  busy.value = true
  try {
    sched.value = await api.saveSchedule({ task: { ...p, api_key: '' } })
    await load()
  } finally { busy.value = false }
}

async function bindSelectedBook() {
  if (!appState.selectedBook) { alert('请先在书库中选择一本书'); return }
  busy.value = true
  try {
    const base = appState.lastPayload || { provider: 'chatgptapi', language: 'zh-hans' }
    sched.value = await api.saveSchedule({
      task: { ...base, book: appState.selectedBook, only_filelist: appState.onlyFilelist || '', api_key: '' },
    })
    await load()
  } finally { busy.value = false }
}

function fmtIso(iso) {
  return iso ? iso.replace('T', ' ') : '—'
}
</script>

<template>
  <div class="grid-2" style="grid-template-columns: 1.2fr 1fr; align-items:start">
    <div class="col">
      <!-- 时间窗口 -->
      <div class="panel rise">
        <div class="panel-h">
          <span class="dot"></span> 每日运行窗口
          <span class="right">
            <span class="tag" :class="form.enabled ? 'tag-jade' : 'tag-dim'">
              <span class="lamp" :class="form.enabled ? 'lamp-run' : 'lamp-idle'" style="width:6px;height:6px"></span>
              {{ form.enabled ? '已启用' : '未启用' }}
            </span>
          </span>
        </div>
        <div class="panel-b">
          <div class="window-card panel" style="border-style:dashed;background:var(--bg-1)">
            <div class="muted" style="font-size:11.5px;letter-spacing:3px;margin-bottom:16px">每天自动开工 · 收工</div>
            <div class="window-times">
              <input type="time" v-model="form.start" />
              <span class="arrow">⟶</span>
              <input type="time" v-model="form.end" />
            </div>
            <div v-if="overnight" class="overnight">
              <span v-html="icons.moon" style="width:14px;height:14px"></span>
              跨天窗口：当天 {{ form.start }} 开始，次日 {{ form.end }} 结束
            </div>
            <div class="muted" style="font-size:12px;margin-top:12px">
              窗口时长 ≈ <b class="num" style="color:var(--amber)">{{ windowLen }}</b>
            </div>
          </div>

          <div class="col mt" style="gap:12px">
            <label class="row" style="justify-content:space-between;cursor:pointer">
              <div>
                <div style="font-weight:600;font-size:13.5px">启用定时计划</div>
                <div class="hint">到开始时间自动启动任务；到结束时间自动停止（进度已保存）</div>
              </div>
              <span class="switch"><input type="checkbox" v-model="form.enabled" /><span class="track"></span><span class="knob"></span></span>
            </label>
            <label class="row" style="justify-content:space-between;cursor:pointer">
              <div>
                <div style="font-weight:600;font-size:13.5px">跨天自动续译</div>
                <div class="hint">第二天进入窗口时从断点继续（<code>--resume</code>），直到整本译完</div>
              </div>
              <span class="switch"><input type="checkbox" v-model="form.auto_resume" /><span class="track"></span><span class="knob"></span></span>
            </label>
            <button class="btn btn-primary" style="justify-content:center" :disabled="busy" @click="save">
              <span v-html="saved ? icons.check : icons.clock"></span>
              {{ saved ? '已保存' : '保存计划' }}
            </button>
          </div>
        </div>
      </div>

      <!-- 绑定任务 -->
      <div class="panel rise" style="animation-delay:80ms">
        <div class="panel-h"><span class="dot"></span> 计划绑定的任务</div>
        <div class="panel-b">
          <div class="kv">
            <span class="k">当前绑定</span>
            <span class="v">{{ sched.task_book || '（未绑定 —— 不会自动启动）' }}</span>
          </div>
          <div class="row mt">
            <button class="btn" :disabled="busy" @click="bindSelectedBook">
              <span v-html="icons.book"></span> 绑定书库选中的书
            </button>
            <button class="btn" :disabled="busy || !appState.lastPayload" @click="bindCurrentTask">
              <span v-html="icons.refresh"></span> 绑定上次的任务配置
            </button>
          </div>
          <div class="hint mt">绑定时使用「模型设置」页保存的默认密钥；任务参数沿用最近一次手动运行的配置。</div>
        </div>
      </div>
    </div>

    <div class="col">
      <!-- 倒计时 -->
      <div class="panel rise" style="animation-delay:40ms">
        <div class="panel-h">
          <span class="lamp" :class="sched.in_window && sched.enabled ? 'lamp-run' : 'lamp-idle'"></span>
          {{ sched.in_window && sched.enabled ? '正处于运行窗口' : '窗口外 · 待命' }}
        </div>
        <div class="panel-b" style="text-align:center;padding:26px 18px">
          <div class="countdown">
            <span class="cd-label">{{ sched.next_action === 'start' ? '距自动开工还有' : '距自动收工还有' }}</span>
            {{ cd.h }}<span class="muted">:</span>{{ cd.m }}<span class="muted">:</span>{{ cd.s }}
          </div>
          <div class="muted" style="font-size:12px;margin-top:14px">
            预计 {{ sched.next_action === 'start' ? '开始' : '停止' }}于
            <b class="num" style="color:var(--ink-2)">{{ fmtIso(sched.next_at) }}</b>
          </div>
          <div v-if="st.state === 'running'" class="mt">
            <div class="progress-track thin">
              <div class="progress-fill running" :style="{ width: (st.pct ?? 0) + '%' }"></div>
            </div>
            <div class="muted num" style="font-size:11.5px;margin-top:6px">
              进行中：{{ st.done }} / {{ st.total ?? '—' }} 段（{{ st.pct?.toFixed(1) ?? '—' }}%）
            </div>
          </div>
        </div>
      </div>

      <!-- 调度日志 -->
      <div class="panel rise" style="animation-delay:100ms">
        <div class="panel-h"><span class="dot"></span> 调度日志</div>
        <div class="panel-b" style="max-height:340px;overflow-y:auto">
          <div v-if="!sched.events?.length" class="muted" style="text-align:center;padding:16px">暂无记录</div>
          <div v-for="(e, i) in [...sched.events].reverse()" :key="i"
               style="font-family:var(--mono);font-size:11.5px;color:var(--ink-2);padding:5px 0;border-bottom:1px dashed var(--line)">
            {{ e }}
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
