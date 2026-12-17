import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { api, type BookRow } from '../src/api'
import { useLibraryStore } from '../src/stores/library'

function book(name: string): BookRow {
  return {
    name, type: 'epub', size: 100, mtime: 1, has_bilingual: false, has_temp: false,
    has_preview: false, bin_done: null, bin_corrupted: false, bin_error: null, terms_count: 0,
  }
}

beforeEach(() => { setActivePinia(createPinia()) })
afterEach(() => { vi.restoreAllMocks() })

it('keeps completed uploads and removals when an earlier index scan returns', async () => {
  const library = useLibraryStore()
  const original = book('original.epub')
  const added = book('added.epub')
  const removed = book('removed.epub')
  let finish!: (rows: BookRow[]) => void
  vi.spyOn(api, 'listBooks').mockImplementation(() => new Promise(resolve => { finish = resolve }))
  vi.spyOn(api, 'uploadBook').mockResolvedValue(added)
  vi.spyOn(api, 'deleteBook').mockResolvedValue({ ok: true, trash_id: 'removed' })
  const scan = library.loadBooks()
  await library.uploadWithProgress(new File([], added.name), () => {})
  await library.deleteBook(removed.name)
  finish([original, removed])
  await scan
  expect(library.books).toEqual([added, original])
  expect(library.loading).toBe(false)
})

it('ignores an older response after a newer rescan completes', async () => {
  const library = useLibraryStore()
  let finish!: (rows: BookRow[]) => void
  vi.spyOn(api, 'listBooks')
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce([book('new.epub')])
  const first = library.loadBooks()
  await library.loadBooks(true)
  finish([book('old.epub')])
  await first
  expect(library.books).toEqual([book('new.epub')])
})
