<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useTheme } from 'vuetify'
import { task, startTaskStream, hydrateLogs, notify } from './store'
import { docTask } from './docstore'

const route = useRoute()
const theme = useTheme()

const NAV = [
  { to: '/', name: 'bookshelf', label: '书库', icon: 'mdi-bookshelf' },
  { to: '/task', name: 'task', label: '翻译任务', icon: 'mdi-translate' },
  { to: '/schedule', name: 'schedule', label: '定时计划', icon: 'mdi-clock-outline' },
  { to: '/settings', name: 'settings', label: '模型设置', icon: 'mdi-cog-outline' },
  { to: '/docs', name: 'docs', label: '文档处理', icon: 'mdi-file-pdf-box' },
]

// ---- 紧凑导航：窄视口默认收成 76px 图标栏，可一键展开（记忆到 localStorage） ----
const RAIL_KEY = 'molly-rail'
const savedRail = localStorage.getItem(RAIL_KEY)
const rail = ref(savedRail != null ? savedRail === '1' : window.innerWidth < 1280)
function toggleRail() {
  rail.value = !rail.value
  localStorage.setItem(RAIL_KEY, rail.value ? '1' : '0')
}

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
const clockTimer = setInterval(() => (now.value = new Date()), 1000)
onBeforeUnmount(() => clearInterval(clockTimer))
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
    <!-- 左侧导航：紧凑图标栏 ⇄ 展开抽屉 -->
    <v-navigation-drawer
      :rail="rail"
      :width="232"
      rail-width="76"
      permanent
      :mobile-breakpoint="0"
      class="nav-drawer"
    >
      <!-- 品牌 -->
      <div class="d-flex align-center pa-4" style="min-height:64px">
        <div
          class="d-flex align-center justify-center brand-seal"
          style="width:40px;height:40px;font-size:21px;font-weight:900;flex:none"
        >译</div>
        <div v-if="!rail" class="ml-3" style="min-width:0">
          <div class="brand-name">Mollibrary</div>
          <div class="brand-sub">莫莉的译书房</div>
        </div>
        <v-spacer />
        <v-btn
          v-if="!rail" icon size="small" variant="text"
          :icon="rail ? 'mdi-chevron-right' : 'mdi-chevron-left'"
          aria-label="收起导航"
          @click="toggleRail"
        />
      </div>

      <v-divider />

      <v-list nav density="comfortable" class="nav-list px-2 pt-3">
        <div v-if="!rail" class="nav-caption px-4 pb-2">工作台</div>
        <v-list-item
          v-for="n in NAV" :key="n.name"
          :to="n.to" :value="n.name"
          :prepend-icon="n.icon"
          :title="rail ? undefined : n.label"
          :active="route.name === n.name"
          rounded="lg"
          class="mb-1 nav-item"
          :data-test="`nav-${n.name}`"
        >
          <v-tooltip v-if="rail" activator="parent" :text="n.label" location="end" />
          <template v-if="!rail && n.name === 'task' && st.state === 'running' && st.pct != null" #append>
            <v-chip size="x-small" color="success" variant="flat" class="num">
              {{ st.pct.toFixed(0) }}%
            </v-chip>
          </template>
          <template v-else-if="!rail && n.name === 'task' && st.state === 'failed'" #append>
            <v-chip size="x-small" color="error" variant="flat">!</v-chip>
          </template>
          <template v-else-if="!rail && n.name === 'docs' && dst.state === 'running' && dstPct != null" #append>
            <v-chip size="x-small" color="primary" variant="flat" class="num">
              {{ dstPct.toFixed(0) }}%
            </v-chip>
          </template>
          <!-- 收起状态：进度/异常以小圆点呈现 -->
          <template v-else-if="rail" #append>
            <span
              v-if="(n.name === 'task' && (st.state === 'running' || st.state === 'failed'))
                    || (n.name === 'docs' && dst.state === 'running')"
              class="rail-dot"
              :class="{ 'pulse-dot': st.state === 'running' || dst.state === 'running' }"
              :style="{ background: st.state === 'failed' && n.name === 'task' ? 'rgb(var(--v-theme-error))' : 'rgb(var(--v-theme-success))' }"
            />
          </template>
        </v-list-item>
      </v-list>

      <!-- 展开时提供第二个收起入口，收起时可以展开 -->
      <template #append>
        <v-divider />
        <div class="pa-3" :class="rail ? 'text-center' : ''">
          <template v-if="!rail">
            <div class="d-flex align-center ga-2 mb-2">
              <v-icon :color="stateMeta.color" size="11" :class="{ 'pulse-dot': stateMeta.pulse }">mdi-circle</v-icon>
              <span class="text-body-2 status-text">{{ stateMeta.text }}</span>
            </div>
            <v-progress-linear
              v-if="st.state === 'running' && st.pct != null"
              :model-value="st.pct" color="success" height="5" rounded class="mb-2"
            />
            <div class="d-flex align-center ga-2 text-caption status-text">
              <v-icon size="14">mdi-clock-time-four-outline</v-icon>
              <span class="mono">{{ clockStr }}</span>
              <v-spacer />
              <v-btn icon="mdi-chevron-left" size="x-small" variant="text"
                     aria-label="收起导航" @click="toggleRail" />
            </div>
          </template>
          <template v-else>
            <div class="d-flex flex-column align-center ga-2 py-1">
              <v-icon :color="stateMeta.color" size="11" :class="{ 'pulse-dot': stateMeta.pulse }">
                mdi-circle
              </v-icon>
              <v-btn icon size="small" variant="text" aria-label="展开导航" @click="toggleRail">
                <v-icon size="18">mdi-chevron-right</v-icon>
                <v-tooltip activator="parent" :text="`${stateMeta.text} · ${clockStr}`" location="end" />
              </v-btn>
            </div>
          </template>
        </div>
      </template>
    </v-navigation-drawer>

    <!-- 顶栏：左 = 展开入口（收起时）＋当前页；右 = 连接状态 / 主题 -->
    <v-app-bar flat class="top-bar" density="comfortable">
      <v-btn v-if="rail" icon="mdi-menu" variant="text" aria-label="展开导航" @click="toggleRail" />
      <div class="d-flex align-baseline ga-3 ml-1" style="min-width:0">
        <span class="bar-title sec-serif">{{ route.meta.title }}</span>
        <span class="bar-sub">{{ route.meta.sub }}</span>
      </div>
      <v-spacer />
      <v-chip size="small" variant="tonal" :color="task.connected ? 'success' : 'error'" class="mr-2 mr-sm-4">
        <v-icon start size="14">{{ task.connected ? 'mdi-lan-connect' : 'mdi-lan-disconnect' }}</v-icon>
        <span class="d-none d-sm-inline">{{ task.connected ? '已连接后端' : '连接断开' }}</span>
      </v-chip>
      <v-btn
        :icon="theme.global.current.value.dark ? 'mdi-weather-sunny' : 'mdi-weather-night'"
        aria-label="切换深浅主题" @click="toggleTheme"
      />
    </v-app-bar>

    <!-- 主内容 -->
    <v-main>
      <v-container fluid class="page-container">
        <router-view v-slot="{ Component }">
          <transition name="view" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </v-container>
    </v-main>

    <!-- 全局轻提示（store.js 的 toast() 往这里发） -->
    <v-snackbar v-model="notify.show" :color="notify.color" timeout="4000" location="bottom right" closable>
      <span style="white-space:pre-wrap">{{ notify.text }}</span>
    </v-snackbar>

  </v-app>
</template>

<style scoped>
.brand-seal {
  background: rgb(var(--v-theme-primary));
  color: rgb(var(--v-theme-on-primary));
  border-radius: 12px;
  font-family: var(--font-display);
  box-shadow: 0 6px 14px -8px rgba(0, 0, 0, 0.5);
  flex: none;
}
.brand-name {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: 0.02em;
}
.brand-sub {
  font-size: 11px;
  letter-spacing: 0.24em;
  color: var(--ink-soft);
}
.nav-drawer {
  border-right: 1px solid var(--line) !important;
  background: var(--paper) !important;
}
.nav-caption {
  font-size: 11px;
  letter-spacing: 0.3em;
  color: var(--ink-soft);
}
.nav-item {
  min-height: 42px;
  color: var(--ink);
}
.nav-item :deep(.v-list-item__prepend .v-icon) { opacity: 0.75; }
.nav-item.v-list-item--active {
  color: var(--accent-ink);
  background: var(--accent-soft);
}
.nav-item.v-list-item--active :deep(.v-list-item__prepend .v-icon) { opacity: 1; color: inherit; }
.status-text { color: var(--ink-soft); }
.rail-dot {
  position: absolute;
  top: 8px;
  right: 8px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.top-bar {
  background: var(--paper) !important;
  border-bottom: 1px solid var(--line);
}
.bar-title {
  font-size: 18px;
  font-weight: 700;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.bar-sub {
  font-size: 12.5px;
  color: var(--ink-soft);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
@media (max-width: 760px) {
  .bar-sub { display: none; }
}
.page-container {
  max-width: 1500px;
  padding: 20px 22px 48px !important;
}
/* 页面衬线大标题字形墨迹约 1.3~1.43em，全局默认行高 1.15 会在下缘裁掉约 4px；normal 随字体度量恒不裁 */
.page-container :deep(.page-head .page-title) { line-height: normal; }
/* 折叠 rail（76px）：prepend 为文字预留的 32px 间隙在无字模式下把项撑出约 5px，收掉 */
.nav-drawer.v-navigation-drawer--rail :deep(.v-list-item__prepend > .v-list-item__spacer) { width: 0; }
@media (min-width: 1280px) {
  .page-container { padding: 28px 32px 56px !important; }
}
@media (max-width: 640px) {
  .page-container { padding: 14px 14px 40px !important; }
}
</style>
