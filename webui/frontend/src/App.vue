<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useTheme } from 'vuetify'
import { task, startTaskStream, hydrateLogs } from './store'
import { docTask } from './docstore'

const route = useRoute()
const router = useRouter()
const theme = useTheme()

const NAV = [
  { to: '/', name: 'bookshelf', label: '书库', icon: 'mdi-bookshelf' },
  { to: '/task', name: 'task', label: '翻译任务', icon: 'mdi-translate' },
  { to: '/schedule', name: 'schedule', label: '定时计划', icon: 'mdi-clock-outline' },
  { to: '/settings', name: 'settings', label: '模型设置', icon: 'mdi-cog-outline' },
  { to: '/docs', name: 'docs', label: '文档处理', icon: 'mdi-file-pdf-box' },
]

const st = computed(() => task.status)
// 文档处理任务状态（只读展示；SSE 由 DocumentProcessing.vue 自己开合，不在此启动）
const dst = computed(() => docTask.status)
const dstPct = computed(() => {
  const v = Number(dst.value.pct)
  return Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : null
})
const stateMeta = computed(() => ({
  running: { color: 'success', text: '翻译进行中', pulse: true },
  stopping: { color: 'warning', text: '正在停止…', pulse: true },
  completed: { color: 'info', text: '任务已完成', pulse: false },
  failed: { color: 'error', text: '任务异常退出', pulse: false },
  idle: { color: 'grey', text: '空闲', pulse: false },
}[st.value.state] || { color: 'grey', text: st.value.state, pulse: false }))

function toggleTheme() {
  const next = theme.global.current.value.dark ? 'light' : 'dark'
  theme.global.name.value = next
  localStorage.setItem('molly-theme', next)
}

const now = ref(new Date())
setInterval(() => (now.value = new Date()), 1000)
const clockStr = computed(() => {
  const d = now.value, p = (x) => String(x).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
})

onMounted(async () => {
  startTaskStream()
  await hydrateLogs()
})
</script>

<template>
  <v-app>
    <!-- 左侧导航抽屉 -->
    <v-navigation-drawer permanent width="244" :mobile-breakpoint="null">
      <div class="pa-5 pb-4">
        <div class="d-flex align-center ga-3">
          <div
            class="d-flex align-center justify-center rounded-lg bg-primary"
            style="width:40px;height:40px;font-size:22px;font-weight:700;color:#fff;font-family:'Noto Sans SC',serif"
          >译</div>
          <div>
            <div style="font-size:19px;font-weight:700;letter-spacing:1px;line-height:1.2">Mollibrary</div>
            <div class="text-caption text-medium-emphasis" style="letter-spacing:2px">莫莉的译书房</div>
          </div>
        </div>
      </div>

      <v-divider />

      <v-list nav class="pa-2" density="comfortable">
        <v-list-item
          v-for="n in NAV" :key="n.name"
          :to="n.to" :value="n.name"
          :prepend-icon="n.icon"
          :title="n.label"
          :active="route.name === n.name"
          rounded="lg"
          class="mb-1"
        >
          <template v-if="n.name === 'task' && st.state === 'running' && st.pct != null" #append>
            <v-chip size="x-small" color="success" variant="flat" class="num">
              {{ st.pct.toFixed(0) }}%
            </v-chip>
          </template>
          <template v-else-if="n.name === 'docs' && dst.state === 'running' && dstPct != null" #append>
            <v-chip size="x-small" color="primary" variant="flat" class="num">
              {{ dstPct.toFixed(0) }}%
            </v-chip>
          </template>
        </v-list-item>
      </v-list>

      <template #append>
        <v-divider />
        <div class="pa-4">
          <div class="d-flex align-center ga-2 mb-2">
            <v-icon :color="stateMeta.color" size="11" :class="{ 'pulse-dot': stateMeta.pulse }">mdi-circle</v-icon>
            <span class="text-body-2 text-medium-emphasis">{{ stateMeta.text }}</span>
          </div>
          <v-progress-linear
            v-if="st.state === 'running' && st.pct != null"
            :model-value="st.pct" color="success" height="5" rounded class="mb-2"
          />
          <div class="d-flex align-center ga-2 text-caption text-medium-emphasis">
            <v-icon size="14">mdi-clock-time-four-outline</v-icon>
            <span style="font-family:'Roboto Mono',monospace">{{ clockStr }}</span>
          </div>
        </div>
      </template>
    </v-navigation-drawer>

    <!-- 顶栏 -->
    <v-app-bar flat density="comfortable" style="border-bottom:1px solid rgba(var(--v-border-color), var(--v-border-opacity))">
      <v-app-bar-title class="text-h6" style="font-weight:700">
        {{ route.meta.title }}
        <span class="text-body-2 text-medium-emphasis font-weight-regular ml-3">{{ route.meta.sub }}</span>
      </v-app-bar-title>
      <v-spacer />
      <v-chip size="small" variant="tonal" :color="task.connected ? 'success' : 'error'" class="mr-3">
        <v-icon start size="14">{{ task.connected ? 'mdi-lan-connect' : 'mdi-lan-disconnect' }}</v-icon>
        {{ task.connected ? '已连接后端' : '连接断开' }}
      </v-chip>
      <v-btn :icon="theme.global.current.value.dark ? 'mdi-weather-sunny' : 'mdi-weather-night'" @click="toggleTheme" />
    </v-app-bar>

    <!-- 主内容 -->
    <v-main>
      <v-container fluid class="pa-6" style="max-width:1500px">
        <router-view v-slot="{ Component }">
          <transition name="view" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </v-container>
    </v-main>

  </v-app>
</template>

<style scoped>
.pulse-dot { animation: pdot 1.4s ease-in-out infinite; }
@keyframes pdot { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
</style>
