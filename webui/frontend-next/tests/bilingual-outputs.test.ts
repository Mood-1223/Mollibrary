import { describe, expect, it } from 'vitest'
import { isConvertibleOutput, isLayoutSourceOutput } from '../src/lib/bilingual-outputs'
import type { OutputRow } from '../src/api'

function row(overrides: Partial<OutputRow> = {}): OutputRow {
  return {
    name: 'book_bilingual.epub', size: 1, mtime: 0, temp: false, preview: false,
    layout: false, locale: null, book: 'book.epub', format: 'epub',
    canonical: true, run_id: null,
    ...overrides,
  }
}

describe('bilingual output predicates', () => {
  it('canonical, locale variants and layout versions are convertible', () => {
    expect(isConvertibleOutput(row())).toBe(true)
    expect(isConvertibleOutput(row({
      canonical: false, locale: 'zh-hans', name: 'book_bilingual_zh-hans.epub',
    }))).toBe(true)
    expect(isConvertibleOutput(row({
      canonical: false, layout: true, name: 'book_bilingual_layout_a1b2c3d4e5f6.epub',
    }))).toBe(true)
    expect(isConvertibleOutput(row({
      canonical: false, preview: true, layout: true,
      name: 'book_bilingual_preview_layout_a1b2c3d4e5f6.epub',
    }))).toBe(true)
    expect(isConvertibleOutput(row({
      canonical: false, locale: 'zh-hans', layout: true,
      name: 'book_bilingual_zh-hans_layout_a1b2c3d4e5f6.epub',
    }))).toBe(true)
    expect(isConvertibleOutput(row({
      canonical: false, study: 'ja-short', name: 'book_bilingual_ja-short.epub',
    }))).toBe(true)
    expect(isConvertibleOutput(row({
      canonical: false, preview: true, study: 'ja-reading',
      name: 'book_bilingual_preview_ja-reading.epub',
    }))).toBe(true)
  })

  it('temp files and plain previews are never convertible', () => {
    expect(isConvertibleOutput(row({ temp: true, canonical: false, name: 'book_bilingual_temp.epub' }))).toBe(false)
    expect(isConvertibleOutput(row({
      temp: true, canonical: false, layout: true,
      name: 'book_bilingual_temp_layout_a1b2c3d4e5f6.epub',
    }))).toBe(false)
    expect(isConvertibleOutput(row({
      canonical: false, preview: true, name: 'book_bilingual_preview.epub',
    }))).toBe(false)
  })

  it('layout sources accept epub canonical/preview/variant/layout but reject temp and non-epub', () => {
    expect(isLayoutSourceOutput(row())).toBe(true)
    expect(isLayoutSourceOutput(row({
      canonical: false, preview: true, name: 'book_bilingual_preview.epub',
    }))).toBe(true)
    expect(isLayoutSourceOutput(row({
      canonical: false, locale: 'zh-hans', name: 'book_bilingual_zh-hans.epub',
    }))).toBe(true)
    expect(isLayoutSourceOutput(row({
      canonical: false, layout: true, name: 'book_bilingual_layout_a1b2c3d4e5f6.epub',
    }))).toBe(true)
    expect(isLayoutSourceOutput(row({
      temp: true, canonical: false, name: 'book_bilingual_temp.epub',
    }))).toBe(false)
    expect(isLayoutSourceOutput(row({ format: 'pdf', name: 'book_bilingual.pdf' }))).toBe(false)
  })
})
