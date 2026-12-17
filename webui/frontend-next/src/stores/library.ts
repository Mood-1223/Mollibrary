import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, ApiError, coverUrl, UnavailableError } from '../api'
import type { BookMeta, BookRow } from '../api'

export type BookMetaState =
  | { status: 'loading' }
  | { status: 'loaded'; meta: BookMeta }
  | { status: 'failed' }

export const useLibraryStore = defineStore('library', () => {
  const books = ref<BookRow[]>([])
  const loading = ref(false)
  const loadError = ref<string | null>(null)
  const meta = ref<Record<string, BookMetaState>>({})

  // A slow initial scan may finish after an upload or a move to trash.
  // Keep those local changes, and discard responses superseded by a newer scan.
  let inFlight: Set<string> | undefined
  async function loadBooks(reindex = false): Promise<void> {
    const changed = new Set<string>()
    inFlight = changed
    loading.value = true
    loadError.value = null
    try {
      const rows = await api.listBooks(reindex)
      if (inFlight !== changed) return
      const previous = new Map(books.value.map((b) => [b.name, b.revision]))
      for (const row of rows) {
        if (reindex || (previous.has(row.name) && previous.get(row.name) !== row.revision)) delete meta.value[row.name]
      }
      books.value = [
        ...books.value.filter(row => changed.has(row.name)),
        ...rows.filter(row => !changed.has(row.name)),
      ]
    } catch (err) {
      if (inFlight === changed) loadError.value = errorMessage(err)
    } finally {
      if (inFlight === changed) {
        loading.value = false
        inFlight = undefined
      }
    }
  }

  function metaFor(name: string): BookMetaState {
    return meta.value[name] ?? { status: 'loading' }
  }

  async function loadMeta(name: string): Promise<void> {
    if (meta.value[name] && meta.value[name]!.status !== 'failed') return
    meta.value = { ...meta.value, [name]: { status: 'loading' } }
    try {
      const row = await api.bookMeta(name)
      meta.value = { ...meta.value, [name]: { status: 'loaded', meta: row } }
    } catch {
      meta.value = { ...meta.value, [name]: { status: 'failed' } }
    }
  }

  async function uploadWithProgress(file: File, onProgress: (pct: number) => void) {
    const row = await api.uploadBook(file, onProgress)
    if (row.layout_output) return row
    inFlight?.add(row.name)
    books.value = [row, ...books.value.filter((b) => b.name !== row.name)]
    delete meta.value[row.name]
    return row
  }

  async function deleteBook(name: string) {
    const result = await api.deleteBook(name)
    inFlight?.add(name)
    const next = { ...meta.value }
    delete next[name]
    meta.value = next
    books.value = books.value.filter((b) => b.name !== name)
    return result.trash_id
  }

  function displayTitle(book: { name: string; title?: string }): string {
    if (book.title) return book.title
    const state = meta.value[book.name]
    if (state?.status === 'loaded' && state.meta.title) return state.meta.title
    const stem = book.name.replace(/\.[^.]+$/, '')
    return stem || book.name
  }

  function displayAuthor(book: { name: string; author?: string }): string {
    if (book.author) return book.author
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
