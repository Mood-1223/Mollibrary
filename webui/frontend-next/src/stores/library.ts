import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, ApiError, coverUrl, UnavailableError } from '../api'
import type { BookMeta, BookRow } from '../api'

export type BookMetaState =
  | { status: 'loading' }
  | { status: 'loaded'; meta: BookMeta }
  | { status: 'failed' }

/** 后台批量加载元数据时的并发上限，避免一次打开书库就打出几十个请求。 */
const META_CONCURRENCY = 4

export const useLibraryStore = defineStore('library', () => {
  const books = ref<BookRow[]>([])
  const loading = ref(false)
  const loadError = ref<string | null>(null)
  const meta = ref<Record<string, BookMetaState>>({})

  async function loadBooks(): Promise<void> {
    loading.value = true
    loadError.value = null
    try {
      books.value = await api.listBooks()
      void loadMetaInBackground()
    } catch (err) {
      loadError.value = errorMessage(err)
    } finally {
      loading.value = false
    }
  }

  function metaFor(name: string): BookMetaState {
    return meta.value[name] ?? { status: 'loading' }
  }

  async function loadMeta(name: string): Promise<void> {
    if (meta.value[name] && meta.value[name]!.status !== 'loading') return
    meta.value = { ...meta.value, [name]: { status: 'loading' } }
    try {
      const row = await api.bookMeta(name)
      meta.value = { ...meta.value, [name]: { status: 'loaded', meta: row } }
    } catch {
      meta.value = { ...meta.value, [name]: { status: 'failed' } }
    }
  }

  async function loadMetaInBackground(): Promise<void> {
    const pending = books.value
      .filter((b) => b.type === 'epub' && (!meta.value[b.name] || meta.value[b.name]!.status === 'loading'))
      .map((b) => b.name)
    let cursor = 0
    async function worker(): Promise<void> {
      while (cursor < pending.length) {
        const name = pending[cursor]!
        cursor += 1
        await loadMeta(name)
      }
    }
    await Promise.all(Array.from({ length: META_CONCURRENCY }, worker))
  }

  async function uploadWithProgress(file: File, onProgress: (pct: number) => void) {
    const row = await api.uploadBook(file, onProgress)
    if (row.layout_output) return row
    books.value = [row, ...books.value.filter((b) => b.name !== row.name)]
    if (row.type === 'epub') void loadMeta(row.name)
    return row
  }

  async function deleteBook(name: string): Promise<void> {
    await api.deleteBook(name)
    const next = { ...meta.value }
    delete next[name]
    meta.value = next
    books.value = books.value.filter((b) => b.name !== name)
  }

  function displayTitle(book: { name: string }): string {
    const state = meta.value[book.name]
    if (state?.status === 'loaded' && state.meta.title) return state.meta.title
    const stem = book.name.replace(/\.[^.]+$/, '')
    return stem || book.name
  }

  function displayAuthor(book: { name: string }): string {
    const state = meta.value[book.name]
    return state?.status === 'loaded' ? (state.meta.author ?? '') : ''
  }

  return {
    books,
    loading,
    loadError,
    meta,
    loadBooks,
    loadMeta,
    uploadWithProgress,
    metaFor,
    deleteBook,
    displayTitle,
    displayAuthor,
    coverFor: coverUrl,
  }
})

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError || err instanceof UnavailableError) return err.message
  if (err instanceof Error) return err.message
  return String(err)
}
