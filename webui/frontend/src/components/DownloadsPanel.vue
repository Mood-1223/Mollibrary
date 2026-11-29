<script setup>
// 成品下载面板：列出某本书的全部输出（双语正本 + 转换旁支），
// 正本标注「双语正本」；缺格式提供 ebook-convert 导出（Calibre 缺失时禁用）。
// 导出永远以正本为源、只新增旁支文件，绝不改动 / 覆盖正本。
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import {
  bilingualNameOf, errorMessage, exportCandidates, fmtBytes, fmtTs,
  CAUSE_META, FORMAT_META, formatOf, toast,
} from '../store'

const props = defineProps({
  book: { type: String, default: '' },            // 源书文件名（如 xxx.epub）
  runOutputs: { type: Array, default: null },     // 可选：运行记录自带 outputs（接口失败时兜底）
})

const rows = ref([])          // [{name, format, size, mtime, canonical}]
const calibre = ref({ available: true, version: null, known: false })
const loading = ref(true)
const exporting = ref('')     // 正在导出的格式
const exportErr = ref(null)   // {message, cause, log_hint}

const canonicalRow = computed(() => rows.value.find((r) => r.canonical) || null)
const canonicalName = computed(() => canonicalRow.value?.name || bilingualNameOf(props.book))
const canonicalFormat = computed(() =>
  canonicalRow.value?.format || formatOf(canonicalName.value, 'epub'))
const existingFormats = computed(() => rows.value.map((r) => r.format).filter(Boolean))
const candidates = computed(() => exportCandidates(canonicalFormat.value, existingFormats.value))

function loadFromOutputs(all, bookName) {
  const stem = bookName.replace(/\.[^.]+$/, '')
  const canonical = `${stem}_bilingual.${(bookName.match(/\.([^.]+)$/)?.[1] || 'epub').toLowerCase()}`
  return all
    .filter((r) => {
      if (r.book) return r.book === bookName
      // 旧后端无 book 字段：按正本文件名前缀匹配（排除 temp / preview / 其他书）
      return r.name.startsWith(`${stem}_bilingual`) && !r.name.startsWith(`${stem}_bilingual_`)
    })
    .filter((r) => !r.temp && !r.preview)
    .map((r) => ({
      name: r.name,
      format: r.format || formatOf(r.name),
      size: r.size,
      mtime: r.mtime,
      canonical: !!r.canonical || r.name === canonical,
    }))
    .sort((a, b) => (b.canonical ? 1 : 0) - (a.canonical ? 1 : 0) || (b.mtime || 0) - (a.mtime || 0))
}

async function load() {
  if (!props.book) { loading.value = false; return }
  loading.value = true
  exportErr.value = null
  try {
    const [all, info] = await Promise.all([api.outputs(), api.info()])
    rows.value = loadFromOutputs(Array.isArray(all) ? all : [], props.book)
    if (info?.calibre) calibre.value = { ...info.calibre, known: true }
  } catch (e) {
    // 输出接口失败时退回运行记录自带 outputs（无生成时间）
    rows.value = (props.runOutputs || []).map((o) => ({
      name: o.file, format: o.format || formatOf(o.file), size: o.size,
      mtime: null, canonical: formatOf(o.file) === formatOf(bilingualNameOf(props.book)),
    }))
    if (!rows.value.length) exportErr.value = { message: errorMessage(e), cause: '' }
  } finally {
    loading.value = false
  }
}
onMounted(load)
// 书名变化时重扫（防组件复用导致旧书列表残留）
watch(() => props.book, (b, prev) => { if (b && b !== prev) load() })
defineExpose({ load })

// 两条失败路径统一走这里，保证 cause 徽标 / log_hint 展示一致：
// ① 后端 200 返回 {ok:false, error, cause, log_hint}
// ② 后端 400/404 JSONResponse 平铺错误体（api.js req() 已把 cause/log_hint 挂到 Error 上）
function failExport(message, cause = '', logHint = '') {
  exportErr.value = { message: message || '转换失败', cause: cause || '', log_hint: logHint || '' }
}

async function exportAs(fmt) {
  if (!canonicalName.value) return
  exporting.value = fmt
  exportErr.value = null
  try {
    const r = await api.exportOutput(canonicalName.value, fmt)
    if (r && r.ok === false) {
      failExport(r.error, r.cause, r.log_hint)
    } else {
      toast(`已导出 ${(FORMAT_META[fmt] || {}).label || fmt}（${fmtBytes(r?.size)}）`)
      await load()
    }
  } catch (e) {
    failExport(errorMessage(e), e.cause, e.log_hint)
  } finally {
    exporting.value = ''
  }
}

function causeHint(cause) {
  return CAUSE_META[cause]?.hint || ''
}
function causeLabel(cause) {
  return CAUSE_META[cause]?.label || cause
}
</script>

<template>
  <div>
    <div v-if="loading" class="text-center text-medium-emphasis pa-4">
      <v-progress-circular indeterminate color="primary" size="24" />
      <div class="text-caption mt-2">正在扫描成品文件…</div>
    </div>

    <template v-else>
      <v-list v-if="rows.length" density="compact" class="bg-transparent pa-0">
        <v-list-item v-for="r in rows" :key="r.name" class="px-1 py-1">
          <template #prepend>
            <v-icon :color="(FORMAT_META[r.format] || {}).color || 'grey'" size="22">
              {{ (FORMAT_META[r.format] || {}).icon || 'mdi-file-outline' }}
            </v-icon>
          </template>
          <v-list-item-title class="text-body-2 d-flex align-center ga-2" style="word-break:break-all">
            <span class="mono">{{ r.name }}</span>
            <v-chip size="x-small" :color="r.canonical ? 'success' : 'info'" variant="tonal">
              {{ r.canonical ? '双语正本' : '转换' }}
            </v-chip>
          </v-list-item-title>
          <v-list-item-subtitle class="text-caption">
            {{ fmtBytes(r.size) }}<template v-if="r.mtime"> · 生成于 {{ fmtTs(r.mtime) }}</template>
          </v-list-item-subtitle>
          <template #append>
            <v-btn icon size="small" variant="text" color="primary"
                   :href="api.downloadUrl(r.name)" data-test="dl-output">
              <v-icon>mdi-download</v-icon>
            </v-btn>
          </template>
        </v-list-item>
      </v-list>
      <div v-else class="text-caption text-medium-emphasis pa-3">
        还没有成品文件 —— 正本将在任务成功完成后生成。
      </div>

      <v-divider v-if="candidates.length" class="my-3" />

      <template v-if="candidates.length">
        <div class="text-caption text-medium-emphasis mb-2">
          转换导出<span v-if="calibre.known && !calibre.available" style="color:rgb(var(--v-theme-warning))">
            （未检测到 Calibre）</span>
        </div>
        <div class="d-flex flex-wrap ga-2">
          <v-tooltip v-for="f in candidates" :key="f"
                     :text="calibre.known && !calibre.available
                       ? '未检测到 Calibre（ebook-convert）—— 安装后重启 WebUI 再试'
                       : `从双语正本转换生成 ${(FORMAT_META[f] || {}).label || f.toUpperCase()}`"
                     location="top" max-width="320">
            <template #activator="{ props: tp }">
              <span v-bind="tp">
                <v-btn size="small" variant="outlined" color="info"
                       :prepend-icon="(FORMAT_META[f] || {}).icon || 'mdi-swap-horizontal'"
                       :loading="exporting === f"
                       :disabled="calibre.known && !calibre.available"
                       :data-test="`export-${f}`" @click="exportAs(f)">
                  {{ (FORMAT_META[f] || {}).label || f.toUpperCase() }}
                </v-btn>
              </span>
            </template>
          </v-tooltip>
        </div>
      </template>

      <v-alert v-if="exportErr" type="error" variant="tonal" density="compact" class="mt-3">
        <div class="text-body-2"><b>导出失败：</b>{{ exportErr.message }}</div>
        <div v-if="exportErr.cause" class="text-caption mt-1">
          原因：{{ causeLabel(exportErr.cause) }}<template v-if="causeHint(exportErr.cause)"> —— {{ causeHint(exportErr.cause) }}</template>
        </div>
        <div v-if="exportErr.log_hint" class="text-caption mt-1">{{ exportErr.log_hint }}</div>
      </v-alert>
    </template>
  </div>
</template>
