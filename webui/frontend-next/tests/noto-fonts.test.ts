// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  __resetNotoFontFaceCacheForTests,
  appFontFaceCss,
  cssFontStack,
  ensureAppFontFace,
  formatFontBytes,
  fontFaceRule,
  loadNotoFontFaceCss,
  NOTO_FONT_ASSETS,
  notoAsset,
  selectedNotoAssets,
} from '../src/lib/noto-fonts'
import { ORIGINAL_DEFAULT_PRESET, type LayoutSettings } from '../src/lib/layout-presets'

const sans = NOTO_FONT_ASSETS[0]!
const serif = NOTO_FONT_ASSETS[1]!

describe('bundled Noto font assets', () => {
  it('declares both bundled collections with verified metadata', () => {
    expect(NOTO_FONT_ASSETS.map((asset) => asset.value)).toEqual(['noto-sans-sc', 'noto-serif-sc'])
    expect(sans.family).toBe('Noto Sans CJK SC')
    expect(sans.postscript).toBe('NotoSansCJKsc-Regular')
    expect(sans.bundledFile).toBe('NotoSansCJK-Regular.ttc')
    expect(serif.family).toBe('Noto Serif CJK SC')
    expect(serif.postscript).toBe('NotoSerifCJKsc-Regular')
    expect(serif.bundledFile).toBe('NotoSerifCJK-Regular.ttc')
    expect(NOTO_FONT_ASSETS.every((asset) => asset.bytes > 10 * 1024 * 1024)).toBe(true)
  })

  it('keeps the three generic stacks unchanged and adds Noto stacks with generic fallbacks', () => {
    expect(cssFontStack('original')).toBe('inherit')
    expect(cssFontStack('serif')).toBe('Georgia, "Times New Roman", serif')
    expect(cssFontStack('sans')).toBe('Arial, Helvetica, sans-serif')
    expect(cssFontStack('noto-sans-sc')).toBe('"Noto Sans CJK SC", sans-serif')
    expect(cssFontStack('noto-serif-sc')).toBe('"Noto Serif CJK SC", serif')
    expect(cssFontStack('unknown' as never)).toBe('inherit')
  })

  it('builds @font-face rules with the PostScript fragment identifier', () => {
    expect(fontFaceRule(sans, '/next/fonts/NotoSansCJK-Regular.ttc'))
      .toBe('@font-face { font-family: "Noto Sans CJK SC"; src: url("/next/fonts/NotoSansCJK-Regular.ttc#NotoSansCJKsc-Regular") format("collection"); }')
    expect(appFontFaceCss().split('\n')).toHaveLength(2)
    expect(appFontFaceCss()).toContain(`${sans.bundledFile}#${sans.postscript}`)
    expect(appFontFaceCss()).toContain(`${serif.bundledFile}#${serif.postscript}`)
  })

  it('sizes are human readable in MiB', () => {
    expect(formatFontBytes(sans.bytes)).toBe('18.6 MiB')
    expect(formatFontBytes(serif.bytes)).toBe('25.1 MiB')
    expect(formatFontBytes(1024 * 1024)).toBe('1.00 MiB')
  })

  it('collects only the bundled families selected by the given settings', () => {
    const draft: LayoutSettings = {
      ...ORIGINAL_DEFAULT_PRESET.settings,
      source: { ...ORIGINAL_DEFAULT_PRESET.settings.source, fontFamily: 'noto-sans-sc' },
      translation: { ...ORIGINAL_DEFAULT_PRESET.settings.translation, fontFamily: 'noto-serif-sc' },
    }
    expect(selectedNotoAssets(draft).map((asset) => asset.value)).toEqual(['noto-sans-sc', 'noto-serif-sc'])
    const mixed: LayoutSettings[] = [
      draft,
      { ...draft, source: { ...draft.source, fontFamily: 'sans' }, translation: { ...draft.translation, fontFamily: 'noto-sans-sc' } },
    ]
    expect(selectedNotoAssets(mixed).map((asset) => asset.value)).toEqual(['noto-sans-sc', 'noto-serif-sc'])
    expect(selectedNotoAssets(ORIGINAL_DEFAULT_PRESET.settings)).toEqual([])
    expect(notoAsset('original')).toBeNull()
  })

  it('installs the app font-face style once and stays idempotent', () => {
    document.head.innerHTML = ''
    ensureAppFontFace(document)
    const style = document.getElementById('mollibrary-noto-font-faces')!
    expect(style.textContent).toContain(`fonts/${sans.bundledFile}#${sans.postscript}`)
    ensureAppFontFace(document)
    expect(document.querySelectorAll('#mollibrary-noto-font-faces')).toHaveLength(1)
  })
})

describe('reader font data loading', () => {
  beforeEach(() => {
    __resetNotoFontFaceCacheForTests()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function stubFontFetch(payloads: Record<string, Uint8Array>): { calls: string[] } {
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string | URL | Request) => {
      const href = typeof url === 'string' ? url : url instanceof Request ? url.url : url.href
      calls.push(href)
      const file = href.split('/').at(-1)?.split('#')[0] ?? ''
      const bytes = payloads[file]
      if (!bytes) return { ok: false, status: 404 }
      return { ok: true, status: 200, arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) }
    }))
    return { calls }
  }

  it('fetches each selected font once and returns data-url rules', async () => {
    const { calls } = stubFontFetch({
      'NotoSansCJK-Regular.ttc': new Uint8Array([1, 2, 3]),
      'NotoSerifCJK-Regular.ttc': new Uint8Array([4, 5]),
    })

    const first = await loadNotoFontFaceCss(['noto-sans-sc', 'noto-sans-sc'])
    expect(calls).toHaveLength(1)
    expect(calls[0]).toContain('fonts/NotoSansCJK-Regular.ttc')
    expect(first).toContain('data:font/collection;base64,')
    expect(first).toContain('#NotoSansCJKsc-Regular')
    expect(first).not.toContain('Noto Serif')

    const second = await loadNotoFontFaceCss(['noto-sans-sc'])
    expect(calls).toHaveLength(1)
    expect(second).toBe(first)

    const both = await loadNotoFontFaceCss(['noto-sans-sc', 'noto-serif-sc'])
    expect(calls).toHaveLength(2)
    expect(both).toContain('Noto Serif CJK SC')
  })

  it('returns an empty string when no bundled family is selected', async () => {
    const { calls } = stubFontFetch({})
    await expect(loadNotoFontFaceCss([])).resolves.toBe('')
    await expect(loadNotoFontFaceCss(['original', 'serif', 'sans'])).resolves.toBe('')
    expect(calls).toHaveLength(0)
  })

  it('rejects and drops the cached promise when the asset request fails', async () => {
    const { calls } = stubFontFetch({})
    await expect(loadNotoFontFaceCss(['noto-serif-sc'])).rejects.toThrow('font asset request failed: 404')
    await expect(loadNotoFontFaceCss(['noto-serif-sc'])).rejects.toThrow('font asset request failed: 404')
    expect(calls).toHaveLength(2)
  })
})
