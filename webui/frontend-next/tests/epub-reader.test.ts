// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import {
  ensureReaderFontFace,
  flattenNavigation,
  prepareEpubDocument,
  readerTheme,
  type EpubNavigationItem,
} from '../src/lib/epub-reader'
import { ORIGINAL_DEFAULT_PRESET, type LayoutSettings } from '../src/lib/layout-presets'
import { selectedNotoAssets } from '../src/lib/noto-fonts'

function settingsWith(patch: Partial<LayoutSettings['source']>): LayoutSettings {
  return {
    ...ORIGINAL_DEFAULT_PRESET.settings,
    source: { ...ORIGINAL_DEFAULT_PRESET.settings.source, ...patch },
  }
}

describe('EPUB reader helpers', () => {
  it('flattens nested navigation while preserving order and depth', () => {
    const toc: EpubNavigationItem[] = [{
      href: 'chapter-1.xhtml',
      label: '第一章',
      subitems: [{ href: 'chapter-1.xhtml#part', label: '小节' }],
    }]

    expect(flattenNavigation(toc)).toEqual([
      { id: '0:chapter-1.xhtml', href: 'chapter-1.xhtml', label: '第一章', depth: 0 },
      { id: '1:chapter-1.xhtml#part', href: 'chapter-1.xhtml#part', label: '小节', depth: 1 },
    ])
  })

  it('applies separate source and translation styles and hides the other pane', () => {
    const settings = ORIGINAL_DEFAULT_PRESET.settings
    const source = readerTheme(settings, 'source')
    const translation = readerTheme(settings, 'translation')

    expect(source['.bilingual-source']?.fontSize).toBe('16px')
    expect(source['.bilingual-translation']?.display).toBe('none !important')
    expect(translation['.bilingual-source']?.display).toBe('none !important')
    expect(translation['.bilingual-translation']?.color).toBe('rgb(54, 54, 54)')
  })

  it('blocks scripts, remote-capable containers, event handlers and refresh while preserving paired layout', () => {
    // Keep the fixture in a detached document so happy-dom's default disabled
    // iframe loading remains in effect while prepareEpubDocument sanitizes it.
    const readerDocument = new DOMParser().parseFromString(
      '<!doctype html><html><head></head><body></body></html>',
      'text/html',
    )
    readerDocument.body.innerHTML = `
      <main>
        <div class="bilingual-source" onclick="run()"><p>Source</p></div>
        <div class="bilingual-translation"><p>译文</p></div>
        <p id="keep">Keep this unrelated paragraph.</p>
        <script>run()</script>
        <iframe></iframe>
        <a id="unsafe-link" href="javascript:run()">Unsafe</a>
        <meta http-equiv="refresh" content="0;url=https://example.invalid">
      </main>`

    prepareEpubDocument(readerDocument, 'translation-first')

    const main = readerDocument.querySelector('main')!
    expect(main.firstElementChild?.classList.contains('bilingual-translation')).toBe(true)
    expect(main.children[1]?.classList.contains('bilingual-source')).toBe(true)
    expect(main.querySelector('#keep')).not.toBeNull()
    expect(main.querySelector('script, iframe, meta[http-equiv="refresh"]')).toBeNull()
    expect(main.querySelector('.bilingual-source')?.hasAttribute('onclick')).toBe(false)
    expect(main.querySelector('#unsafe-link')?.hasAttribute('href')).toBe(false)
    expect(readerDocument.querySelector('meta[data-mollibrary-reader-csp]')?.getAttribute('content'))
      .toContain("connect-src 'none'")
    expect(readerDocument.querySelector('meta[data-mollibrary-reader-csp]')?.getAttribute('content'))
      .toContain("base-uri 'self' blob:")
    const csp = readerDocument.querySelector('meta[data-mollibrary-reader-csp]')?.getAttribute('content') ?? ''
    expect(csp).toContain("script-src 'none'")
    expect(csp).toContain("object-src 'none'")
    expect(csp).toContain("frame-src 'none'")
    const imgSrcAllowlist = csp.match(/(?:^|;)\s*img-src\s+([^;]+)/)?.[1]?.trim().split(/\s+/) ?? []
    expect(imgSrcAllowlist).toEqual(['data:', 'blob:'])

    prepareEpubDocument(readerDocument, 'source-first')
    expect(main.firstElementChild?.classList.contains('bilingual-source')).toBe(true)
    expect(main.children[1]?.classList.contains('bilingual-translation')).toBe(true)
  })

  it('maps bundled Noto families to their stacks and selects them for embedding', () => {
    const sans = readerTheme(settingsWith({ fontFamily: 'noto-sans-sc' }), 'both')
    expect(sans['.bilingual-source']?.fontFamily).toBe('"Noto Sans CJK SC", sans-serif')

    const serif = settingsWith({ fontFamily: 'noto-serif-sc' })
    const theme = readerTheme({ ...serif, translation: { ...serif.translation, fontFamily: 'noto-serif-sc' } }, 'both')
    expect(theme['.bilingual-source']?.fontFamily).toBe('"Noto Serif CJK SC", serif')

    const assets = selectedNotoAssets([serif])
    expect(assets.map((asset) => asset.postscript)).toEqual(['NotoSerifCJKsc-Regular'])
    expect(selectedNotoAssets([ORIGINAL_DEFAULT_PRESET.settings])).toEqual([])
  })

  it('injects, updates and removes the reader font-face style without touching theme rules', () => {
    document.head.innerHTML = ''
    document.body.innerHTML = '<div class="bilingual-source"><p>Source</p></div>'

    ensureReaderFontFace(document, '')
    expect(document.getElementById('mollibrary-reader-font-faces')).toBeNull()

    ensureReaderFontFace(document, '@font-face { font-family: "Noto Sans CJK SC"; }')
    const style = document.getElementById('mollibrary-reader-font-faces')!
    expect(style.textContent).toContain('Noto Sans CJK SC')

    ensureReaderFontFace(document, '@font-face { font-family: "Noto Serif CJK SC"; }')
    const updated = document.getElementById('mollibrary-reader-font-faces')!
    expect(updated).toBe(style)
    expect(updated.textContent).toContain('Noto Serif CJK SC')
    expect(updated.textContent).not.toContain('Noto Sans CJK SC')

    ensureReaderFontFace(document, '')
    expect(document.getElementById('mollibrary-reader-font-faces')).toBeNull()
  })
})
