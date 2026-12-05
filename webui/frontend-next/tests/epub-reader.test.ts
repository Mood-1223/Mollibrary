// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import {
  flattenNavigation,
  prepareEpubDocument,
  readerTheme,
  type EpubNavigationItem,
} from '../src/lib/epub-reader'
import { ORIGINAL_DEFAULT_PRESET } from '../src/lib/layout-presets'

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
    document.body.innerHTML = `
      <main>
        <div class="bilingual-source" onclick="run()"><p>Source</p></div>
        <div class="bilingual-translation"><p>译文</p></div>
        <p id="keep">Keep this unrelated paragraph.</p>
        <script>run()</script>
        <iframe></iframe>
        <a id="unsafe-link" href="javascript:run()">Unsafe</a>
        <meta http-equiv="refresh" content="0;url=https://example.invalid">
      </main>`

    prepareEpubDocument(document, 'translation-first')

    const main = document.querySelector('main')!
    expect(main.firstElementChild?.classList.contains('bilingual-translation')).toBe(true)
    expect(main.children[1]?.classList.contains('bilingual-source')).toBe(true)
    expect(main.querySelector('#keep')).not.toBeNull()
    expect(main.querySelector('script, iframe, meta[http-equiv="refresh"]')).toBeNull()
    expect(main.querySelector('.bilingual-source')?.hasAttribute('onclick')).toBe(false)
    expect(main.querySelector('#unsafe-link')?.hasAttribute('href')).toBe(false)
    expect(document.querySelector('meta[data-mollibrary-reader-csp]')?.getAttribute('content'))
      .toContain("connect-src 'none'")
    expect(document.querySelector('meta[data-mollibrary-reader-csp]')?.getAttribute('content'))
      .toContain("base-uri 'self' blob:")

    prepareEpubDocument(document, 'source-first')
    expect(main.firstElementChild?.classList.contains('bilingual-source')).toBe(true)
    expect(main.children[1]?.classList.contains('bilingual-translation')).toBe(true)
  })
})
