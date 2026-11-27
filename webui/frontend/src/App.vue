<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { icons } from './icons'
import { task, startTaskStream, hydrateLogs } from './store'

const route = useRoute()

const NAV = [
  { to: '/', name: 'bookshelf', label: '书库', icon: 'book' },
  { to: '/task', name: 'task', label: '翻译任务', icon: 'play' },
  { to: '/schedule', name: 'schedule', label: '定时计划', icon: 'clock' },
  { to: '/settings', name: 'settings', label: '模型设置', icon: 'gear' },
]

const st = computed(() => task.status)
const stateMeta = computed(() => ({
  running: { lamp: 'lamp-run', text: '翻译进行中' },
  stopping: { lamp: 'lamp-warn', text: '正在停止…' },
  completed: { lamp: 'lamp-idle', text: '任务已完成' },
  failed: { lamp: 'lamp-err', text: '任务异常退出' },
  idle: { lamp: 'lamp-idle', text: '空闲' },
}[st.value.state] || { lamp: 'lamp-idle', text: st.value.state }))

const now = ref(new Date())
setInterval(() => (now.value = new Date()), 1000)
const clockStr = computed(() => {
  const d = now.value, p = (x) => String(x).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}`
})
const secStr = computed(() => String(now.value.getSeconds()).padStart(2, '0'))

onMounted(async () => {
  startTaskStream()
  await hydrateLogs()
})
</script>

<template>
  <div class="shell">
    <aside class="sidebar">
      <router-link to="/" class="brand" style="text-decoration:none;color:inherit">
        <div class="brand-mark">
          <span class="seal">译</span>
          <span class="txt">译书坊</span>
        </div>
        <div class="brand-sub">Bilingual Book Maker</div>
      </router-link>

      <router-link
        v-for="n in NAV" :key="n.name" :to="n.to"
        class="nav-item" :class="{ active: route.name === n.name }"
        style="text-decoration:none"
      >
        <span v-html="icons[n.icon]"></span>
        <span class="label">{{ n.label }}</span>
        <span v-if="n.name === 'task' && st.state === 'running' && st.pct != null" class="mini-pct num">
          {{ st.pct.toFixed(0) }}%
        </span>
      </router-link>

      <div class="sidebar-foot">
        <div class="row" style="gap:9px; margin-bottom:10px">
          <span class="lamp" :class="stateMeta.lamp"></span>
          <span style="font-size:12px;color:var(--ink-2)">{{ stateMeta.text }}</span>
        </div>
        <div v-if="st.state === 'running' && st.pct != null" class="progress-track thin" style="margin-bottom:10px">
          <div class="progress-fill running" :style="{ width: st.pct + '%' }"></div>
        </div>
        <div class="clock">
          <span v-html="icons.clock" style="width:15px;height:15px"></span>
          <span class="txt">{{ clockStr }}</span><span class="sec">:{{ secStr }}</span>
        </div>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <h1>{{ route.meta.title }}</h1>
        <span class="sub">{{ route.meta.sub }}</span>
        <span class="spacer"></span>
        <span class="conn-chip">
          <span class="lamp" :class="task.connected ? 'lamp-run' : 'lamp-err'"></span>
          {{ task.connected ? '已连接后端' : '连接断开' }}
        </span>
      </header>

      <main class="content">
        <router-view v-slot="{ Component }">
          <transition name="view" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </main>
    </div>
  </div>
</template>
