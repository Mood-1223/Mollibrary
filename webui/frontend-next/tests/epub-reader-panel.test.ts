// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import EpubReaderPanel from '../src/components/EpubReaderPanel.vue'
import type { OutputRow } from '../src/api'
import { i18n } from '../src/i18n'
import {
  cloneLayoutSettings,
  createLayoutPreset,
  ORIGINAL_DEFAULT_PRESET,
  type LayoutPreset,
  type LayoutSettings,
} from '../src/lib/layout-presets'
import { CURRENT_DRAFT_ID } from '../src/lib/epub-reader'

interface FakeLocation { start: { href: string; cfi: string } }
interface FakeRendition {
  themes: { default: ReturnType<typeof vi.fn> }
  location: FakeLocation | null
  displayedTargets: (string | undefined)[]
  display: (target?: string) => Promise<void>
  prev: () => Promise<void>
  next: () => Promise<void>
  jumpTo: (index: number) => void
  getContents: () => unknown[]
  destroy: ReturnType<typeof vi.fn>
}
interface FakeBook {
  input: ArrayBuffer
  ready: Promise<void>
  loaded: { navigation: Promise<{ toc: { href: string; label: string }[] }> }
  spine: {
    hooks: { content: { register: ReturnType<typeof vi.fn> } }
    get: (index: number) => { href: string } | null
  }
  renditions: FakeRendition[]
  renderTo: (element: HTMLElement) => FakeRendition
  destroy: ReturnType<typeof vi.fn>
}

const { books, createBook } = vi.hoisted(() => {
  const chapterHrefs = ['chapter-1.xhtml', 'chapter-2.xhtml', 'chapter-3.xhtml']
  const books: unknown[] = []
  function at(index: number): string {
    return chapterHrefs[index] ?? chapterHrefs[0]!
  }
  function createBook(input: ArrayBuffer) {
    const renditions: FakeRendition[] = []
    const book = {
      input,
      ready: Promise.resolve(),
      loaded: {
        navigation: Promise.resolve({
          toc: [
            { href: 'chapter-1.xhtml', label: 'Chapter 1' },
            { href: 'chapter-2.xhtml', label: 'Chapter 2' },
            { href: 'chapter-3.xhtml', label: 'Chapter 3' },
          ],
        }),
      },
      spine: {
        hooks: { content: { register: vi.fn() } },
        get: (index: number) => (index === 0 ? { href: 'chapter-1.xhtml' } : null),
      },
      renditions,
      renderTo: (_element: HTMLElement): FakeRendition => {
        let chapterIndex = 0
        const rendition: FakeRendition = {
          themes: { default: vi.fn() },
          location: null,
          displayedTargets: [],
          display: async (target?: string) => {
            rendition.displayedTargets.push(target)
            const href = (target ?? 'chapter-1.xhtml').split('#')[0] ?? 'chapter-1.xhtml'
            const found = chapterHrefs.indexOf(href)
            if (found >= 0) chapterIndex = found
            rendition.location = { start: { href: at(chapterIndex), cfi: `cfi-${chapterIndex}` } }
          },
          prev: async () => {
            chapterIndex = Math.max(0, chapterIndex - 1)
            rendition.location = { start: { href: at(chapterIndex), cfi: `cfi-${chapterIndex}` } }
          },
          next: async () => {
            chapterIndex = Math.min(chapterHrefs.length - 1, chapterIndex + 1)
            rendition.location = { start: { href: at(chapterIndex), cfi: `cfi-${chapterIndex}` } }
          },
          jumpTo: (index: number) => {
            chapterIndex = index
            rendition.location = { start: { href: at(chapterIndex), cfi: `cfi-${chapterIndex}` } }
          },
          getContents: () => [],
          destroy: vi.fn(),
        }
        renditions.push(rendition)
        return rendition
      },
      destroy: vi.fn(),
    }
    books.push(book)
    return book
  }
  return { books, createBook }
})

const { outputRow, outputRows } = vi.hoisted(() => {
  const outputRow: OutputRow = {
    name: 'demo.epub',
    size: 1024,
    mtime: 0,
    temp: false,
    preview: false,
    layout: false,
    locale: null,
    book: 'Demo',
    format: 'epub',
    canonical: true,
    run_id: null,
  }
  const outputRows = [outputRow]
  return { outputRow, outputRows }
})

vi.mock('epubjs', () => ({ default: (input: ArrayBuffer) => createBook(input) }))

vi.mock('../src/api', () => ({
  api: { outputs: vi.fn(async () => [...outputRows]) },
  downloadUrl: (path: string, params: Record<string, string>) =>
    `${path}?${new URLSearchParams(params).toString()}`,
}))

function makeDraftSettings(): LayoutSettings {
  return cloneLayoutSettings(ORIGINAL_DEFAULT_PRESET.settings)
}

function makePresets(): { presets: LayoutPreset[]; presetA: LayoutPreset; presetB: LayoutPreset } {
  const defaults = cloneLayoutSettings(ORIGINAL_DEFAULT_PRESET.settings)
  const presetA = createLayoutPreset('Preset A', {
    ...defaults,
    pageMargin: 48,
    readingOrder: 'translation-only',
    source: { ...defaults.source, fontSize: 20 },
  })
  const presetB = createLayoutPreset('Preset B', {
    ...defaults,
    readingOrder: 'source-first',
    source: { ...defaults.source, fontSize: 24 },
  })
  return {
    presets: [
      { ...ORIGINAL_DEFAULT_PRESET, settings: cloneLayoutSettings(ORIGINAL_DEFAULT_PRESET.settings) },
      presetA,
      presetB,
    ],
    presetA,
    presetB,
  }
}

let wrapper: VueWrapper | null = null

async function mountPanel(props: { settings?: LayoutSettings; presets?: LayoutPreset[]; initialName?: string } = {}): Promise<VueWrapper> {
  wrapper = mount(EpubReaderPanel, {
    props: {
      settings: props.settings ?? makeDraftSettings(),
      presets: props.presets ?? makePresets().presets,
      initialName: props.initialName,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  return wrapper
}

function buttonByText(text: string): ReturnType<VueWrapper['findAll']>[number] {
  const button = wrapper!.findAll('button').find((candidate) => candidate.text().trim() === text)
  if (!button) throw new Error(`missing button with text ${text}`)
  return button
}

function buttonByAriaLabel(label: string): ReturnType<VueWrapper['findAll']>[number] {
  const button = wrapper!.findAll('button').find((candidate) => candidate.attributes('aria-label') === label)
  if (!button) throw new Error(`missing button with aria-label ${label}`)
  return button
}

function selects(): ReturnType<VueWrapper['findAll']> {
  return wrapper!.findAll('select')
}

function chapterSelect(): ReturnType<VueWrapper['findAll']>[number] {
  return selects()[1]!
}

function lastTheme(rendition: FakeRendition): Record<string, Record<string, string>> {
  const calls = rendition.themes.default.mock.calls as [[Record<string, Record<string, string>>]]
  expect(calls.length).toBeGreaterThan(0)
  return calls[calls.length - 1]![0]!
}

function singleRendition(): FakeRendition {
  const book = books.at(-1) as FakeBook
  return book.renditions[0]!
}

function dualRenditions(): [FakeRendition, FakeRendition] {
  const pair = books.slice(-2) as FakeBook[]
  return [pair[0]!.renditions[0]!, pair[1]!.renditions[0]!]
}

beforeEach(() => {
  books.length = 0
  vi.clearAllMocks()
  vi.stubGlobal('fetch', vi.fn(async () =>
    ({ ok: true, status: 200, arrayBuffer: async () => new ArrayBuffer(16) })))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  outputRows.splice(0, outputRows.length, outputRow)
  vi.unstubAllGlobals()
})

describe('EpubReaderPanel modes', () => {
  it('single screen renders one rendition and pages it independently', async () => {
    await mountPanel()

    expect(books).toHaveLength(1)
    const rendition = singleRendition()
    expect(rendition.displayedTargets).toEqual(['chapter-1.xhtml'])
    expect(lastTheme(rendition).body?.margin).toBe('32px !important')

    await buttonByAriaLabel('下一页').trigger('click')
    await flushPromises()
    expect(rendition.location?.start.href).toBe('chapter-2.xhtml')

    await buttonByAriaLabel('上一页').trigger('click')
    await flushPromises()
    expect(rendition.location?.start.href).toBe('chapter-1.xhtml')
  })

  it('bilingual synced mode keeps both screens on the same position', async () => {
    await mountPanel()
    await buttonByText('双语同步').trigger('click')
    await flushPromises()

    expect(books).toHaveLength(3)
    const [source, translation] = dualRenditions()
    expect(source.displayedTargets).toEqual(['chapter-1.xhtml'])
    expect(translation.displayedTargets).toEqual(['chapter-1.xhtml'])
    expect(lastTheme(source)['.bilingual-translation']?.display).toBe('none !important')
    expect(lastTheme(translation)['.bilingual-source']?.display).toBe('none !important')

    await buttonByAriaLabel('下一页').trigger('click')
    await flushPromises()
    expect(source.location?.start.href).toBe('chapter-2.xhtml')
    expect(translation.location?.start.href).toBe('chapter-2.xhtml')
    expect(translation.displayedTargets).toHaveLength(1)

    translation.jumpTo(0)
    await buttonByAriaLabel('下一页').trigger('click')
    await flushPromises()
    expect(source.location?.start.href).toBe('chapter-3.xhtml')
    expect(translation.displayedTargets).toEqual(['chapter-1.xhtml', 'cfi-2'])
    expect((chapterSelect().element as HTMLSelectElement).value).toBe('chapter-3.xhtml')
  })

  it('compare mode starts both screens on the shared chapter without page sync', async () => {
    await mountPanel()
    await buttonByText('排版对照').trigger('click')
    await flushPromises()

    expect(books).toHaveLength(3)
    const [left, right] = dualRenditions()
    expect(left.displayedTargets).toEqual(['chapter-1.xhtml'])
    expect(right.displayedTargets).toEqual(['chapter-1.xhtml'])
    expect(buttonByText('排版对照').attributes('aria-pressed')).toBe('true')
    expect(buttonByText('单屏').attributes('aria-pressed')).toBe('false')
    expect(wrapper!.text()).toContain('只共享所选章节')
  })

  it('compare mode applies a different preset to each screen only', async () => {
    const { presets, presetA, presetB } = makePresets()
    await mountPanel({ presets })
    await buttonByText('排版对照').trigger('click')
    await flushPromises()

    const [left, right] = dualRenditions()
    expect(lastTheme(left).body?.margin).toBe('32px !important')
    expect(lastTheme(right)['.bilingual-source']?.fontSize).toBe('16px')

    const screenSelects = selects()
    expect(screenSelects).toHaveLength(4)
    await screenSelects[2]!.setValue(presetA.id)
    await flushPromises()

    let leftTheme = lastTheme(left)
    expect(leftTheme.body?.margin).toBe('48px !important')
    expect(leftTheme['.bilingual-source']?.fontSize).toBe('20px')
    expect(leftTheme['.bilingual-source']?.display).toBe('none !important')
    let rightTheme = lastTheme(right)
    expect(rightTheme.body?.margin).toBe('32px !important')
    expect(rightTheme['.bilingual-source']?.fontSize).toBe('16px')
    expect(rightTheme['.bilingual-source']?.display).toBe('block')

    await selects()[3]!.setValue(presetB.id)
    await flushPromises()

    rightTheme = lastTheme(right)
    expect(rightTheme['.bilingual-source']?.fontSize).toBe('24px')
    expect(rightTheme['.bilingual-source']?.display).toBe('block')
    leftTheme = lastTheme(left)
    expect(leftTheme['.bilingual-source']?.fontSize).toBe('20px')
    expect(leftTheme.body?.margin).toBe('48px !important')
  })

  it('compare mode pages each screen independently while the chapter select follows the paged screen', async () => {
    await mountPanel()
    await buttonByText('排版对照').trigger('click')
    await flushPromises()

    const [left, right] = dualRenditions()

    await buttonByAriaLabel('第 1 屏下一页').trigger('click')
    await flushPromises()
    expect(left.location?.start.href).toBe('chapter-2.xhtml')
    expect(right.location?.start.href).toBe('chapter-1.xhtml')
    expect(right.displayedTargets).toHaveLength(1)
    expect((selects()[1]!.element as HTMLSelectElement).value).toBe('chapter-2.xhtml')

    await buttonByAriaLabel('第 1 屏下一页').trigger('click')
    await flushPromises()
    expect(left.location?.start.href).toBe('chapter-3.xhtml')
    expect(right.location?.start.href).toBe('chapter-1.xhtml')
    expect(right.displayedTargets).toHaveLength(1)
    expect((selects()[1]!.element as HTMLSelectElement).value).toBe('chapter-3.xhtml')

    await buttonByAriaLabel('第 2 屏下一页').trigger('click')
    await flushPromises()
    expect(right.location?.start.href).toBe('chapter-2.xhtml')
    expect(left.location?.start.href).toBe('chapter-3.xhtml')
    expect(left.displayedTargets).toHaveLength(1)
    expect((selects()[1]!.element as HTMLSelectElement).value).toBe('chapter-2.xhtml')

    await buttonByAriaLabel('第 1 屏上一页').trigger('click')
    await flushPromises()
    expect(left.location?.start.href).toBe('chapter-2.xhtml')
    expect(right.location?.start.href).toBe('chapter-2.xhtml')
    expect(left.displayedTargets).toHaveLength(1)
  })

  it('compare mode still jumps both screens when the shared chapter changes', async () => {
    await mountPanel()
    await buttonByText('排版对照').trigger('click')
    await flushPromises()

    const [left, right] = dualRenditions()
    await buttonByAriaLabel('第 1 屏下一页').trigger('click')
    await flushPromises()
    expect(left.location?.start.href).toBe('chapter-2.xhtml')
    expect(right.location?.start.href).toBe('chapter-1.xhtml')

    await chapterSelect().setValue('chapter-3.xhtml')
    await flushPromises()
    expect(left.displayedTargets).toEqual(['chapter-1.xhtml', 'chapter-3.xhtml'])
    expect(right.displayedTargets).toEqual(['chapter-1.xhtml', 'chapter-3.xhtml'])
    expect(left.location?.start.href).toBe('chapter-3.xhtml')
    expect(right.location?.start.href).toBe('chapter-3.xhtml')
  })

  it('compare mode follows the current workbench draft on the screen set to it', async () => {
    await mountPanel()
    await buttonByText('排版对照').trigger('click')
    await flushPromises()

    const [left, right] = dualRenditions()
    const screenSelects = selects()
    expect((screenSelects[3]!.element as HTMLSelectElement).value).toBe(CURRENT_DRAFT_ID)

    await wrapper!.setProps({ settings: { ...makeDraftSettings(), pageMargin: 64 } })
    await flushPromises()

    expect(lastTheme(right).body?.margin).toBe('64px !important')
    expect(lastTheme(left).body?.margin).toBe('32px !important')
  })
})

describe('EpubReaderPanel initial selection', () => {
  it('initialName opens the requested output instead of the newest one', async () => {
    const requested = { ...outputRow, name: 'trial_bilingual_preview.epub', mtime: 1 }
    outputRows.splice(0, outputRows.length, outputRow, requested)
    await mountPanel({ initialName: requested.name })

    expect(books).toHaveLength(1)
    expect((selects()[0]!.element as HTMLSelectElement).value).toBe(requested.name)
  })

  it('initialName falls back to the newest output when the requested file is missing', async () => {
    await mountPanel({ initialName: 'gone_bilingual_preview.epub' })

    expect((selects()[0]!.element as HTMLSelectElement).value).toBe(outputRow.name)
  })

  it('without initialName the newest output stays selected and reloads keep it', async () => {
    await mountPanel()

    expect((selects()[0]!.element as HTMLSelectElement).value).toBe(outputRow.name)
  })

  it('labels locale variants with the locale tag instead of the raw filename', async () => {
    outputRows.splice(0, outputRows.length, outputRow, {
      ...outputRow, name: 'demo_bilingual_zh-hans.epub', canonical: false,
      locale: 'zh-hans', mtime: 1,
    })
    await mountPanel()

    const options = selects()[0]!.findAll('option').map((option) => option.text())
    expect(options).toContain('Demo · 正式译本')
    expect(options).toContain('Demo · 语言 zh-hans')
  })

  it('applies initialName that arrives after the output list has loaded', async () => {
    const later = { ...outputRow, name: 'trial_bilingual_preview.epub', mtime: 1 }
    outputRows.splice(0, outputRows.length, outputRow, later)
    await mountPanel()
    expect((selects()[0]!.element as HTMLSelectElement).value).toBe(outputRow.name)

    await wrapper!.setProps({ initialName: later.name })
    await flushPromises()
    expect((selects()[0]!.element as HTMLSelectElement).value).toBe(later.name)
  })
})
