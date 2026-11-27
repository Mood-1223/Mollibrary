<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'

const route = useRoute()
const router = useRouter()
const docId = computed(() => route.params.id || '')

const snack = reactive({ show: false, text: '', color: 'success' })
function notify(text, color = 'success') { snack.text = text; snack.color = color; snack.show = true }

// ---- 页面清单 + 审核进度 ----
const pagesList = ref([])
const pageCount = ref(0)
const progress = ref(null)
const listMode = ref('all') // 'all' | 'needs'（needs → filter=needs_review）
const loadingList = ref(true)
watch(listMode, () => loadList())

async function loadList() {
  if (!docId.value) return
  loadingList.value = true
  try {
    const r = await api.docPages(docId.value, {
      from: 0, limit: 500,
      filter: listMode.value === 'needs' ? 'needs_review' : undefined,
    })
    pagesList.value = Array.isArray(r?.pages) ? r.pages : []
    pageCount.value = Number(r?.page_count) || 0
    progress.value = r?.progress || null
  } catch (e) {
    notify(`页列表加载失败：${e.message}`, 'error')
  } finally { loadingList.value = false }
}

// ---- 当前页 ----
const page = ref(0)              // 0-based（契约：数据字段全 0-based）
const pageState = ref(null)
const blocks = ref([])
const diffByBlock = ref({})
const stats = ref(null)
const prevPage = ref(null)
const nextPage = ref(null)
const loadingPage = ref(false)
const pageError = ref('')

async function loadPage(p, { keepEdits = false } = {}) {
  if (!docId.value || p == null) return
  const target = Math.max(0, Number(p) || 0)
  loadingPage.value = true; pageError.value = ''
  try {
    const r = await api.docBlocks(docId.value, target)
    page.value = Number(r?.page_number ?? target)
    pageState.value = r?.page_state || null
    blocks.value = Array.isArray(r?.blocks) ? r.blocks : []
    stats.value = r?.stats || null
    prevPage.value = r?.prev_page ?? null
    nextPage.value = r?.next_page ?? null
    const map = {}
    for (const d of Array.isArray(r?.diff) ? r.diff : []) {
      if (d && d.block_id != null) map[d.block_id] = d
    }
    diffByBlock.value = map
    if (!keepEdits) {
      edits.value = {}
      for (const b of blocks.value) edits.value[b.block_id] = String(b.effective_text ?? '')
    }
    selectedBlock.value = null
  } catch (e) {
    pageError.value = e.message
    notify(`载入第 ${target + 1} 页失败：${e.message}`, 'error')
  } finally { loadingPage.value = false }
}

// ---- 编辑与脏块 ----
const edits = ref({})
const dirtyBlocks = computed(() =>
  blocks.value.filter((b) => (edits.value[b.block_id] ?? '') !== String(b.effective_text ?? '')))
const hasDirty = computed(() => dirtyBlocks.value.length > 0)

const saving = ref(false)
async function savePage() {
  if (!hasDirty.value) { notify('本页没有改动'); return }
  saving.value = true
  try {
    const rows = dirtyBlocks.value.map((b) => ({
      page_number: page.value, block_id: b.block_id, text: edits.value[b.block_id],
    }))
    const r = await api.docSaveCorrections(docId.value, rows)
    notify(`已保存 ${r?.saved ?? rows.length} 块（跳过 ${r?.skipped ?? 0}）`, 'success')
    await loadPage(page.value)          // 重新取视图：原文照旧显示，校正单独标记
    await loadList()
  } catch (e) {
    notify(`保存失败：${e.message}`, 'error')
  } finally { saving.value = false }
}

const savingOne = ref('')
async function saveOne(b) {
  savingOne.value = b.block_id
  try {
    const r = await api.docSaveCorrection({
      doc_id: docId.value, page_number: page.value, block_id: b.block_id, text: edits.value[b.block_id],
    })
    // ★ 响应同时回 original_text / effective_text —— 保存后原文仍可见（校正永不覆盖原文）
    if (r && typeof r === 'object') {
      if (r.original_text != null) b.original_text = r.original_text
      if (r.effective_text != null) b.effective_text = r.effective_text
      edits.value[b.block_id] = String(r?.effective_text ?? b.effective_text ?? '')
    }
    const d = diffByBlock.value[b.block_id]
    if (d) d.ops = null // 交给下次整页刷新重建 diff
    notify(`第 ${page.value + 1} 页 · 块 ${String(b.block_id).slice(0, 8)} 已保存`)
  } catch (e) {
    notify(`保存失败：${e.message}`, 'error')
  } finally { savingOne.value = '' }
}

async function revertPage() {
  try {
    const r = await api.docDeleteCorrection(docId.value, page.value)
    notify(`已撤销本页 ${r?.reverted ?? 0} 处校正（回到原文）`, 'warning')
    await loadPage(page.value); await loadList()
  } catch (e) { notify(`撤销失败：${e.message}`, 'error') }
}

async function revertLlmPage() {
  try {
    const r = await api.docRevertLlm(docId.value, page.value)
    notify(`已回退本页 ${r?.reverted ?? 0} 处 LLM 校正（人工校正保留）`, 'warning')
    await loadPage(page.value)
  } catch (e) { notify(`回退失败：${e.message}`, 'error') }
}

// ---- 审核状态（迁移合法性交后端裁，400 时回滚）----
const STATUS_LABEL = { unreviewed: '未审核', in_progress: '审核中', approved: '通过', flagged: '待处理' }
const statusModel = computed(() => pageState.value?.review_status || 'unreviewed')
const flagDialog = ref(false)
const flagReason = ref('')
const pendingStatus = ref(null)
const statusBusy = ref(false)

async function changeStatus(v) {
  if (!v || v === statusModel.value) return
  if (v === 'flagged') { pendingStatus.value = v; flagReason.value = ''; flagDialog.value = true; return }
  await applyStatus(v)
}

async function applyStatus(v, reason) {
  statusBusy.value = true
  try {
    const r = await api.docPageStatus({
      doc_id: docId.value, page_number: page.value, status: v, reason: reason || undefined,
    })
    if (pageState.value) {
      pageState.value = { ...pageState.value, review_status: r?.status || v, ...(reason ? { review_note: reason } : {}) }
    }
    notify(`本页标记为「${STATUS_LABEL[v] || v}」`, 'success')
    await loadList()
  } catch (e) {
    // 非法迁移：后端 400 + 中文 detail —— 显示原因，按钮状态自动回到 pageState（未改动）
    notify(`状态迁移被拒绝：${e.message}`, 'error')
  } finally {
    statusBusy.value = false
    flagDialog.value = false
  }
}

// ---- 翻页 ----
const navConfirm = ref(false)
let pendingNav = null
function goPage(p) {
  if (p == null || Number(p) === page.value) return
  if (hasDirty.value) { pendingNav = p; navConfirm.value = true; return }
  loadPage(p)
}
function confirmNav() {
  navConfirm.value = false
  if (pendingNav != null) loadPage(pendingNav)
  pendingNav = null
}
const jumpPage = ref(1) // 人类 1-based
watch(() => page.value, (v) => { jumpPage.value = Number(v) + 1 })
function doJump() {
  const n = Number(jumpPage.value)
  if (!Number.isFinite(n) || n < 1) return
  goPage(Math.min(pageCount.value || n, n) - 1)
}

// ---- 预览图 + bbox 高亮 ----
const dpi = ref(120)
const selectedBlock = ref(null)
const imgEl = ref(null)
const imgW = ref(0)
function onImgLoad() {
  imgW.value = imgEl.value?.clientWidth || 0
}
function onImgError() { imgW.value = 0 }
function parseBox(raw) {
  // bbox 是 JSON 字符串（可能解析失败）—— 静默降级，不影响正文编辑
  try {
    const v = typeof raw === 'string' ? JSON.parse(raw) : raw
    if (!Array.isArray(v) || v.length < 4) return null
    const [x0, y0, x1, y1] = v.map(Number)
    if (![x0, y0, x1, y1].every(Number.isFinite)) return null
    return { x0, y0, x1, y1 }
  } catch { return null }
}
const pageW = computed(() => Number(pageState.value?.width) || 0)
const scale = computed(() => (pageW.value && imgW.value) ? imgW.value / pageW.value : 0)
const selBox = computed(() => {
  if (!selectedBlock.value || !scale.value) return null
  const b = blocks.value.find((x) => x.block_id === selectedBlock.value)
  const box = b && parseBox(b.bbox)
  if (!box) return null
  const s = scale.value
  return { left: box.x0 * s, top: box.y0 * s, width: Math.max(2, (box.x1 - box.x0) * s), height: Math.max(2, (box.y1 - box.y0) * s) }
})
function selectBlock(b) {
  selectedBlock.value = selectedBlock.value === b.block_id ? null : b.block_id
}
function onResize() { imgW.value = imgEl.value?.clientWidth || 0 }

// ---- diff 字符级高亮（直接用 ops：insert 绿 / delete 红删除线 / replace 两者）----
const showDiff = ref(true)
function segs(b) {
  const ops = diffByBlock.value[b.block_id]?.ops
  if (!Array.isArray(ops)) return null
  const out = []
  for (const op of ops) {
    if (!op || typeof op !== 'object') continue
    if (op.op === 'equal') out.push({ kind: 'eq', text: op.text ?? '' })
    else if (op.op === 'insert') out.push({ kind: 'ins', text: op.text ?? '' })
    else if (op.op === 'delete') out.push({ kind: 'del', text: op.text ?? '' })
    else if (op.op === 'replace') {
      if (op.before != null) out.push({ kind: 'del', text: String(op.before) })
      out.push({ kind: 'ins', text: op.text ?? '' })
    }
  }
  return out
}

const ORIGIN_META = {
  original: { color: 'grey', text: '原文' },
  human: { color: 'primary', text: '人工校正' },
  llm: { color: 'warning', text: 'LLM 校正' },
}
const originMeta = (o) => ORIGIN_META[o] || { color: 'grey', text: o || '—' }

// ---- 建书 ----
const info = ref(null)
const buildFormats = ref(['epub'])
const building = ref(false)
const buildError = ref('')
async function build() {
  building.value = true; buildError.value = ''
  try {
    await api.docBuild(docId.value, buildFormats.value.length ? buildFormats.value : undefined)
    notify('已开始建书，可在「文档处理」页看进度', 'success')
    router.push('/docs')
  } catch (e) {
    // 409：detail 是中文原因串（「；」分隔），照 req() 的既有方式直接显示
    buildError.value = e.message
  } finally { building.value = false }
}
const calibreOk = computed(() => !info.value || info.value.calibre !== false)
function toggleBuildFormat(f) {
  if ((f === 'azw3' || f === 'mobi') && !calibreOk.value) return
  buildFormats.value = buildFormats.value.includes(f)
    ? buildFormats.value.filter((x) => x !== f) : [...buildFormats.value, f]
}

// ---- 快捷键 ----
function onKey(e) {
  const k = (e.key || '').toLowerCase()
  if ((e.ctrlKey || e.metaKey) && k === 's') { e.preventDefault(); savePage() }
  else if (e.altKey && e.key === 'ArrowLeft') { e.preventDefault(); goPage(prevPage.value) }
  else if (e.altKey && e.key === 'ArrowRight') { e.preventDefault(); goPage(nextPage.value) }
}

onMounted(async () => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('resize', onResize)
  try { info.value = await api.docInfo() } catch { /* 探测不到不阻塞校正 */ }
  await loadList()
  const first = Number(route.query.page)
  await loadPage(Number.isFinite(first) ? first : 0)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('resize', onResize)
})
</script>

<template>
  <div>
    <v-snackbar v-model="snack.show" :color="snack.color" timeout="3500" location="bottom right">{{ snack.text }}</v-snackbar>

    <!-- 翻页确认（有未保存改动） -->
    <v-dialog v-model="navConfirm" max-width="420">
      <v-card>
        <v-card-title class="text-h6">有未保存的改动</v-card-title>
        <v-card-text>本页有 {{ dirtyBlocks.length }} 块改动尚未保存，翻页会丢弃这些编辑。建议先按 <code>Ctrl+S</code> 保存。</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="navConfirm = false; pendingNav = null">留下</v-btn>
          <v-btn color="error" variant="flat" @click="confirmNav">丢弃并翻页</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 标记待处理原因 -->
    <v-dialog v-model="flagDialog" max-width="460">
      <v-card>
        <v-card-title class="text-h6">标记「待处理」的原因</v-card-title>
        <v-card-text>
          <v-textarea v-model="flagReason" rows="3" label="原因（会写进 review_note，供后续复查）"
                      placeholder="如：图表区域识别错乱，需要重跑 OCR" />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="flagDialog = false">取消</v-btn>
          <v-btn color="warning" variant="flat" :loading="statusBusy"
                 @click="applyStatus('flagged', flagReason)">确认标记</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 顶栏：面包屑 + 页导航 + 审核状态 + 导出 -->
    <div class="d-flex align-center ga-3 flex-wrap mb-3">
      <v-btn variant="text" prepend-icon="mdi-arrow-left" @click="router.push('/docs')">返回文档处理</v-btn>
      <v-divider vertical />
      <span class="text-body-2 text-medium-emphasis" style="font-family:'Roboto Mono',monospace">
        {{ docId ? String(docId).slice(0, 12) : '—' }}
      </span>
      <v-spacer />
      <div class="d-flex align-center ga-2">
        <v-btn icon size="small" variant="outlined" :disabled="prevPage == null" @click="goPage(prevPage)">
          <v-icon>mdi-chevron-left</v-icon>
        </v-btn>
        <v-text-field v-model.number="jumpPage" type="number" style="width:92px" density="compact" hide-details
                      :append-icon="pageState?.needs_review ? 'mdi-alert-circle-outline' : ''"
                      @keyup.enter="doJump" />
        <span class="text-caption text-medium-emphasis">/ {{ pageCount || '?' }} 页</span>
        <v-btn icon size="small" variant="outlined" :disabled="nextPage == null" @click="goPage(nextPage)">
          <v-icon>mdi-chevron-right</v-icon>
        </v-btn>
      </div>
    </div>

    <v-card class="mb-4">
      <v-card-text class="d-flex align-center ga-4 flex-wrap py-3">
        <div>
          <div class="text-caption text-medium-emphasis">审核进度</div>
          <div class="text-body-2">
            已审 {{ progress?.approved ?? 0 }} / {{ progress?.total ?? pageCount }} 页
            <span class="text-medium-emphasis">（{{ (progress?.pct_approved ?? 0).toFixed?.(0) ?? 0 }}%）</span>
          </div>
        </div>
        <v-progress-linear style="max-width:220px" :model-value="Number(progress?.pct_approved) || 0"
                           height="8" rounded color="success" />
        <v-chip size="x-small" variant="tonal" color="warning">待处理 {{ progress?.flagged ?? 0 }}</v-chip>
        <v-chip size="x-small" variant="tonal" color="info">审核中 {{ progress?.in_progress ?? 0 }}</v-chip>
        <v-chip size="x-small" variant="tonal">未审 {{ progress?.unreviewed ?? 0 }}</v-chip>
        <v-chip v-if="progress?.needs_review_auto" size="x-small" variant="tonal" color="error">
          系统建议复查 {{ progress.needs_review_auto }}
        </v-chip>
        <v-spacer />
        <v-btn-toggle v-model="listMode" density="compact" divided variant="outlined" color="primary">
          <v-btn value="all">全部页</v-btn>
          <v-btn value="needs">只看待检查</v-btn>
        </v-btn-toggle>
      </v-card-text>
    </v-card>

    <v-alert v-if="pageError" type="error" variant="tonal" class="mb-3" closable @click:close="pageError = ''">
      载入本页失败：{{ pageError }}
    </v-alert>

    <v-row>
      <!-- ============ 左：页面预览 ============ -->
      <v-col cols="12" lg="6">
        <v-card style="height:calc(100vh - 250px);display:flex;flex-direction:column">
          <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
            <v-icon start color="primary">mdi-image-outline</v-icon>
            第 {{ page + 1 }} 页
            <v-chip size="x-small" variant="tonal" class="ml-2"
                    :color="pageState?.page_kind === 'scanned' ? 'warning' : 'primary'">
              {{ pageState?.page_kind || '—' }}
            </v-chip>
            <v-chip v-if="pageState?.needs_review" size="x-small" variant="tonal" color="error" class="ml-1">建议复查</v-chip>
            <v-spacer />
            <v-btn-toggle v-model="dpi" density="compact" divided variant="outlined" color="secondary">
              <v-btn v-for="d in [80, 120, 150, 200]" :key="d" :value="d" size="small">{{ d }}</v-btn>
            </v-btn-toggle>
          </v-card-title>
          <v-card-text class="flex-grow-1 pa-0" style="overflow:auto;background:rgba(var(--v-border-color),.06)">
            <div class="img-wrap">
              <img ref="imgEl" :key="`${page}-${dpi}`" :src="api.docPageImageUrl(docId, page, dpi)"
                   class="page-img" @load="onImgLoad" @error="onImgError" />
              <div v-if="selBox" class="bbox" :style="selBox"></div>
            </div>
            <div v-if="pageState?.review_note" class="pa-3 text-caption" style="color:rgb(var(--v-theme-warning))">
              标记原因：{{ pageState.review_note }}
            </div>
          </v-card-text>
        </v-card>
      </v-col>

      <!-- ============ 右：文本块校正 ============ -->
      <v-col cols="12" lg="6">
        <v-card style="height:calc(100vh - 250px);display:flex;flex-direction:column">
          <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center">
            <v-icon start color="primary">mdi-spellcheck</v-icon>文本块
            <span class="text-caption text-medium-emphasis font-weight-regular ml-2">
              {{ stats?.corrected ?? 0 }}/{{ stats?.total ?? blocks.length }} 已校正
              · 人工 {{ stats?.by_human ?? 0 }} · LLM {{ stats?.by_llm ?? 0 }}
            </span>
            <v-spacer />
            <v-switch v-model="showDiff" label="差异高亮" hide-details density="compact" class="mr-3" />
          </v-card-title>

          <v-card-text class="d-flex align-center ga-2 py-2 flex-wrap" style="border-bottom:1px solid rgba(var(--v-border-color), var(--v-border-opacity))">
            <v-btn-toggle :model-value="statusModel" divided color="primary" variant="outlined" density="compact"
                          :disabled="statusBusy" @update:model-value="changeStatus">
              <v-btn v-for="(label, key) in STATUS_LABEL" :key="key" :value="key" size="small">{{ label }}</v-btn>
            </v-btn-toggle>
            <v-spacer />
            <v-btn size="small" variant="outlined" color="error" prepend-icon="mdi-undo-variant"
                   :disabled="!stats?.corrected" @click="revertPage">撤销本页校正</v-btn>
            <v-btn v-if="(stats?.by_llm ?? 0) > 0" size="small" variant="outlined" color="warning"
                   prepend-icon="mdi-robot-off-outline" @click="revertLlmPage">回退本页 LLM 校正</v-btn>
          </v-card-text>

          <div class="flex-grow-1 pa-3" style="overflow-y:auto">
            <div v-if="loadingPage" class="text-center text-medium-emphasis pa-8">
              <v-progress-circular indeterminate color="primary" class="mb-2" />
              <div class="text-caption">正在取该页文本块…</div>
            </div>
            <div v-else-if="!blocks.length" class="text-center text-medium-emphasis pa-8">
              <v-icon size="38" class="mb-2" style="opacity:.5">mdi-text-box-remove-outline</v-icon>
              <div>该页没有文本块（空白页或全是图片）</div>
            </div>

            <template v-else>
            <v-sheet v-for="(b, i) in blocks" :key="b.block_id || i" rounded="lg" class="mb-3 pa-3 block-card"
                    :color="selectedBlock === b.block_id ? 'surface-variant' : undefined"
                    variant="tonal" @click="selectBlock(b)">
              <div class="d-flex align-center ga-2 mb-2 flex-wrap">
                <span class="text-caption" style="font-family:'Roboto Mono',monospace">#{{ b.order_index ?? i }}</span>
                <v-chip size="x-small" variant="outlined">{{ b.block_kind || 'body' }}</v-chip>
                <v-chip size="x-small" variant="tonal" :color="originMeta(b.text_origin).color">
                  {{ originMeta(b.text_origin).text }}
                </v-chip>
                <v-chip v-if="b.confidence != null" size="x-small" variant="outlined">
                  置信 {{ (Number(b.confidence) * 100).toFixed(0) }}%
                </v-chip>
                <v-spacer />
                <v-btn size="x-small" variant="text" color="primary"
                       :disabled="(edits[b.block_id] ?? '') === String(b.effective_text ?? '')"
                       :loading="savingOne === b.block_id" @click.stop="saveOne(b)">保存此块</v-btn>
              </div>

              <!-- 原文：只读、灰底、等宽 —— 保存后依然在这里，证明校正不覆盖原文 -->
              <div class="text-caption text-medium-emphasis mb-1">原文（不可变）</div>
              <div class="orig-box mb-2">{{ b.original_text ?? '（无原文记录）' }}</div>

              <div v-if="showDiff && segs(b)" class="diff-box mb-2">
                <span v-for="(s, si) in segs(b)" :key="si" :class="'op-' + s.kind">{{ s.text }}</span>
              </div>

              <div class="text-caption text-medium-emphasis mb-1">校正后文本（可编辑）</div>
              <v-textarea v-model="edits[b.block_id]" rows="3" auto-grow density="compact"
                          hide-details placeholder="直接改这里的文字" @click.stop />
            </v-sheet>
            </template>

            <!-- 导出 -->
            <v-divider class="my-4" />
            <div class="d-flex align-center ga-2 flex-wrap">
              <div class="text-caption text-medium-emphasis">导出：</div>
              <v-chip v-for="f in ['epub', 'azw3', 'mobi', 'txt']" :key="f" size="small" variant="outlined"
                      :color="buildFormats.includes(f) ? 'primary' : undefined"
                      :style="(f === 'azw3' || f === 'mobi') && !calibreOk ? 'opacity:.45' : 'cursor:pointer'"
                      @click="toggleBuildFormat(f)">
                {{ f.toUpperCase() }}<span v-if="(f === 'azw3' || f === 'mobi') && !calibreOk" class="ml-2 text-caption">需 Calibre</span>
              </v-chip>
              <v-spacer />
              <v-btn color="primary" prepend-icon="mdi-book-plus" :loading="building" @click="build">导出成书</v-btn>
            </div>
            <v-alert v-if="buildError" type="warning" variant="tonal" density="compact" class="mt-3" closable
                     @click:close="buildError = ''">{{ buildError }}</v-alert>
            <div class="text-caption text-medium-emphasis mt-2">
              快捷键：<code>Ctrl+S</code> 保存本页改动 · <code>Alt+←</code> / <code>Alt+→</code> 翻页（输入框聚焦时同样生效）
            </div>
          </div>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>

<style scoped>
.img-wrap { position: relative; display: inline-block; width: 100%; }
.page-img { display: block; width: 100%; height: auto; background: #fff; }
.bbox {
  position: absolute; border: 2px solid rgb(var(--v-theme-error));
  background: rgba(var(--v-theme-error), 0.16); pointer-events: none;
  box-shadow: 0 0 0 1px rgba(255, 255, 255, .6) inset;
}
.block-card { border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); }
.orig-box {
  font-family: "Roboto Mono", ui-monospace, monospace; font-size: 12.5px; line-height: 1.65;
  background: rgba(var(--v-border-color), .10); padding: 8px 10px; border-radius: 8px;
  white-space: pre-wrap; word-break: break-all; max-height: 150px; overflow-y: auto;
}
.diff-box {
  font-family: "Roboto Mono", ui-monospace, monospace; font-size: 12.5px; line-height: 1.65;
  padding: 6px 10px; border-radius: 8px; border: 1px dashed rgba(var(--v-border-color), .5);
  white-space: pre-wrap; word-break: break-all; max-height: 120px; overflow-y: auto;
}
.op-ins { color: rgb(var(--v-theme-success)); background: rgba(var(--v-theme-success), .14); }
.op-del { color: rgb(var(--v-theme-error)); text-decoration: line-through; background: rgba(var(--v-theme-error), .12); }
</style>
