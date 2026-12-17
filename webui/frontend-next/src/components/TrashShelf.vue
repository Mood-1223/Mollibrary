<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { RotateCcw, Trash2 } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { api, type TrashRow } from '../api'
import { errorMessage } from '../stores/library'
import { formatSize, formatTimestamp } from '../utils/format'
import UiEmptyState from './UiEmptyState.vue'

defineProps<{ rows: TrashRow[]; busy: boolean }>()
const emit = defineEmits<{ restore: [id: string]; purged: [id: string] }>()
const { t } = useI18n()
const target = ref<TrashRow | null>(null)
const error = ref('')
const removing = ref(false)

async function purge() {
  if (!target.value) return
  const id = target.value.id
  removing.value = true
  try {
    await api.purgeBook(id)
    emit('purged', id)
    target.value = null
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    removing.value = false
  }
}
</script>

<template>
  <UiEmptyState v-if="!rows.length" :icon="Trash2" :title="t('shelf.empty')" :hint="t('shelf.hint')" />
  <section v-else class="divide-y divide-line rounded-xl border border-line bg-panel">
    <p class="px-4 py-3 text-sm text-ink-soft">{{ t('shelf.hint') }}</p>
    <article v-for="item in rows" :key="item.id" class="flex flex-wrap items-center justify-between gap-3 p-4">
      <div class="min-w-0 space-y-1">
        <h3 class="break-all text-sm font-medium text-ink">{{ item.name }}</h3>
        <p class="text-xs text-ink-soft">{{ formatTimestamp(item.deleted_at) }} · {{ formatSize(item.size) }}</p>
        <details class="text-xs text-ink-soft">
          <summary class="cursor-pointer text-pine">{{ t('shelf.files', { n: item.files.length }) }}</summary>
          <ul class="mt-1 space-y-1 break-all"><li v-for="file in item.files" :key="file">{{ file }}</li></ul>
        </details>
      </div>
      <div class="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" :disabled="busy" @click="emit('restore', item.id)">
          <RotateCcw />{{ t('shelf.restore') }}
        </Button>
        <Button size="sm" variant="ghost" class="text-danger" :disabled="busy" @click="target = item; error = ''">
          <Trash2 />{{ t('shelf.purge') }}
        </Button>
      </div>
    </article>
  </section>
  <Dialog :open="!!target" @update:open="(open) => { if (!open && !removing) target = null }">
    <DialogContent class="max-w-md">
      <DialogHeader>
        <DialogTitle>{{ t('shelf.purge') }}</DialogTitle>
        <DialogDescription class="break-all">{{ t('shelf.purgeBody', { name: target?.name }) }}</DialogDescription>
      </DialogHeader>
      <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
      <DialogFooter>
        <Button variant="outline" :disabled="removing" @click="target = null">{{ t('common.cancel') }}</Button>
        <Button variant="destructive" :disabled="removing" @click="purge">{{ t('shelf.purge') }}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
