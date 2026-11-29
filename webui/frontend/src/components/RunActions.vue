<script setup>
// 运行重放操作：重试(续译) / 从头重译 / 再译一本。
// 重放 = POST /api/task/start 携带运行记录快照的 start_payload（快照已剔除 api_key，
// 重放时补掩码哨兵 "****"，服务端按存储密钥回落 / 本地来源忽略密钥字段）。
//   续译：resume:true（需该书存在续译断点 .bin）
//   从头重译：restart:true（服务端先把现存正本快照为版本，再清断点与临时文件）
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { appState, task, toast, toastError } from '../store'

const props = defineProps({
  run: { type: Object, default: null },          // 运行记录（含 start_payload / book_name）
  bookName: { type: String, default: '' },       // 无 run 时按书名兜底（查断点用）
  showNew: { type: Boolean, default: false },    // 是否显示「再译一本」
  compact: { type: Boolean, default: false },    // 紧凑图标模式（表格行内）
  size: { type: String, default: 'small' },
})
const emit = defineEmits(['started', 'new-book'])

const router = useRouter()
const busy = ref(false)
const restartConfirm = ref(false)
const books = ref([])

const startPayload = computed(() => props.run?.start_payload || null)
const book = computed(() =>
  props.run?.book_name || props.bookName ||
  (props.run?.book ? String(props.run.book).replace(/.*[/\\]/, '') : ''))

const bookRow = computed(() => books.value.find((b) => b.name === book.value))

// 续译可用性：有启动参数快照 + 书还在书库 + 存在断点进度（bin_done）
const resumeBlocked = computed(() => {
  if (!startPayload.value) return '缺少启动参数快照，无法重放（可回书库重新配置）'
  if (!bookRow.value) return '源书已不在书库，无法续译'
  if (!bookRow.value.bin_done) return '没有续译断点（.bin），可改用「从头重译」'
  return ''
})
const restartBlocked = computed(() =>
  startPayload.value ? '' : '缺少启动参数快照，无法重放（可回书库重新配置）')

// 书库清单模块级缓存（8s TTL）：任务历史表每行一个操作组，避免 N+1 请求
let booksCache = { ts: 0, rows: [] }
async function loadBooks(force = false) {
  if (!force && Date.now() - booksCache.ts < 8000) { books.value = booksCache.rows; return }
  try {
    const rows = await api.books()
    booksCache = { ts: Date.now(), rows }
    books.value = rows
  } catch { /* 书库取不到时按钮按不可续译处理 */ }
}
onMounted(() => loadBooks())
defineExpose({ refresh: () => loadBooks(true) })

function guardIdle() {
  if (['running', 'stopping'].includes(task.status.state)) {
    toast('已有任务在运行，请先停止后再重试', 'warning')
    return false
  }
  return true
}

async function replay(mode) {
  if (!guardIdle() || !startPayload.value) return
  busy.value = true
  try {
    const payload = { ...startPayload.value }
    // 运行快照不含 api_key：带掩码哨兵 "****"，服务端按存储的云端密钥回落
    // （本地推理路径忽略客户端密钥字段，无副作用）
    payload.api_key = '****'
    if (mode === 'resume') {
      payload.resume = true
      payload.restart = false
    } else {
      payload.resume = null
      payload.restart = true
    }
    await api.startTask(payload)
    // lastPayload 供表单回填与定时计划绑定：不携带本次重放专用的 resume / restart 标记
    const { resume: _resume, restart: _restart, ...base } = payload
    appState.lastPayload = base
    toast(mode === 'resume' ? '已从断点继续翻译' : '已从头重译（原译文已快照为版本）')
    emit('started')
    if (router.currentRoute.value.path !== '/task') router.push('/task')
  } catch (e) {
    toastError('重放失败', e)
  } finally {
    busy.value = false
  }
}

function newBook() {
  appState.selectedBook = null
  appState.selectedToc = null
  appState.onlyFilelist = ''
  appState.lastPayload = null
  emit('new-book')
  router.push('/')
}
</script>

<template>
  <div class="d-flex flex-wrap align-center" :class="compact ? 'ga-1' : 'ga-2'">
    <template v-if="showNew">
      <!-- 表格行内只留图标（历史表不需要「再译一本」） -->
      <v-btn v-if="compact" icon size="small" variant="text" data-test="new-book" @click="newBook">
        <v-icon size="18">mdi-book-plus-outline</v-icon>
        <v-tooltip activator="parent" text="再译一本" location="top" />
      </v-btn>
      <v-btn v-else :size="size" variant="outlined" prepend-icon="mdi-book-plus-outline"
             data-test="new-book" @click="newBook">
        再译一本
      </v-btn>
    </template>

    <v-tooltip :text="resumeBlocked || '从已保存的断点继续翻译'" location="top" max-width="300">
      <template #activator="{ props: tp }">
        <span v-bind="tp">
          <v-btn v-if="compact" icon size="small" color="primary" variant="text" :loading="busy"
                 :disabled="!!resumeBlocked" data-test="resume-run" @click="replay('resume')">
            <v-icon size="18">mdi-play-circle-outline</v-icon>
          </v-btn>
          <v-btn v-else :size="size" color="primary" variant="flat"
                 prepend-icon="mdi-play-circle-outline" :loading="busy"
                 :disabled="!!resumeBlocked" data-test="resume-run" @click="replay('resume')">
            重试(续译)
          </v-btn>
        </span>
      </template>
    </v-tooltip>

    <v-tooltip :text="restartBlocked || '清除断点并从原文重译（现有译文先快照为版本）'"
               location="top" max-width="320">
      <template #activator="{ props: tp }">
        <span v-bind="tp">
          <v-btn v-if="compact" icon size="small" color="warning" variant="text" :loading="busy"
                 :disabled="!!restartBlocked" data-test="restart-run" @click="restartConfirm = true">
            <v-icon size="18">mdi-restart</v-icon>
          </v-btn>
          <v-btn v-else :size="size" color="warning" variant="outlined"
                 prepend-icon="mdi-restart" :loading="busy"
                 :disabled="!!restartBlocked" data-test="restart-run" @click="restartConfirm = true">
            从头重译
          </v-btn>
        </span>
      </template>
    </v-tooltip>

    <!-- 从头重译确认 -->
    <v-dialog v-model="restartConfirm" max-width="440">
      <v-card>
        <v-card-title class="text-h6">从头重译？</v-card-title>
        <v-card-text>
          将对《{{ book || '该书' }}》清除续译断点与临时文件并从原文重译；
          现有译文会先自动快照为历史版本，不会被覆盖删除。过程不可中途恢复断点。
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="restartConfirm = false">取消</v-btn>
          <v-btn color="warning" variant="flat" :loading="busy" @click="restartConfirm = false; replay('restart')">
            确认重译
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>
