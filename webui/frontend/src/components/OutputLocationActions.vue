<script setup>
// 成品位置操作：复制输出目录 / 在服务器本机打开所在文件夹。
// kind=translation 用 name（成品文件名）；kind=doc 用 docId+fmt（后端从登记表解析，前端永不传路径）。
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { toast } from '../store'

const props = defineProps({
  kind: { type: String, default: 'translation' },
  name: { type: String, default: '' },
  docId: { type: String, default: '' },
  fmt: { type: String, default: '' },
})

const dir = ref('')
const localOpen = ref(false)
const disabledReason = ref('')
const loading = ref(true)
const copying = ref(false)
const opening = ref(false)

async function load() {
  loading.value = true
  try {
    const r = await api.outputLocation({
      kind: props.kind, name: props.name || undefined,
      doc_id: props.docId || undefined, fmt: props.fmt || undefined,
    })
    dir.value = r.dir || ''
    localOpen.value = !!r.local_open
    disabledReason.value = r.local_open_reason || ''
  } catch {
    dir.value = ''
  } finally {
    loading.value = false
  }
}

async function copyDir() {
  if (!dir.value) return
  copying.value = true
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(dir.value)
    } else {
      const ta = document.createElement('textarea')
      ta.value = dir.value
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      ta.remove()
    }
    toast('目录已复制')
  } catch (e) {
    toast(`复制失败：${e.message}`, 'error')
  } finally {
    copying.value = false
  }
}

async function openFolder() {
  opening.value = true
  try {
    await api.revealOutput({
      kind: props.kind, name: props.name || undefined,
      doc_id: props.docId || undefined, fmt: props.fmt || undefined,
    })
    toast('已在服务器本机打开所在文件夹')
  } catch (e) {
    toast(e.message, 'error')
  } finally {
    opening.value = false
  }
}

defineExpose({ load })
onMounted(load)
</script>

<template>
  <div v-if="dir || loading" class="d-flex align-center flex-wrap ga-2">
    <v-tooltip :text="dir" location="top" max-width="520">
      <template #activator="{ props: tp }">
        <span v-bind="tp">
          <v-btn size="small" variant="outlined" prepend-icon="mdi-folder-multiple-outline"
                 :loading="copying" :disabled="!dir" @click="copyDir">
            复制目录
          </v-btn>
        </span>
      </template>
    </v-tooltip>
    <v-tooltip :text="localOpen ? '在服务器本机打开所在文件夹' : (disabledReason || '本机打开不可用')"
               location="top" max-width="380">
      <template #activator="{ props: tp }">
        <span v-bind="tp">
          <v-btn size="small" variant="outlined" prepend-icon="mdi-folder-open-outline"
                 :loading="opening" :disabled="!localOpen || !dir" @click="openFolder">
            打开文件夹
          </v-btn>
        </span>
      </template>
    </v-tooltip>
    <span v-if="dir" class="text-caption text-medium-emphasis loc-dir" :title="dir">{{ dir }}</span>
  </div>
</template>

<style scoped>
.loc-dir {
  font-family: 'Roboto Mono', monospace;
  font-size: 11px;
  max-width: 300px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
